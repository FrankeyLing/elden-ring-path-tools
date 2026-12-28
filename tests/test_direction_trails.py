import unittest

from scripts.waypoints import bind_trails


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
