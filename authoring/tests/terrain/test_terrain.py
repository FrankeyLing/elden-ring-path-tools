"""Exercise the terrain renderer and sheet identity with synthetic navigation surfaces.
用合成地面核对地形制图、底图归属和版本复用。
"""
import gzip
from hashlib import sha256
from pathlib import Path
import tempfile
import unittest

import numpy as np
import orjson

from cartography.geometry.terrain import render, surface
from cartography.geometry.terrain_index import catalog, grace_frames, tile_entry, with_passages


class Terrain(unittest.TestCase):
    def setUp(self):
        self.flat = np.array([[10., 0., 5.], [16., 6., 5.], [16., 6., 9.], [10., 0., 9.]])
        self.count = np.array([4])
        self.center = np.array([[13., 3., 7.]])
        self.key = "m10_00_00_00"
        self.frame = {self.key: {"layer": "M00", "point": [50, 50]}}
        self.sheet = {"M00": ["test.webp", 100, 100, 0, 0]}
        self.row = dict(tile=self.key, group="scene-M00", bounds=[60, 41, 66, 45], height=[0, 6])
        self.obj = dict(id=self.key, low=[10, 0, 5], high=[16, 6, 9],
                        origin=[10, 0, 5], sha256="0"*64, size=9)

    def test_passage_anchors(self):
        tile = dict(id=self.key, kind="scene", bounds=[60, 41, 66, 45], height=[0, 6])
        yard = dict(tile, id="m60_40_41_00", kind="outside")
        index = {"tiles": [tile, yard]}
        start, end = [self.key, 62, 42, 2], [yard["id"], 62, 43, 1]
        names = {self.key: "墓室"}
        link = ["loading", start, end]
        review = dict(names=names, links=[link])
        self.assertEqual(with_passages(index, review)["passages"], review)
        self.assertNotIn("passages", index)
        for bad in [
            dict(review, names={}), dict(review, names={self.key: " "}),
            dict(review, links=[link, ["loading", end, start]]),
            dict(review, links=[["loading", start, start]]),
            dict(review, links=[["unknown", start, end]]),
            dict(review, links=[["map_edge", start, [yard["id"], 62, 43, 12]]]),
            dict(review, links=[["map_edge", start, [yard["id"], float("nan"), 43, 5]]]),
        ]:
            with self.subTest(review=bad), self.assertRaises(ValueError):
                with_passages(index, bad)

    def test_two_metre_contours(self):
        geometry, fallback = surface(self.flat, self.count, self.center)
        self.assertEqual(fallback, [])
        self.assertEqual(geometry["origin"], [10, 0, 5])
        (height, rings, lines), = geometry["layers"]
        self.assertEqual(height, 0)
        self.assertEqual(len(rings), 1)
        self.assertEqual(rings[0][0], rings[0][-1])
        self.assertEqual({a[0] for a, b in lines if a[0] == b[0]}, {2, 4, 6})

    def test_overlapping_floors(self):
        low = self.flat - [0, 12, 0]
        floors = np.vstack((self.center, self.center - [0, 12, 0]))
        geometry, _ = surface(np.vstack((self.flat, low)), np.array([4, 4]), floors)
        self.assertEqual([row[0] for row in geometry["layers"]], [-12, 0])
        self.assertEqual(geometry["layers"][0][1:], geometry["layers"][1][1:])

    def test_invalid_mesh(self):
        for count in ([3], [2, 2], []):
            with self.assertRaises(ValueError):
                surface(self.flat, np.array(count), self.center)

    def test_projection_and_inventory(self):
        row = tile_entry(self.row, self.obj, self.sheet, self.frame)
        self.assertEqual(row["point"], [60, 45])
        self.assertEqual(row["frame"], [50, 50])
        with self.assertRaisesRegex(ValueError, "calibration"):
            tile_entry(dict(self.row, bounds=[60, 41, 65, 45]), self.obj, self.sheet, self.frame)
        with self.assertRaisesRegex(ValueError, "Incomplete"):
            catalog({self.key: self.row}, {}, {}, self.sheet, self.frame)

    def test_render_rejects_changed_geometry_and_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / (self.key + ".npz")
            np.savez(path, flat=self.flat, count=self.count, cent=self.center, digest="original")
            geometry, _ = surface(self.flat, self.count, self.center)
            payload = gzip.compress(orjson.dumps(geometry), compresslevel=6, mtime=0)
            ref = dict(tile=self.key, faces=1, layers=1, both=len(payload), hashAll=sha256(payload).hexdigest())
            _, actual = render(path, ref, "original")
            self.assertEqual(actual, payload)
            with self.assertRaisesRegex(ValueError, "Unexpected"):
                render(path, ref, "other")
            with self.assertRaisesRegex(ValueError, "Geometry"):
                render(path, dict(ref, hashAll="0"*64), "original")

    def test_duplicate_and_unlocated_graces(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            entities = directory / "v1/entities"
            entities.mkdir(parents=True)
            key = "synthetic"
            source = dict(formalNodeId=key, bindingStatus="exact",
                          gameWorld=dict(mapId=self.key, position=[12., 3., 7.]))
            (entities / "formal-map-anchor-index.json").write_bytes(orjson.dumps(dict(records=[source])))
            (entities / "local-grace-positions.json").write_bytes(b'{"records":[]}')
            bridge = directory / "walk-divine-graces.json"
            bridge.write_bytes(b'{}')
            guide = dict(graces={key: ["", "", "", ["M00", 62., 43.]]}, assets=self.sheet)
            placements = dict(placements={}, corrections={}, aliases={})
            tile = tile_entry(self.row, self.obj, self.sheet, self.frame)
            self.assertEqual(grace_frames([tile], guide, placements, directory), {key: [self.key, 3.]})
            self.assertEqual(grace_frames([], guide, placements, directory), {})
            with self.assertRaisesRegex(ValueError, "outside"):
                grace_frames([dict(tile, frame=[51, 50])], guide, placements, directory)
            bridge.write_bytes(orjson.dumps({key: source}))
            with self.assertRaisesRegex(ValueError, "Duplicate"):
                grace_frames([tile], guide, placements, directory)
