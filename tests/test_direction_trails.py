import unittest
from copy import deepcopy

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

    def test_pickup_join_stays_on_one_reversible_floor(self):
        self.trail.update(join=True, part=0, anchor="drop")
        with self.assertRaisesRegex(ValueError, "Invalid pickup join"):
            self.bind("before", "a")
        self.proof.update(parts=self.proof["parts"][:1], links=[])
        self.assertIs(self.bind("before", "a")["join"], True)
        with self.assertRaisesRegex(ValueError, "Invalid pickup join"):
            self.bind("before", "a", {"oneWay": ["walk-low"]})
        self.proof["parts"][0]["reverse"] = False
        with self.assertRaisesRegex(ValueError, "Invalid pickup join"):
            self.bind("before", "a")
        self.proof["parts"][0]["reverse"] = True
        self.trail["throughText"] = "Continue north."
        with self.assertRaisesRegex(ValueError, "Invalid pickup join"):
            self.bind("before", "a")
        del self.trail["throughText"]
        for value in [1, False, "yes", None]:
            self.trail["join"] = value
            with self.assertRaisesRegex(ValueError, "Invalid pickup join"):
                self.bind("before", "a")

    def test_through_text_follows_the_verified_spur(self):
        self.trail["throughText"] = "Continue north."
        self.assertEqual(self.bind("before", "a")["throughText"], "Continue north.")
        for value in (True, None, " ", "x" * 2049, "bad\nstep"):
            self.trail["throughText"] = value
            with self.assertRaisesRegex(ValueError, "Invalid through directions"):
                self.bind("before", "a")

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

    def test_continuous_outdoor_approach(self):
        key, start, end = "walk-stairs", "m60_39_51_00", "m60_40_51_00"
        points = [[10239, 4, 13125], [10240, 4, 13125], [10242, 4, 13125]]
        part = dict(points=points, trace=points, joins=[0],
                    faces=[["n60_39_51_00_395100.hkx", 2], ["n60_40_51_00_405100.hkx", 3]])
        receipt = dict(map=start, endMap=end, count=2, joins=1, end=points[-1], gaps=[])
        trace = dict(id=key, origin="a", version="v", guide=dict(length=3), parts=[part], receipt=receipt)
        proof = dict(routeId=key, canDepart=True, links=[],
                     parts=[dict(floor="m60", anchors=["a" * 24, None, "b" * 24], reverse=True)])
        sources = {tile + ".json.gz": "measured" for tile in (start, end)}
        record = dict(trace=trace, sources=sources, proof=proof)
        directions = [["a", "b", "road", [], {"before": dict(routeId=key)}]]
        book = dict(routes={}, snapshotId="v", waypoints=dict(directions=directions))
        graces = {"a": ["a", "", "", ["M00", 3071, 3515]]}
        registries = {"grace-walks": book, "player-guide": {"graces": graces}}

        def register(candidate, frames=None):
            candidate["proof"]["digest"] = content_digest(candidate["trace"])
            return register_approaches([candidate], registries, {}, frames or {})

        self.assertEqual(register(record), {key: trace})
        with self.assertRaisesRegex(ValueError, "Incompatible outdoor tiles"):
            register(record, {end: dict(layer="M00", point=[-7169, 16640])})
        for wrong in ("m60_41_51_00", "m60_40_50_00", "m61_44_51_00", "m11_00_00_00", "m60_40_51_01"):
            other = deepcopy(record)
            other["trace"]["receipt"]["endMap"] = wrong
            other["sources"][wrong + ".json.gz"] = other["sources"].pop(end + ".json.gz")
            with self.assertRaisesRegex(ValueError, "Incompatible outdoor tiles"):
                register(other)
        for field, value in (("joins", []), ("joins", [True]), ("joins", [1]), ("faces", part["faces"][::-1]),
                             ("trace", points[:-1]), ("trace", [points[0], [10240, 14, 13125], points[-1]])):
            other = deepcopy(record)
            other["trace"]["parts"][0][field] = value
            with self.subTest(field=field), self.assertRaises(ValueError):
                register(other)
        for section, field, value in (("receipt", "crossMap", True), ("receipt", "gaps", [{}]),
                                      ("proof", "canDepart", False), ("proof", "links", [{}])):
            other = deepcopy(record)
            (other["proof"] if section == "proof" else other["trace"]["receipt"])[field] = value
            with self.subTest(field=field), self.assertRaises(ValueError):
                register(other)

        # The path crosses three seams, even though its endpoints are on adjacent tiles.
        # 起终点所在的地块相邻，但实际路线连续跨过三处接缝。
        chain = deepcopy(record)
        extra = ["m60_39_50_00", "m60_40_50_00"]
        chain["sources"].update({tile + ".json.gz": "measured" for tile in extra})
        chain["trace"]["receipt"].update(count=4, joins=3)
        route = chain["trace"]["parts"][0]
        route["faces"][1:1] = [["n60_39_50_00_395000.hkx", 1], ["n60_40_50_00_405000.hkx", 2]]
        route["trace"] = [points[0], [10239, 4, 13056], [10240, 4, 13055], [10242, 4, 13056], points[-1]]
        route["points"] = route["trace"]
        chain["trace"]["guide"]["length"] = 142
        route["joins"] = [0, 1, 2]
        chain["proof"]["parts"][0]["anchors"] = ["a" * 24, None, None, None, "b" * 24]
        self.assertEqual(register(chain), {key: chain["trace"]})
        for bad in ([1, 0, 2], [0, 0, 2], [0, 1, 4]):
            other = deepcopy(chain)
            other["trace"]["parts"][0]["joins"] = bad
            with self.assertRaisesRegex(ValueError, "Incomplete outdoor seam"):
                register(other)
        other = deepcopy(chain)
        other["trace"]["receipt"]["endMap"] = start
        with self.assertRaisesRegex(ValueError, "Incompatible outdoor tiles"):
            register(other)
        other = deepcopy(chain)
        del other["sources"][extra[0] + ".json.gz"]
        with self.assertRaisesRegex(ValueError, "Incompatible outdoor tiles"):
            register(other)
        with self.assertRaisesRegex(ValueError, "Incompatible outdoor tiles"):
            register(chain, {extra[1]: dict(layer="M00", point=[-7169, 16640])})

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
