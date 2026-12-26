"""Reject a catalog bound to different player inputs. 拒绝由其他输入制成的试装目录。"""

import json
from pathlib import Path
import tempfile
import unittest

from scripts.build_route_packs import attach_catalog, digest


class CatalogBinding(unittest.TestCase):
    def test_replaced_index(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        (root / "data").mkdir()
        (root / "objects").mkdir()
        pointer = {"snapshotId": "a" * 64, "rulesVersion": "test"}
        inputs = {}
        for name in ("player-sources", "player-guide", "walk-index"):
            path = root / "data" / (name + ".json")
            path.write_bytes(b"{}")
            inputs[name] = digest(path.read_bytes())
        catalog = root / "catalog.json"
        catalog.write_bytes(json.dumps(dict(pointer, inputs=inputs, format=1, audience="internal")).encode())
        self.assertEqual(attach_catalog(root, root, catalog, pointer)["sha256"], digest(catalog.read_bytes()))
        path.write_bytes(b"{ }")
        with self.assertRaisesRegex(ValueError, "input changed"):
            attach_catalog(root, root, catalog, pointer)
        with self.assertRaisesRegex(ValueError, "Incompatible"):
            attach_catalog(root, root, catalog, dict(pointer, rulesVersion="new"))


if __name__ == "__main__":
    unittest.main()
