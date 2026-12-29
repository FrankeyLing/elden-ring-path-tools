from copy import deepcopy
from hashlib import sha256
import unittest
from unittest.mock import patch

from scripts.map_calibration import route_frames
from scripts.player_projection import (
    _WYNDHAM_INPUTS, player_registries, player_starts, player_trace, project_placements,
)


class Placements(unittest.TestCase):
    def setUp(self):
        before = ["paper", 200, 300, -5, -20]
        after = ["paper", 200, 300, -5, -10]
        version = {"snapshotId": "fold", "rulesVersion": "one"}
        self.plan = {**version, "schema": "grace-placements@1", "aliases": {"old": "wall"},
                     "assets": {"M00": {"original": before, "adjusted": after,
                                        "imageDigest": sha256(b"map").hexdigest()}},
                     "placements": {"wall": {"entity": 8, "point": ["M00", 55, 44],
                                             "epoch": "royal", "requiresFlag": None}},
                     "corrections": {"gate": {"entity": 9, "prior": ["M00", 55, 45],
                                              "point": ["M00", 55, 44]}}}
        self.images = {"paper": b"map"}
        self.guide = {**version, "assets": {"M00": before.copy()},
                      "graces": {"gate": ["门", "", "", ["M00", 55, 45]],
                                 "old": ["墙", "", "", None], "wall": ["墙", "", "", None]},
                      "travelPolicy": {"noArrival": ["old", "wall"], "noDeparture": ["wall", "old"]}}
        self.registers = {"player-guide": self.guide, "player-sources": {"sites": {
            "cart": {"pixel": [40, 45], "caravanPixel": [40, 50], "panel": "M00"}}}}
        self.wall = {"id": "wall", "name": "墙", "area": "城内", "position": None,
                     "note": {"kind": "declared", "layer": "M00", "landmark": "城墙"}}
        self.old = {"id": "old", "name": "墙", "area": "王城", "position": None,
                    "note": {"kind": "catalog", "layer": "M00"}}
        self.gate = {"id": "gate", "position": {"layer": "M00", "point": [50, 25]}}
        self.cart = {"siteId": "cart", "position": {"layer": "M00", "point": [35, 40]}}
        self.catalog = {"graces": [self.wall, self.old, self.gate], "sources": [{"sites": [self.cart]}]}

    def test_name_review_keeps_the_old_listing_and_routes_to_the_mapped_grace(self):
        self.gate.update(name="门", area="", en="", aliases=["北门"])
        self.plan["names"] = {"gate": {"prior": ["门", "", ""], "name": "墙", "area": "城门",
                                       "en": "Wall", "aliases": ["北门", "门"]}}
        self.plan["aliases"]["old"] = "gate"
        project_placements(self.registers, self.catalog, self.plan, self.images, [])
        self.assertEqual(self.guide["graces"]["gate"], ["墙", "城门", "Wall", ["M00", 55, 44]])
        self.assertEqual(self.gate["aliases"], ["北门", "门"])
        self.assertEqual(self.old["note"]["seeAlso"], "gate")
        self.assertEqual(self.old["note"]["seeAlsoArea"], "城门")
        self.assertIsNone(self.old["position"])

    def test_name_review_rejects_stale_spellings_in_either_source(self):
        self.gate.update(name="门", area="", en="", aliases=[])
        self.plan["names"] = {"gate": {"prior": ["门", "", ""], "name": "北门", "area": "城门",
                                       "en": "Gate", "aliases": []}}
        for source in ["guide", "catalog"]:
            registers, catalog = deepcopy(self.registers), deepcopy(self.catalog)
            if source == "guide":
                registers["player-guide"]["graces"]["gate"][0] = "东门"
            else:
                next(g for g in catalog["graces"] if g["id"] == "gate")["name"] = "东门"
            with self.assertRaisesRegex(ValueError, "Stale grace name"):
                project_placements(registers, catalog, self.plan, self.images, [])

    def test_both_directions_require_the_arena_to_be_clear(self):
        self.plan["placements"]["wall"].update(epoch=None, requiresFlag=42)
        entry = {"trace": {"origin": "gate"}, "destination": "wall", "requires": ["flag:42"]}
        back = {"trace": {"origin": "wall"}, "destination": "gate", "requires": ["door", "flag:42"]}
        for bad in [[entry, {**back, "requires": ["door"]}], [{**entry, "requires": ["flag:4"]}, back]]:
            with self.assertRaisesRegex(ValueError, "conditional endpoint"):
                project_placements(deepcopy(self.registers), deepcopy(self.catalog), self.plan, self.images, bad)
        project_placements(self.registers, self.catalog, self.plan, self.images, [entry, back])
        self.assertEqual(self.wall["note"]["kind"], "mapped")
        self.assertIn("wall", self.guide["travelPolicy"]["noArrival"])

    def test_royal_entrance_requires_the_right_scene_and_confirmation_in_both_directions(self):
        royal, ash, gate = "m11_00_00_00", "m11_05_00_00", "m60_45_52_00"
        place = self.plan["placements"]["wall"]
        place.update(epoch="royal_capital_pre_maliketh", map=royal)

        def crossing(start, end, tiles):
            receipt = {"map": tiles[0], "endMap": tiles[-1], "partMaps": tiles}
            return {"trace": {"origin": start, "receipt": receipt, "parts": [{} for _ in tiles]},
                    "destination": end, "requires": ["flag:1045520500"]}

        entry = crossing("gate", "wall", [gate, royal])
        back = crossing("wall", "gate", [royal, gate])
        for bad in [{**entry, "requires": []}, {**back, "requires": []}, crossing("gate", "wall", [gate, ash]),
                    crossing("wall", "gate", [royal, ash, gate]), crossing("wall", "gate", [gate, royal])]:
            with self.assertRaisesRegex(ValueError, "conditional endpoint"):
                project_placements(deepcopy(self.registers), deepcopy(self.catalog), self.plan, self.images, [bad])
        project_placements(deepcopy(self.registers), deepcopy(self.catalog), self.plan, self.images, [entry, back])
        place.update(epoch="ashen_capital_post_maliketh", map=ash)
        for left, right in [("wall", "gate"), ("gate", "wall")]:
            for floors in [[ash], [ash, ash]]:
                approved = dict(crossing(left, right, floors), requires=["flag:13000800"])
                project_placements(deepcopy(self.registers), deepcopy(self.catalog), self.plan, self.images, [approved])
            for bad in [crossing(left, right, [ash]), dict(approved, requires=[]),
                        dict(crossing(left, right, [ash, royal, ash]), requires=["flag:13000800"])]:
                with self.assertRaisesRegex(ValueError, "conditional endpoint"):
                    project_placements(deepcopy(self.registers), deepcopy(self.catalog), self.plan, self.images, [bad])
        with self.assertRaisesRegex(ValueError, "conditional endpoint"):
            project_placements(self.registers, self.catalog, self.plan, self.images, [crossing("wall", "gate", [ash, gate])])

    def test_single_pin_per_identity_without_unlocking_travel(self):
        policy = deepcopy(self.guide["travelPolicy"])
        project_placements(self.registers, self.catalog, self.plan, self.images, [])
        self.assertEqual(self.guide["travelPolicy"], policy)
        self.assertEqual(self.guide["assets"]["M00"][-1], -10)
        self.assertEqual(self.cart["position"]["point"], [35, 40])
        self.assertEqual(self.gate["position"], self.wall["position"])
        self.assertEqual(self.wall["position"]["point"], [50, 34])
        self.assertEqual(self.wall["note"], {"kind": "mapped", "layer": "M00", "landmark": "城墙"})
        self.assertIsNone(self.old["position"])
        self.assertEqual(self.old["note"], {"kind": "catalog", "layer": "M00",
                                            "seeAlso": "wall", "seeAlsoArea": "城内"})

    def test_reject_inconsistent_evidence(self):
        for target, change, reason in (
            (self.images, {"paper": b"changed"}, "image"),
            (self.plan, {"rulesVersion": "two"}, "review"),
            (self.plan["placements"]["wall"], {"entity": 9}, "identity"),
            (self.plan["aliases"], {"old": "gate"}, "alias"),
            (self.plan["corrections"]["gate"], {"prior": ["M00", 56, 45]}, "correction"),
            (self.guide["travelPolicy"], {"noArrival": ["old"]}, "permission"),
            (self.cart["position"], {"point": [35, 39]}, "position"),
            (self.plan["placements"]["wall"], {"point": ["M00", 205, 40]}, "outside"),
        ):
            with self.subTest(reason=reason), patch.dict(target, change):
                with self.assertRaisesRegex(ValueError, reason):
                    project_placements(deepcopy(self.registers), deepcopy(self.catalog), self.plan, self.images, [])

    def test_conditional_pin_cannot_add_an_ordinary_crossing(self):
        for start, end in (("gate", "wall"), ("wall", "gate"), ("gate", "old")):
            trial = [{"trace": {"origin": start}, "destination": end}]
            with self.subTest(start=start, end=end), self.assertRaisesRegex(ValueError, "conditional|alias"):
                project_placements(deepcopy(self.registers), deepcopy(self.catalog), self.plan, self.images, trial)


class Projection(unittest.TestCase):
    def setUp(self):
        self.site = {"siteId": "pool", "access": {"routeId": "path", "origin": "paper", "level": "walk"}}
        self.catalog = {"items": [{"id": "key"}], "evidence": {"geometry": "review"}, "sources": [
            {"sourceId": "box", "items": ["star"], "sites": [self.site]},
        ]}
        self.registers = {
            "player-guide": {"snapshotId": "fold", "rulesVersion": "one", "guides": {}},
            "player-sources": {
                "sources": {"box": {"sites": ["pool", "retired"], "rewards": [{"item": "star"}, {"item": "ink"}]}},
                "sites": {"pool": {"panel": "paper", "secret": True}}, "sameAction": {},
            },
            "player-trails": {"items": {}},
            "walk-index": {"mounted": [], "doorKeys": {}, "passages": {}, "harvests": {},
                           "notices": {"path": "One-way drop", "retired": "Inactive"}},
            "grace-walks": {
                "routes": {"grace-00000000000001": ["paper", "pool"]},
                "pairs": {"paper": {"pool": "grace-00000000000001"}},
            },
        }

    def test_legacy_ambiguity_survives_without_retired_site_keys(self):
        public = player_registries(self.registers, self.catalog, {"guides": {}})
        self.assertEqual(public["player-sources"]["sources"]["box"],
                         {"sites": ["pool"], "rewards": [{"item": "star"}], "incomplete": True})
        self.assertEqual(public["player-sources"]["sites"], {"pool": {"panel": "paper"}})
        self.registers["player-sources"]["sources"]["box"]["sites"] = ["pool"]
        complete = player_registries(self.registers, self.catalog, {"guides": {}})
        self.assertNotIn("incomplete", complete["player-sources"]["sources"]["box"])

    def test_departure_notices(self):
        def project():
            return player_registries(self.registers, self.catalog, {"guides": {}})["player-guide"]

        self.assertEqual(project()["notices"], {"path": "One-way drop"})
        self.registers["walk-index"]["notices"]["path"] = " "
        with self.assertRaisesRegex(ValueError, "Invalid departure notice"):
            project()
        del self.registers["walk-index"]["notices"]["path"]
        self.assertEqual(project()["notices"], {})

    def test_site_condition_is_local_to_one_actor(self):
        originals = self.registers["player-sources"]["sites"]
        originals["pool"].update(map="m61_54_39_00", role="destination", part="c5590_9021")
        originals["shore"] = {**originals["pool"], "part": "c5590_9020"}
        self.catalog["sources"][0]["sites"].append({**self.site, "siteId": "shore"})
        self.registers["player-sources"]["sources"]["box"]["sites"].append("shore")
        guide = player_registries(self.registers, self.catalog, {"guides": {}})["player-guide"]
        self.assertEqual(set(guide["siteRequirements"]), {"pool"})
        self.assertIn("瑟涅桑克斯", guide["siteRequirements"]["pool"])

    def test_gate_equipment(self):
        def needs():
            return player_registries(self.registers, self.catalog, {"guides": {}})["player-guide"]["equipment"]

        index = self.registers["walk-index"]
        index["doorKeys"] = {"path": ["key"], "retired": ["missing"]}
        self.assertEqual(needs(), {"path": [{"itemId": "key", "quantity": 1}]})
        index["passages"]["path"] = {"kind": "stonesword_seal", "quantity": 2}
        with self.assertRaisesRegex(ValueError, "Invalid equipment"):
            needs()
        self.catalog["items"].append({"id": "item_stonesword_key"})
        self.assertEqual(needs()["path"][1]["quantity"], 2)
        index["passages"]["path"]["quantity"] = True
        with self.assertRaisesRegex(ValueError, "Invalid seal cost"):
            needs()

    def test_proof_and_origin(self):
        starts = {"path": "paper", "grace-00000000000001": "paper", "retired": "paper"}
        self.assertEqual(player_starts(self.registers, self.catalog, starts, starts),
                         {"path": "paper", "grace-00000000000001": "paper"})
        for original, proofs in ((starts, {"path"}), ({**starts, "path": "pool"}, starts)):
            with self.assertRaisesRegex(ValueError, "Missing proof"):
                player_starts(self.registers, self.catalog, original, proofs)

    def test_crater_inherits_departure_only(self):
        base, variant = "grace-00000000000001", "grace-00000000000002"
        self.registers["grace-walks"]["crater"] = {base: [variant, 150, 8]}
        starts = {"path": "paper", base: "paper", variant: "paper"}
        proofs = {"path", base}
        self.assertEqual(player_starts(self.registers, self.catalog, starts, proofs), starts)
        for original, evidence in (({**starts, variant: "pool"}, proofs), (starts, proofs | {variant})):
            with self.assertRaisesRegex(ValueError, variant):
                player_starts(self.registers, self.catalog, original, evidence)

    def test_map_change(self):
        source = {"position": [40, 3, 5], "pixel": [90, 65], "panel": "M00", "map": "tower"}
        frames = route_frames([source])
        trace = {"id": "door", "parts": [{"points": []}] * 2, "guide": {"steps": [[0, 0, 0, "Start"]]},
                 "receipt": {"crossMap": True, "partMaps": ["m60_51_37_00", "tower"]}}
        crossing = player_trace(trace, frames)
        self.assertEqual([p["frame"] for p in crossing["parts"]],
                         [{"layer": "M00", "point": [-7168, 16640]}, {"layer": "M00", "point": [50, 70]}])
        with self.assertRaisesRegex(ValueError, "Missing map"):
            player_trace(trace, route_frames([source, dict(source, pixel=[81, 80])]))
        trace["receipt"]["partMaps"].pop()
        with self.assertRaises(ValueError):
            player_trace(trace, frames)

    def test_lift_recall(self):
        lower = [9, 2, 7]
        lift = {"kind": "towerLift", "ascend": True, "platform": {"point": [10, 2.5, 5]},
                "levers": [{"point": [8, 50, 7]}, {"point": lower}]}
        route = {"id": "lift", "parts": [], "receipt": {"gaps": [{"mechanism": lift}]},
                 "guide": {"steps": [[0, 0, 0, "Lift"]]}}
        for _ in range(2):
            result = player_trace(route)["receipt"]["gaps"][0]
            self.assertEqual(result, {"mechanism": {"kind": "towerLift", "recall": lower}})
            lift["ascend"] = False
            result = player_trace(route)["receipt"]["gaps"][0]
            self.assertEqual(result, {"mechanism": {"kind": "towerLift", "ascend": False, "recall": [8, 50, 7]}})
            lift["levers"].reverse()
            lift["ascend"] = True
        for bad in (None, 0, 1, "false"):
            lift["ascend"] = bad
            with self.assertRaisesRegex(ValueError, "Invalid tower lift"):
                player_trace(route)
        lift["ascend"] = False
        lower[1] = 50
        with self.assertRaisesRegex(ValueError, "landing"):
            player_trace(route)
        lift["levers"].pop()
        with self.assertRaisesRegex(ValueError, "Invalid tower lift"):
            player_trace(route)

    def test_wyndham_seal(self):
        statue = dict(_WYNDHAM_INPUTS, kind="wyndhamStatue", stage="statue", entity=30071570, stoneswordKeys=1)
        fog = dict(_WYNDHAM_INPUTS, kind="wyndhamSeal", stage="seal", entity=30071573)
        gaps = [{"reason": "switch_door", "mechanism": actor} for actor in (statue, fog)]
        route = {"id": "crypt", "guide": {"steps": [[0, 0, 0, "Start"]]}, "parts": [],
                 "receipt": {"map": "m30_07_00_00", "endMap": "m30_07_00_00", "gaps": gaps}}
        original = deepcopy(route)
        expected = [{"reason": "switch_door", "mechanism": {"kind": "wyndhamStatue", "flag": 30070570,
                                                            "stoneswordKeys": 1}},
                    {"reason": "switch_door", "mechanism": {"kind": "wyndhamSeal", "flag": 30070570}}]
        self.assertEqual(player_trace(route)["receipt"]["gaps"], expected)
        self.assertEqual(route, original)
        statue.update(flag=30070570, event=90005620)
        fog.update(flag=30070570, event=90005621)
        self.assertEqual(player_trace(route)["receipt"]["gaps"], expected)

        for index, field, value in (
            (0, "flag", 1038520570), (1, "flag", 30070570.0), (0, "entity", 30071573), (1, "entity", 30071570),
            (0, "kind", "wyndhamSeal"), (1, "stage", "statue"), (1, "event", 90005620), (0, "events", "old"),
            (1, "common", "other"), (1, "scene", "mismatch"), (0, "stoneswordKeys", True),
            (0, "stoneswordKeys", 2), (1, "stoneswordKeys", 1), (1, "stoneswordKeys", None),
        ):
            with self.subTest(index=index, field=field, value=value), self.assertRaisesRegex(ValueError, "Wyndham"):
                broken = deepcopy(route)
                broken["receipt"]["gaps"][index]["mechanism"][field] = value
                player_trace(broken)
        for change in ({"gaps": gaps[::-1]}, {"gaps": gaps[1:]}, {"gaps": gaps[:1]}, {"gaps": gaps * 2},
                       {"gaps": [gaps[0], {}, gaps[1]]}, {"map": "m60_38_52_00"}, {"crossMap": True}):
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, "Wyndham"):
                player_trace(dict(route, receipt={**route["receipt"], **change}))

    def test_wyndham_ruins_keep_their_own_seal(self):
        actor = {"kind": "stonesword_seal", "flag": 1038520570, "entity": 1038521570, "stoneswordKeys": 1}
        route = {"id": "ruins", "guide": {"steps": [[0, 0, 0, "Start"]]}, "parts": [],
                 "receipt": {"map": "m60_38_52_00", "gaps": [{"mechanism": actor}]}}
        gate = player_trace(route)["receipt"]["gaps"][0]["mechanism"]
        self.assertEqual(gate, {"kind": "stonesword_seal", "flag": 1038520570, "stoneswordKeys": 1})

    def test_foothold_geometry_only(self):
        legs = [{"point": [3, 4, 0], "distance": 5, "run": 3, "rise": 4},
                {"point": [3, 4, 1], "distance": 1, "run": 1, "rise": 0}]
        stones = {"departure": [0, 0, 0], "legs": legs, "faces": [18, 29]}
        gap = {"reason": "stone_steps", "stones": stones}
        parts = [{"points": [[0, 0, 0]]}, {"points": [[3, 4, 1]]}]
        route = {"id": "roof", "parts": parts, "guide": {"steps": [[0, 0]]}, "receipt": {"gaps": [gap]}}
        original = deepcopy(route)
        view = player_trace(route)
        self.assertEqual(view["receipt"]["gaps"], [
            {"reason": "stone_steps", "footholds": [[3, 4, 0], [3, 4, 1]]}])
        self.assertEqual(route, original)
        with patch.dict(parts[1], {"points": [legs[0]["point"], legs[1]["point"]]}):
            self.assertEqual(player_trace(route)["receipt"]["gaps"][0]["footholds"], [[3, 4, 0]])
        with patch.dict(parts[1], {"points": [legs[0]["point"], [3, 4, 2]]}), self.assertRaises(ValueError):
            player_trace(route)
        with patch.dict(gap, {"frameOffset": [0, 50, 0]}):
            self.assertNotIn("footholds", player_trace(route)["receipt"]["gaps"][0])
        frames = {"a": {"layer": "M00", "point": [0, 0]}, "b": {"layer": "M00", "point": [0, 1]}}
        with patch.dict(route["receipt"], {"crossMap": True, "partMaps": ["a", "b"]}):
            self.assertNotIn("footholds", player_trace(route, frames)["receipt"]["gaps"][0])
        for path, key, bad in [(legs[0], "rise", 3.99), (legs[0], "run", 3.01),
                               (legs[0], "point", [3, float("nan"), 0]), (legs[1], "distance", 2),
                               (stones, "legs", []), (gap, "reason", "ladder"),
                               (parts[0], "points", [[0, 2, 0]]), (parts[1], "points", [[3, 4, 2]])]:
            with self.subTest(field=key, value=bad), patch.dict(path, {key: bad}), self.assertRaises(ValueError):
                player_trace(route)

    def test_gap_and_direction(self):
        part = {"faces": [[9]], "points": [[1, 2, 3]]}
        gap = {"detail": "Climb", "mechanism": {"kind": "ladder", "archive": "draft"}}
        route = {"id": "path", "receipt": {"gaps": [gap]}, "parts": [part, part],
                 "guide": {"steps": [[0, 0, 0, "Start"]]}, "sources": ["draft"]}
        clean = player_trace(route)
        self.assertEqual(clean["parts"], [{"points": part["points"]}] * 2)
        self.assertEqual(clean["receipt"]["gaps"], [{"detail": "Climb", "mechanism": {"kind": "ladder"}}])
        self.assertNotIn("sources", clean)
        route["receipt"]["approachOnly"] = True
        with self.assertRaisesRegex(ValueError, "Incomplete"):
            player_trace(route)


if __name__ == "__main__":
    unittest.main()
