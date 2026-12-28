"""Check the shared terrain store. / 核对共用地形文件。"""
from copy import deepcopy
import gzip
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from scripts.build_route_packs import attach_terrain
from scripts.map_calibration import area_grid_calibration


class TerrainPackTest(unittest.TestCase):
    def test_verified_sheet_edges(self):
        for area, left, right, layer in [(60, 33, 54, "M00"), (61, 42, 57, "M10")]:
            for x in (left, right):
                self.assertEqual(area_grid_calibration(f"m{area}_{x}_39_00")["master"], layer)
            for x in (left - 1, right + 1):
                self.assertIsNone(area_grid_calibration(f"m{area}_{x}_39_00"))

    def test_shared_tile_and_invalid_bindings(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "objects").mkdir()
            output = root / "out"
            (output / "objects").mkdir(parents=True)
            body = b'{"origin":[0,0,0],"layers":[[0,[],[]]]}'
            packed = gzip.compress(body, mtime=0)
            key = sha256(packed).hexdigest()
            (root / "objects" / (key + ".gz")).write_bytes(packed)
            assets = {"M00": ["map", 20, 10, 0, 0]}
            index = {"version": 1, "atlas": {"M00": [20, 10]}, "tiles": [
                {"id": name, "layer": "M00", "size": len(packed), "sha256": key}
                for name in ("a", "b")
            ]}

            def attach(data):
                (root / "index.json").write_text(json.dumps(data), encoding="utf8")
                resources = {}
                attach_terrain(output, root, assets, resources)
                return resources

            resources = attach(index)
            self.assertEqual(set(resources), {"terrain/index", "terrain/" + key})
            self.assertEqual(resources["terrain/" + key]["contentSha256"], sha256(body).hexdigest())
            self.assertEqual((output / "objects" / (key + ".bin")).read_bytes(), packed)
            for field, value in (("id", "a"), ("layer", "M01"), ("size", 1), ("sha256", "../")):
                invalid = deepcopy(index)
                invalid["tiles"][1][field] = value
                with self.subTest(field=field), self.assertRaises(ValueError):
                    attach(invalid)
            with self.assertRaises(ValueError):
                attach({**index, "atlas": {"M00": [10, 20]}})
            (root / "objects" / (key + ".gz")).write_bytes(b"x")
            with self.assertRaisesRegex(ValueError, "digest mismatch"):
                attach(index)
