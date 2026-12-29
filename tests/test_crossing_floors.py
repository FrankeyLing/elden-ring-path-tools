import unittest

from scripts.connection_proofs import check_connection
from scripts.snapshot_reader import content_digest
from scripts.waypoints import direction_endpoint, register_crossings, terminal_grace


INTERIOR = "m11_01_00_00"
OUTDOORS = "m60_01_02_00"


def crossing():
    parts = [
        {"faces": [["n11_01_00_00_001001.hkx", 0]], "points": [[0, 4, 0], [1, 4, 0]]},
        {"faces": [["l60_01_02_00_010203.hkx", 1]], "points": [[1, 0, 0], [2, 0, 0]]},
    ]
    gap = {"reason": "event_lift", "end": [1, 4, 0], "start": [1, 0, 0]}
    receipt = {"map": INTERIOR, "endMap": OUTDOORS, "partMaps": [INTERIOR, OUTDOORS], "gaps": [gap]}
    guide = {"labels": ["start", "lift", "end"], "length": 2, "relief": 4,
             "steps": [[0, 0, "start"], [0, 1, "衔接"], [1, 1, "end"]]}
    return {"id": "grace-stairs", "origin": "tower", "parts": parts, "version": "test",
            "receipt": receipt, "guide": guide}


def publish(trace, notices=None, **extras):
    book = {"snapshotId": "test", "routes": {}, "pairs": {}, "notices": {} if notices is None else notices}
    graces = {"tower": [None] * 3 + [["M00", 0, 0]], "field": [None] * 3 + [["M00", 2, 0]]}
    frames = {tile: {"layer": "M00", "point": [0, 0]} for tile in (INTERIOR, OUTDOORS)}
    proofs = {}
    register_crossings([{"trace": trace, "sources": ["survey"], "destination": "field", **extras}],
                       {"grace-walks": book, "player-guide": {"graces": graces}}, proofs, frames)
    return proofs[trace["id"]]


class CrossingFloors(unittest.TestCase):
    def test_lift_direction_accounts_for_the_map_offset(self):
        for kind in ("royalLift", "towerLift"):
            trace = crossing()
            gap = trace["receipt"]["gaps"][0]
            gap["frameOffset"] = [0, -100, 0]
            gap["mechanism"] = {"kind": kind, "ascend": True}
            self.assertEqual(publish(trace)["links"][0]["rise"], 96)
            for wrong in (False, None, 1, "true"):
                gap["mechanism"]["ascend"] = wrong
                with self.assertRaisesRegex(ValueError, "wrong lift direction"):
                    publish(trace)
            gap["mechanism"]["ascend"] = False
            gap["frameOffset"][1] = -4
            with self.assertRaisesRegex(ValueError, "wrong lift direction"):
                publish(trace)

    def test_stationary_landing_keeps_both_anchors_without_adding_a_meter(self):
        trace = crossing()
        trace["parts"][0]["points"][1] = [0, 4, 0]
        trace["receipt"]["gaps"][0]["end"] = [0, 4, 0]
        with self.assertRaisesRegex(ValueError, "Crossing distance"):
            publish(trace)
        trace["guide"]["length"] = 1
        self.assertEqual(publish(trace)["parts"][0]["anchors"], [None, None])

    def test_notice_stays_with_the_reviewed_direction(self):
        notices = {}
        trace = crossing()
        publish(trace, notices, notice="Enter alone.")
        self.assertEqual(notices, {"grace-stairs": "Enter alone."})
        with self.assertRaisesRegex(ValueError, "crossing notice"):
            publish(crossing(), notices, notice="Exit alone.")
        for invalid in (None, "", " ", " enter", ["enter"]):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, "crossing notice"):
                publish(crossing(), notice=invalid)

    def test_outdoor_stairs_preserve_the_collision_tile(self):
        trace = crossing()
        proof = publish(trace)
        self.assertEqual(proof["parts"][1], {"floor": OUTDOORS, "reverse": False, "anchors": [None, None]})
        check_connection(proof, content_digest(trace), trace)
        proof["parts"][1]["floor"] = "m60_01_03_00"
        with self.assertRaisesRegex(ValueError, "wrong object floor"):
            check_connection(proof, content_digest(trace), trace)

    def test_directions_cannot_introduce_a_pin_or_bypass_its_conditions(self):
        graces = {"wall": ["Wall", "", "", None]}
        place = {"point": ["M00", 1, 2], "epoch": "royal_capital_pre_maliketh"}

        def allowed(measured, requirements, **changes):
            return direction_endpoint("wall", graces, {"wall": place | changes}, measured, requirements)

        self.assertTrue(allowed({"wall"}, ["Royal capital"]))
        self.assertFalse(allowed(set(), ["Royal capital"]))
        self.assertFalse(allowed({"wall"}, []))
        self.assertFalse(allowed({"wall"}, ["Royal capital"], epoch="ashen_capital_post_maliketh"))
        self.assertFalse(allowed({"wall"}, ["Royal capital"], requiresFlag=42))

    def test_isolated_terminal_matches_an_unconditional_grace_on_the_same_tile(self):
        place = {"point": ["M00", 3458.64, 8210.14], "epoch": None, "entity": 1041321950, "requiresFlag": None}
        end = {"position": [10626.64, .72, 8429.86], "map": "m60_41_32_00", "entity": 1041321950}
        row = {"from": "church", "to": "shack", "trails": {"before": {}}, "terminal": end}
        self.assertEqual(terminal_grace(row, {"shack": place}), "shack")
        back = {**row, "from": "shack", "to": "church", "trails": {"after": {}}}
        self.assertEqual(terminal_grace(back, {"shack": place}), "shack")
        for change in ({"requiresFlag": 1}, {"epoch": "royal_capital_pre_maliketh"}, {"entity": 1041321951},
                       {"point": ["M10", 3458.64, 8210.14]}, {"point": ["M00", 3459, 8210.14]}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                terminal_grace(row, {"shack": place | change})
        for change in ({"trails": {}}, {"terminal": end | {"map": "m60_41_33_00"}}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                terminal_grace(row | change, {"shack": place})

    def test_reject_mismatched_or_incomplete_tiles(self):
        for tiles in (None, [INTERIOR], [INTERIOR, "m60_01_03_00"]):
            trace = crossing()
            trace["receipt"]["partMaps"] = tiles
            with self.subTest(tiles=tiles), self.assertRaisesRegex(ValueError, "crossing tile"):
                publish(trace)
        trace = crossing()
        trace["parts"][1]["faces"][0][0] = "h60_01_03_00_010303.hkx"
        with self.assertRaisesRegex(ValueError, "another tile"):
            publish(trace)

    def test_meshes_share_world_space_but_props_have_no_turn(self):
        trace = crossing()
        trace["parts"][1]["faces"][0][0] = "n60_01_02_00_010200.hkx"
        self.assertEqual(publish(trace)["parts"][1]["floor"], "m60")
        trace["parts"][1]["faces"][0][0] = "aeg000_100_h.hkx"
        proof = publish(trace)
        self.assertEqual(proof["parts"][1]["floor"], OUTDOORS)
        proof["parts"][1]["reverse"] = True
        with self.assertRaisesRegex(ValueError, "unexpected object floor"):
            check_connection(proof, content_digest(trace), trace)
