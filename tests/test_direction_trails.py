import unittest

from scripts.snapshot_reader import content_digest
from scripts.waypoints import bind_trails, register_approaches


class DirectionTrails(unittest.TestCase):
    def setUp(self):
        self.trail = dict(routeId="walk-low", part=1, point=1, anchor="bend", landmark="石桥", source="stamp")
        self.proof = dict(routeId="walk-low", digest="stamp", canDepart=True,
                          parts=[dict(anchors=["top", "drop"], reverse=True),
                                 dict(anchors=["land", "bend", "end"], reverse=True)],
                          links=[dict(forward=True, reverse=False)])

    def bind(self, side, origin, restrictions=None):
        trails = {side: self.trail}
        book = {"waypoints": {"directions": [["a", "b", "cross", [], trails]]},
                "restrictions": restrictions or {}}
        graces = {k: [k, None, None, ["M00", 1, 2]] for k in ("a", "b")}
        bind_trails(book, {"walk-low": origin}, {"walk-low": self.proof}, graces)
        return trails[side]

    def test_turn_before_drop(self):
        self.assertNotIn("source", self.bind("before", "a"))
        with self.assertRaisesRegex(ValueError, "One-way transfer"):
            self.bind("after", "b")
        self.trail.update(part=0, anchor="drop")
        self.assertEqual(self.bind("after", "b")["anchor"], "drop")
        self.proof["parts"][0]["reverse"] = False
        with self.assertRaisesRegex(ValueError, "One-way trail"):
            self.bind("after", "b")

    def test_source_and_direction(self):
        with self.assertRaisesRegex(ValueError, "Restricted trail"):
            self.bind("before", "a", {"gates": {"walk-low": ["flag:1"]}})
        with self.assertRaisesRegex(ValueError, "Unverified trail"):
            self.bind("before", "b")
        for field, invalid in [("source", "another"), ("point", True), ("anchor", "land"), ("part", -1)]:
            saved = self.trail[field]
            self.trail[field] = invalid
            with self.assertRaisesRegex(ValueError, "Unverified trail"):
                self.bind("before", "a")
            self.trail[field] = saved

    def test_standalone_approach(self):
        key = "walk-low"
        trace = dict(id=key, origin="a", version="v", guide=dict(length=3),
                     parts=[dict(points=[[0, 0, 0], [3, 0, 0]])],
                     receipt=dict(map="hall", endMap="hall", end=[3, 0, 0], gaps=[]))
        record = dict(trace=trace, sources={"hall": "measured"}, proof=dict(routeId=key, digest=content_digest(trace)))
        directions = [["a", "b", "cross", [], {"before": self.trail}]]
        book = dict(routes={}, snapshotId="v", waypoints=dict(directions=directions))
        frames = {"hall": dict(layer="M00", point=[4, 5])}
        registries = {"grace-walks": book, "player-guide": {"graces": {"a": ["a", "", "", ["M00", 4, 5]]}}}
        proofs = {}
        self.assertEqual(register_approaches([record], registries, proofs, frames), {key: trace})
        self.assertEqual(book["routes"], {})
        self.assertEqual(proofs[key], record["proof"])
        with self.assertRaisesRegex(ValueError, "Invalid or unused"):
            register_approaches([record], registries, proofs, frames)
        frames["hall"]["point"][0] += 1
        with self.assertRaisesRegex(ValueError, "Incorrect landing"):
            register_approaches([record], registries, {}, frames)
        directions.clear()
        with self.assertRaisesRegex(ValueError, "Invalid or unused"):
            register_approaches([record], registries, {}, frames)
