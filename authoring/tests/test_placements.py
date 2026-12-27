"""Exercise source identity, map crops and independent landing checks.
验证来源身份、底图裁切及末站位置的相互约束。
"""

from hashlib import sha256
import unittest

from cartography.geometry.audit import atlas_point, verify_site
from scripts.map_calibration import display_calibrations
from cartography.geometry.placements import locate


class Locations(unittest.TestCase):
    def test_underground_sheet(self):
        assets = {"M01": ["underworld-readable-atlas/underground-native-runtime.webp", 6400, 6912, -512, -2048]}
        for point, expected in (
            ((1650, 4050), [1138, 2514]), ((2850, 4990), [2338, 3454]),
            ((1649, 4050), [1137, 2514]), ((2850, 4991), [2338, 3455]),
        ):
            self.assertEqual(atlas_point(assets, "M01", point), (expected, True))
        with self.assertRaisesRegex(ValueError, "outside atlas"):
            atlas_point(assets, "M01", (6912, 4050))
        with self.assertRaisesRegex(ValueError, "outside atlas"):
            atlas_point(assets, "M01", (512, 8448))

    def test_sheet_identity_and_corrected_offsets(self):
        underground = "/assets/maps/underworld-readable-atlas/underground-native-runtime.webp"
        shadow = "/assets/maps/elden-ring-game-snapshot-review/tiles/M10/map-runtime.webp"
        point = (5100, 5900)
        for layer, sheet, expected, shifted in (
            ("M01", [underground, 6400, 6912, -512, -1536], [4588, 4364], False),
            ("M10", [shadow, 5120, 6144, -2816, -2560], [2284, 4108], True),
            ("M10", [shadow, 5120, 6144, -2816, -1792], [2284, 4108], False),
            ("M10", ["copy" + shadow, 5120, 6144, -2816, -2560], [2284, 3340], False),
            ("M10", [shadow, 5120, 6145, -2816, -2560], [2284, 3340], False),
            ("M00", [shadow, 5120, 6144, -2816, -2560], [2284, 3340], False),
        ):
            with self.subTest(layer=layer, sheet=sheet):
                self.assertEqual(atlas_point({layer: sheet}, layer, point), (expected, shifted))
        for sheet in (["copy" + underground, 6400, 6912, -512, -2048],
                      [underground, 6400, 6912, -512, -2047]):
            with self.assertRaisesRegex(ValueError, "unknown underground atlas"):
                atlas_point({"M01": sheet}, "M01", point)

    def test_variant_and_scale(self):
        self.assertEqual(
            locate({}, "m60_08_11_12", (0, 5, 0)),
            ("special", "M00", (1536, 4864), "m60_34_46_10", [8704, 5, 11776]),
        )
        with self.assertRaisesRegex(ValueError, "no consistent"):
            locate({}, "m10_00_00_00", (5, 1, 7))

    def test_inconsistent_markers(self):
        mid = "m10_00_00_00"

        def markers(*values):
            return {"records": [
                {"bindingStatus": "exact", "gameWorld": {"mapId": mid, "position": {"x": x, "z": 20}},
                 "anchor": {"master": "M00", "pixel": {"x": u, "y": 200}}}
                for x, u in values
            ]}

        self.assertEqual(display_calibrations(markers((5, 65), (10, 70)))[mid]["offsetX"], 60)
        self.assertEqual(display_calibrations(markers((5, 65), (10, 70), (15, 84))), {})

    def test_mismatches_block_the_catalog(self):
        mid, part = "m60_35_44_00", "Sword"
        sid = "site-" + sha256(f"chest/{mid}/{part}".encode()).hexdigest()[:20]
        objects = {(mid, part): {"position": {"x": 1, "y": 2, "z": 3}}}
        assets = {"M00": ["map", 9728, 9216, 0, 0]}
        site = dict(map=mid, part=part, role="destination", position=[1, 2, 3], panel="M00", pixel=[1921, 5245])
        row = dict(siteId=sid, routeId="route", sourceId="chest")
        goal = [9089, 2, 11395]
        record = dict(end=goal, tile=mid, trace=goal, tail=goal, action={}, approach=False)
        pin = {"position": {"layer": "M00", "point": site["pixel"]}, "access": {"routeId": "route"}}

        def check(location=site, walk=record, destination=pin, source="chest"):
            verify_site(dict(row, sourceId=source), location, objects, {}, assets,
                        {"route": walk}, ("chest", destination))

        check()
        for reason, options in (
            ("source or actor", dict(source="different chest")),
            ("scene position", dict(location=dict(site, position=[2, 2, 3]))),
            ("atlas layer", dict(location=dict(site, panel="M01"))),
            ("destination tile", dict(walk=dict(record, tile="m60_35_43_00"))),
            ("wrong destination", dict(walk=dict(record, end=[9089, 7, 11395]))),
            ("wrong catalog pin", dict(destination=dict(pin, position=dict(layer="M00", point=[1920, 5245])))),
            ("unbound action", dict(walk=dict(record, action={"stand": [9090, 2, 11395]}))),
        ):
            with self.subTest(reason=reason), self.assertRaisesRegex(ValueError, reason):
                check(**options)


if __name__ == "__main__":
    unittest.main()
