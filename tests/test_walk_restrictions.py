import json
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from scripts.build_route_packs import assemble, iter_walks
from scripts.snapshot_reader import content_digest
from scripts.walk_restrictions import WalkRestrictions, WalkReview


COURT, HALL = "court.hkx", "hall.hkx"
INTACT, CRATER = "before.hkx", "after.hkx"
GARDEN = "garden.hkx"
SQUARE = "square"


def fixture():
    return {
        "schema": "walk-review@2", "snapshotId": "sample",
        "seals": {
            COURT: [
                {"flag": 1, "center": [0, 0, 0], "rotation": [0, 0, 0]},
                {"flag": 2, "center": [10, 0, 0], "rotation": [0, 90, 0]},
                {"flag": 2, "center": [20, 0, 0], "rotation": [5, -85, 3]},
            ],
            HALL: [
                {"flag": 3, "center": [10, 0, 0], "rotation": [0, -90, 0]},
                {"flag": 4, "center": [0, 0, 10], "rotation": [0, 180, 0]},
            ],
        },
        "impact": {"intact": {"mesh": INTACT, "map": "field_00"},
                   "crater": {"mesh": CRATER, "map": "field_10"}},
        "returns": {"floors": {"grace-base": "field"}, "digest": content_digest([])},
    }


def read_review(data):
    with TemporaryDirectory() as folder:
        path = Path(folder, "walk-review.json")
        path.write_text(json.dumps(data), encoding="utf8")
        with patch("scripts.walk_restrictions.REVIEW_DIGEST", content_digest(data)):
            return WalkReview.read(path, "sample")


def collector(book=None, proofs=None, records=()):
    names = {"town": ["Town"], SQUARE: ["Square"]}
    data = fixture()
    data["returns"]["digest"] = content_digest(records)
    registries = {"grace-walks": book or {"routes": {}}, "player-guide": {"graces": names}}
    if not book:
        data["returns"]["floors"] = {}
    return WalkRestrictions(registries, proofs if proofs is not None else {}, read_review(data))


def part(mesh, *points):
    return {"faces": [[mesh, 23]], "points": list(points)}


def north(mesh=COURT, x=0, y=1):
    return part(mesh, [x, y, -1], [x, y, 2])


def project(*parts, key="walk-test", start="court", variant=False, back=()):
    restrictions = collector()
    restrictions.collect({"id": key, "receipt": {"map": start, "variant": variant},
                          "parts": parts, "returnParts": back})
    return restrictions.export()


class ConditionalCrossings(unittest.TestCase):
    def setUp(self):
        self.trace = {"id": "grace-road", "origin": "town", "parts": [north()]}
        self.crossing = {"trace": self.trace, "destination": SQUARE, "requires": ["arena", "flag:1"]}
        self.registries = {"grace-walks": {"routes": {"grace-road": ["town", SQUARE, 3, 0]}},
                           "player-guide": {"graces": {}}}
        data = fixture()
        data["returns"]["floors"] = {}
        self.review = read_review(data)

    def bind(self, *records):
        return WalkRestrictions(self.registries, {}, self.review, crossings=records)

    def test_detour_index_includes_one_way_links_and_ground_but_excludes_grace_legs(self):
        def proof(depart=True, ground=True, link=True):
            return {"canDepart": depart, "parts": [{"reverse": ground}], "links": [{"reverse": link}]}

        proofs = {"drop": proof(link=False), "ramp": proof(ground=False), "end": proof(depart=False),
                  "grace-road": proof(ground=False), "lane": proof()}
        rules = WalkRestrictions(self.registries, proofs, self.review)
        for key in proofs:
            rules.collect({"id": key, "receipt": {}, "parts": [north()]})
        sites = [{"access": {"routeId": key, "level": "walk"}} for key in proofs]
        catalog = {"sources": [{"sites": sites}]}
        self.assertEqual(rules.export(catalog=catalog)["oneWay"], ["drop", "end", "ramp"])
        sites[0]["access"]["level"] = "recorded"
        self.assertEqual(rules.export(catalog=catalog)["oneWay"], ["end", "ramp"])

    def test_gate_receipt_applies_to_pickups_and_graces_in_either_direction(self):
        entry = {"entity": 10001500, "lever": 10001501}
        for key, entering in (("grace-back", False), ("walk-loot", True)):
            branch = {"id": key, "receipt": {"portcullis": [dict(entry, entering=entering)]},
                      "parts": [north()]}
            review = self.bind()
            review.collect(branch)
            self.assertEqual(review.export()["gates"][key], ["flag:1", "stormveil:portcullis-open"])
            branch["receipt"]["portcullis"][0]["lever"] = 0
            with self.assertRaisesRegex(ValueError, "Unknown portcullis"):
                self.bind().collect(branch)

    def test_exit_between_traces_needs_a_matching_battle_and_mesh(self):
        action = {"control": {"call": 9005811, "args": [1, 21, 3, 0]},
                  "gate": {"entity": 21, "point": [0, 0, 0]}}
        gap = {"reason": "encounter_gate", "mechanism": action}
        route = {"id": "walk-exit", "receipt": {"gaps": [gap]},
                 "parts": [part(COURT, [0, 1, -2], [0, 1, -1]), part(COURT, [0, 1, 1], [0, 1, 2])]}

        def gates():
            review = self.bind()
            review.collect(route)
            return review.export()["gates"]

        self.assertEqual(gates(), {"walk-exit": ["flag:1"]})
        gap["reason"] = "paired_lift"
        self.assertEqual(gates(), {})
        gap["reason"] = "encounter_gate"
        action["control"]["args"][0] = 2
        with self.assertRaisesRegex(ValueError, "Conflicting arena exit"):
            gates()
        route["parts"][1]["faces"][0][0] = HALL
        self.assertEqual(gates(), {})

    def test_one_route_retains_its_arena_and_physical_seal(self):
        review = self.bind(self.crossing)
        with self.assertRaisesRegex(ValueError, "Missing conditional crossing"):
            review.export()
        review.collect(self.trace)
        review.collect({**self.trace, "id": "grace-back"})
        self.assertEqual(review.export()["gates"],
                         {"grace-road": ["arena", "flag:1"], "grace-back": ["flag:1"]})

    def test_reject_ambiguous_conditions_and_misbound_destinations(self):
        for flags in ([], None, "gate", [None], [" "], ["gate", "gate"]):
            with self.subTest(flags=flags), self.assertRaises(ValueError):
                self.bind({**self.crossing, "requires": flags})
        with self.assertRaises(ValueError):
            self.bind({**self.crossing, "destination": "town"})
        with self.assertRaises(ValueError):
            self.bind(self.crossing, self.crossing)


class ReviewInput(unittest.TestCase):
    def test_missing_companion_fails_before_writing(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            plan = root / "publication.json"
            plan.write_text("{}", encoding="utf8")
            source = root / "source"
            source.mkdir()
            output = root / "packed"
            with patch("scripts.build_route_packs.load_active_artifact_manifest", return_value={"snapshotId": "sample"}):
                with self.assertRaisesRegex(FileNotFoundError, "walk-review.json"):
                    assemble(source, output, 1024, "trial", catalog=root, audit=root, itineraries=root,
                             connections=root, player_only=True, publication=plan)
            self.assertFalse(output.exists())

    def test_binding_and_input_integrity(self):
        data = fixture()
        with self.assertRaisesRegex(ValueError, "snapshot"):
            read_review({**data, "snapshotId": "other"})
        with TemporaryDirectory() as folder:
            path = Path(folder, "walk-review.json")
            path.write_text(json.dumps(data), encoding="utf8")
            with self.assertRaisesRegex(ValueError, "approval"):
                WalkReview.read(path, "sample")
        data["seals"][COURT][0]["center"] = [True, 0, 0]
        with self.assertRaisesRegex(ValueError, "coordinates"):
            read_review(data)
        with self.assertRaisesRegex(ValueError, "Incomplete"):
            read_review({**data, "seals": {}})
        for floors in (None, {"walk-item": "field"}, {"grace-base": ""}, {"grace-base": 1}):
            with self.subTest(floors=floors), self.assertRaisesRegex(ValueError, "Incomplete"):
                read_review({**fixture(), "returns": {"floors": floors, "digest": "a" * 64}})


class Restrictions(unittest.TestCase):
    def test_bridge_encounter_binds_only_the_surveyed_span(self):
        route = {"id": "walk-bridge", "receipt": {}, "parts": [
            north(GARDEN), part(GARDEN, [0, 1, 2], [0, 1, 3], [0, 1, 4], [0, 1, 5])]}
        record = {"digest": content_digest(route), "spans": [[10, 1, 1, 3]]}
        data = fixture()
        data["returns"]["floors"] = {}
        data["encounters"] = {route["id"]: record}

        def setup():
            return WalkRestrictions({"grace-walks": {"routes": {}}, "player-guide": {"graces": {}}},
                                    {}, read_review(data))

        rules = setup()
        rules.collect(dict(route, id="walk-enter"))
        with self.assertRaisesRegex(ValueError, "Missing conditional"):
            rules.export()
        with self.assertRaisesRegex(ValueError, "route changed"):
            rules.collect(dict(route, parts=[north(GARDEN)]))
        rules.collect(route)
        result = rules.export()
        self.assertEqual(result["gates"], {"walk-bridge": ["flag:10"]})
        self.assertEqual(result["thresholds"], {"walk-bridge": [
            ["flag:10", 3, 4], ["flag:10", 4, 3], ["flag:10", 4, 5], ["flag:10", 5, 4]]})
        for invalid in ([], [[10, 1, 1, 4]], [[10, 2, 0, 1]], [[10, 1, 3, 3]], [[10, 1, True, 3]]):
            record["spans"] = invalid
            with self.assertRaisesRegex(ValueError, "[Ee]ncounter"):
                setup().collect(route)

    def test_one_sided_gate_tracks_directed_steps_across_parts(self):
        data = fixture()
        data["seals"][COURT][0]["lockedFrom"] = 1
        data["returns"]["floors"] = {}
        rules = collector()
        rules.review = read_review(data)
        rules.collect({"id": "walk-return", "receipt": {}, "parts": [north()]})
        rules.collect({"id": "walk-out", "receipt": {}, "parts": [
            north(GARDEN), part(COURT, [0, 1, 2], [0, 1, -1], [0, 1, 2])]})
        result = rules.export()
        self.assertEqual(result["gates"], {"walk-out": ["flag:1"]})
        self.assertEqual(result["thresholds"], {"walk-return": [["flag:1", 1, 0]],
                                               "walk-out": [["flag:1", 2, 3], ["flag:1", 4, 3]]})
        for invalid in (None, 0, 2, True, "-1"):
            data["seals"][COURT][0]["lockedFrom"] = invalid
            with self.assertRaisesRegex(ValueError, "locked side"):
                read_review(data)

    def test_key_opens_a_door_from_one_side_only(self):
        data = fixture()
        entry = data["seals"][COURT][0]
        entry.update(lockedFrom=1, opposite="hall:key")
        data["returns"]["floors"] = {}
        rules = collector()
        rules.review = read_review(data)
        rules.collect({"id": "walk-in", "receipt": {}, "parts": [north()]})
        rules.collect({"id": "walk-out", "receipt": {}, "parts": [part(COURT, [0, 1, 2], [0, 1, -1])]})
        result = rules.export()
        self.assertEqual(result["gates"], {"walk-in": ["hall:key"], "walk-out": ["flag:1"]})
        self.assertEqual(result["thresholds"], {
            "walk-in": [["flag:1", 1, 0], ["hall:key", 0, 1]],
            "walk-out": [["flag:1", 0, 1], ["hall:key", 1, 0]],
        })
        for invalid in [None, True, "", " hall:key", "flag:1"]:
            entry["opposite"] = invalid
            with self.assertRaisesRegex(ValueError, "opposite"):
                read_review(data)
        entry.pop("lockedFrom")
        entry["opposite"] = "hall:key"
        with self.assertRaisesRegex(ValueError, "opposite"):
            read_review(data)

    def test_crossing_in_both_directions_and_shared_flags(self):
        gate = north()
        for key in ("walk-test", "grace-test"):
            self.assertEqual(project(gate, key=key)["gates"], {key: ["flag:1"]})
            gate["points"].reverse()
        east = part(COURT, [9, 1, 0], [11, 1, 0])
        tilted = part(COURT, [19, 1, 0], [21, 1, 0])
        west = part(HALL, [9, 1, 0], [11, 1, 0])
        for segment in (east, tilted):
            self.assertEqual(project(segment)["gates"], {"walk-test": ["flag:2"]})
        self.assertEqual(project(east, tilted, west)["gates"],
                         {"walk-test": ["flag:2", "flag:3"]})
        self.assertEqual(project(north(HALL))["gates"], {})
        side = part(HALL, [0, 1, 9], [0, 1, 11])
        self.assertEqual(project(side)["gates"], {"walk-test": ["flag:4"]})

    def test_no_crossing_across_worlds_gaps_heights_or_return(self):
        for segment in (north("other.hkx"), north(HALL), north(x=3),
                        north(y=5), north(y=-2)):
            self.assertEqual(project(segment)["gates"], {})
        before, after = north()["points"]
        self.assertEqual(project(part(COURT, before), part(COURT, after), back=[north()])["gates"], {})

    def test_terrain_uses_all_outbound_meshes(self):
        self.assertEqual(project(part(INTACT), start="field_00")["terrain"], {"walk-test": "intact"})
        self.assertEqual(project(part(CRATER), start="field_10", variant=True)["terrain"],
                         {"walk-test": "crater"})
        self.assertEqual(project(part(GARDEN), part(CRATER), start="garden_10", variant=True)["terrain"],
                         {"walk-test": "crater"})
        self.assertEqual(project(part(GARDEN), variant=True, back=[part(CRATER)])["terrain"], {})
        self.assertEqual(project(part(CRATER), key="grace-test", start="field_10")["terrain"], {})

    def test_incompatible_terrain_stops_assembly(self):
        with self.assertRaisesRegex(ValueError, "Mixed impact terrain"):
            project(part(INTACT), part(CRATER))
        for mesh in (INTACT, GARDEN):
            with self.assertRaisesRegex(ValueError, "departure"):
                project(part(mesh), start="field_10")
        for value in (False, 1, None):
            with self.assertRaisesRegex(ValueError, "receipt"):
                project(part(CRATER), variant=value)

    def test_only_the_player_stream_collects_conditions(self):
        key = "walk-test"
        trace = {"id": key, "version": "sample", "origin": "town", "parts": [north()],
                 "receipt": {"map": "court"}, "guide": {"steps": [[0, 0, 0, "Start"]]}}
        raw = json.dumps(trace).encode()
        restrictions = collector()
        with TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "data").mkdir()
            (root / "data" / f"route-{key}.json").write_bytes(raw)
            args = (root, {key: "town"}, {}, "sample")
            internal, = iter_walks(*args)
            self.assertEqual(internal.body, raw)
            player, = iter_walks(*args, frames={}, restrictions=restrictions)
        self.assertEqual(player.original, raw)
        self.assertEqual(json.loads(player.body)["parts"], [{"points": north()["points"]}])
        self.assertEqual(restrictions.export(), {"gates": {key: ["flag:1"]},
                                                 "terrain": {}, "returns": {}})


class ReturnProofs(unittest.TestCase):
    def setUp(self):
        self.book = {"routes": {"grace-base": ["town", SQUARE, 3, 0]},
                     "pairs": {"town": {SQUARE: "grace-base"}},
                     "crater": {"grace-base": ["grace-detour", 4, 0]}}
        self.proof = {"canDepart": True, "links": [], "digest": "a" * 64, "parts": [
            {"floor": "field", "reverse": True, "anchors": ["a" * 24, "b" * 24]}]}
        self.walk = {"id": "grace-base", "parts": [north()], "origin": "town", "receipt": {},
                     "guide": self.instructions("Town", "Square"),
                     "retrace": self.instructions("Square", "Town")}

    @staticmethod
    def instructions(start, end):
        return {"length": 3, "steps": [[0, 0, 0, "Start", f"「{start}」"], [0, 1, 0, "End", f"「{end}」"]]}

    def test_approved_return_requires_the_complete_record(self):
        record = ["grace-base", "town", SQUARE, "intact", "a" * 64, "a" * 24, "b" * 24, ["flag:1"]]
        restrictions = collector(self.book, {"grace-base": self.proof}, [record])
        with self.assertRaisesRegex(ValueError, "changed since review"):
            restrictions.export()
        restrictions.collect(self.walk)
        self.assertEqual(restrictions.export()["returns"], {"grace-base": 3})
        with self.assertRaisesRegex(ValueError, "duplicate return"):
            restrictions.collect(self.walk)

    def test_unreviewed_directions_and_detours(self):
        restrictions = collector(self.book, {"grace-base": self.proof})
        restrictions.collect(dict(self.walk, id="grace-detour"))
        self.book["routes"]["grace-other"] = self.book["routes"]["grace-base"]
        restrictions.collect(dict(self.walk, id="grace-other"))
        self.assertEqual(restrictions.conditions["returns"], {})
        restrictions.collect(self.walk)
        self.assertEqual(restrictions.conditions["returns"], {"grace-base": 3})
        with self.assertRaisesRegex(ValueError, "changed since review"):
            restrictions.export()
        self.book["pairs"][SQUARE] = {"town": "grace-registered"}
        known = collector(self.book)
        with self.assertRaisesRegex(ValueError, "return binding"):
            known.collect(self.walk)

    def test_missing_direction_or_endpoint(self):
        for change in ({"canDepart": False}, {"links": [{}]}, {"parts": []}):
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, "return path"):
                collector(self.book, {"grace-base": {**self.proof, **change}}).collect(self.walk)
        for change in ({"reverse": False}, {"floor": "other"}, {"anchors": ["a", None]}, {"anchors": ["a"]}):
            proof = {**self.proof, "parts": [{**self.proof["parts"][0], **change}]}
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, "anchors"):
                collector(self.book, {"grace-base": proof}).collect(self.walk)

    def test_incompatible_instructions_and_geometry(self):
        for change in ({"origin": "other"}, {"returnParts": [north()]}, {"receipt": {"gaps": [{}]}},
                       {"retrace": {}}, {"retrace": self.walk["guide"]}, {"guide": self.walk["retrace"]},
                       {"parts": [part(COURT, [0, 0, 0], [4, 0, 0])]}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                collector(self.book, {"grace-base": self.proof}).collect({**self.walk, **change})
        for index, field, value in ((0, 1, 1), (1, 1, 0), (0, 0, 1), (1, 4, "「Other」")):
            walk = deepcopy(self.walk)
            walk["retrace"]["steps"][index][field] = value
            with self.subTest(field=field, value=value), self.assertRaisesRegex(ValueError, "retrace"):
                collector(self.book, {"grace-base": self.proof}).collect(walk)
