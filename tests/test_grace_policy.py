import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from scripts.grace_policy import bind_grace_policies, travel_policy
from scripts.snapshot_reader import content_digest
from scripts.waypoints import check_waypoint_conflicts, reviewed_waypoints


class GracePolicies(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.pointer = {"snapshotId": "sample", "rulesVersion": "rules",
                        "files": {"data/v1/graph-v1.json": {"sha256": "digest"}}}
        self.review = {"schema": "waypoint-review@2", "directions": [], "landmarks": {}, "traces": [],
                       "snapshotId": "sample", "rulesVersion": "rules",
                       "graph": "digest", "nodes": {"mouth": "洞口"}, "edges": ["approach", "enter"]}
        self.profiles = {
            "version": "trial", "profiles": [{"dynamicFastTravel": True, "requires": ["map_fast_travel_available"]}],
            "fastTravelRule": {"id": "map_fast_travel_available", "sourceEvidence": ["map"]},
        }
        evidence = {"verificationState": "online_cross_checked", "sourceEvidence": ["map", "guide"]}
        self.nodes = {key: {**evidence, "id": key, "kind": "grace", "layer": layer}
                      for key, layer in (("bank", "surface"), ("cave", "legacy"), ("well", "underground"))}
        self.nodes["mouth"] = {**evidence, "id": "mouth", "kind": "entrance",
                               "layer": "surface", "worldEpoch": "base_surface"}
        links = [("approach", "bank", "mouth"), ("enter", "mouth", "cave")]
        self.graph = {
            "nodes": list(self.nodes.values()), "sourceEvidence": [{"id": "map"}, {"id": "guide"}],
            "edges": [{**evidence, "id": key, "from": a, "to": b, "direction": "forward", "requires": [],
                       "tags": ["walk", "cross_checked"], "note": "private"} for key, a, b in links],
        }
        self.guide = {"graces": {key: [key, "", "", [layer, 2, 3]]
                                 for key, layer in (("bank", "M00"), ("cave", "M00"), ("well", "M01"))}}
        self.registries = {"player-guide": self.guide, "grace-walks": {},
                           "player-search": {"edges": [[a, b, []] for _, a, b in links], "labels": {"mouth": "洞口"}}}

    def write(self, key, obj):
        (self.root / key).write_text(json.dumps(obj), encoding="utf8")

    def test_one_graph_for_references_and_travel(self):
        self.write("waypoint-review.json", self.review)
        self.write("graph-v1.json", self.graph)
        self.write("route-profiles.json", self.profiles)
        with patch("scripts.waypoints.REVIEW_DIGEST", content_digest(self.review)), patch(
                "scripts.grace_policy.active_artifact_path_from_manifest",
                side_effect=lambda root, pointer, key: root / Path(key).name) as checked:
            bind_grace_policies(self.root, self.pointer, self.registries, self.root)
        self.assertEqual([call.args[2] for call in checked.call_args_list],
                         ["data/v1/graph-v1.json", "data/v1/route-profiles.json"])
        self.assertEqual(self.registries["grace-walks"]["waypoints"],
                         {"directions": [], "nodes": {"mouth": "洞口"}, "edges": [("bank", "mouth"), ("mouth", "cave")]})
        self.assertEqual(self.guide["travelPolicy"]["scope"], "mapped-graces")
        self.assertEqual(self.guide["travelPolicy"]["noDeparture"], [])
        self.assertEqual(self.guide["travelPolicy"]["noArrival"], [])

    def test_travel_preserves_direction_and_unknowns(self):
        self.profiles["forbiddenSourceIds"] = ["cave"]
        self.profiles["forbiddenTargetIds"] = ["well"]
        self.nodes["bank"]["verificationState"] = "online_single"
        policy = travel_policy(self.pointer, self.guide, self.graph, self.profiles)
        self.assertEqual(policy["noDeparture"], ["bank", "cave"])
        self.assertEqual(policy["noArrival"], ["bank", "well"])
        self.profiles["forbiddenTargetIds"] = ["unknown"]
        with self.assertRaisesRegex(ValueError, "restriction"):
            travel_policy(self.pointer, self.guide, self.graph, self.profiles)

    def project(self):
        self.write("waypoint-review.json", self.review)
        return reviewed_waypoints(self.root, self.pointer, self.graph, self.registries)

    def test_review_identity(self):
        self.write("waypoint-review.json", self.review)
        with self.assertRaisesRegex(ValueError, "approved"):
            self.project()
        with patch("scripts.waypoints.REVIEW_DIGEST", content_digest(self.review)):
            self.pointer["files"]["data/v1/graph-v1.json"]["sha256"] = "changed"
            with self.assertRaisesRegex(ValueError, "approved"):
                self.project()

    def test_placements_are_signed_and_private(self):
        self.review["placements"] = {"aliases": {"before": "bank"}}
        with patch("scripts.waypoints.REVIEW_DIGEST", content_digest(self.review)):
            book, _, placements, approaches = self.project()
            self.assertEqual(placements, self.review["placements"])
            self.assertNotIn("placements", book)
            self.assertEqual(approaches, [])
            self.review["placements"]["aliases"]["before"] = "cave"
            with self.assertRaisesRegex(ValueError, "approved"):
                self.project()

    def test_rejects_unsupported_reference(self):
        edge = self.graph["edges"][0]
        graces = self.guide["graces"]
        with patch("scripts.waypoints.REVIEW_DIGEST", content_digest(self.review)):
            for target, change in (
                (edge, {"requires": ["seal"]}), (edge, {"verificationState": "local_data_declared"}),
                (edge, {"tags": ["walk", "cross_checked", "teleport"]}), (edge, {"from": "cave"}),
                (edge, {"sourceEvidence": ["map", "missing"]}), (self.nodes["mouth"], {"kind": "state"}),
                (graces, {"bank": ["bank", "", "", None]}), (graces, {"bank": ["bank", "", "", ["M10", 2, 3]]}),
            ):
                with self.subTest(change=change), patch.dict(target, change), self.assertRaises(ValueError):
                    self.project()

    def test_directions_retain_requirements_without_exposing_sources(self):
        row = {"from": "bank", "to": "well", "sources": ["map", "guide"],
               "directions": "Take the lift.", "requires": ["Unlock the shaft"]}
        self.review["directions"].append(row)
        with patch("scripts.waypoints.REVIEW_DIGEST", content_digest(self.review)):
            book, traces, placements, approaches = self.project()
        self.assertIsNone(placements)
        self.assertEqual(approaches, [])
        self.assertEqual(book["directions"], [["bank", "well", row["directions"], row["requires"]]])
        self.assertEqual(traces, [])
        for invalid in ({"sources": ["map"]}, {"to": "bank"}, {"requires": [None]}):
            with patch.dict(row, invalid), patch("scripts.waypoints.REVIEW_DIGEST", content_digest(self.review)):
                with self.assertRaisesRegex(ValueError, "Invalid directions"):
                    self.project()

    def test_cannot_bypass_registered_walk(self):
        book = {"waypoints": {"directions": [], "edges": [("bank", "cave")]}, "crater": {},
                "restrictions": {"gates": {}, "returns": {}}, "routes": {"p": ["bank", "cave", 10, 0]}}
        with self.assertRaisesRegex(ValueError, "overlaps"):
            check_waypoint_conflicts(book)
        book["routes"]["p"] = ["cave", "bank", 12, 0]
        check_waypoint_conflicts(book)
        for field in book["crater"], book["restrictions"]["gates"], book["restrictions"]["returns"]:
            with patch.dict(field, {"p": True}), self.assertRaisesRegex(ValueError, "overlaps"):
                check_waypoint_conflicts(book)
