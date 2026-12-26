"""Reject a catalog bound to different player inputs. 拒绝由其他输入制成的试装目录。"""

import json
from pathlib import Path
import tempfile
import unittest

from scripts.build_route_packs import attach_catalog, digest
from scripts.grace_policy import map_audit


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
        resource, document = attach_catalog(root, root, catalog, pointer)
        self.assertEqual(resource["contentSha256"], digest(catalog.read_bytes()))
        self.assertEqual(document["inputs"], inputs)
        path.write_bytes(b"{ }")
        with self.assertRaisesRegex(ValueError, "input changed"):
            attach_catalog(root, root, catalog, pointer)
        with self.assertRaisesRegex(ValueError, "Incompatible"):
            attach_catalog(root, root, catalog, dict(pointer, rulesVersion="new"))

    def test_filtered_directory_binds_original_geometry(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        reports = {}
        for name in ("locations.jsonl", "routes.json", "transforms.json"):
            (root / name).write_bytes(b"{}")
            reports[name] = digest(b"{}")
        original, snapshot = "a" * 64, "b" * 64
        summary = json.dumps(dict(snapshotId=snapshot, catalogSha256=original, rejected=0,
                                  sites=1, routes=1, reports=reports)).encode()
        (root / "summary.json").write_bytes(summary)
        catalog = root / "catalog.json"
        evidence = dict(geometry=digest(summary), catalogSha256=original, releaseAllowed=False)

        def check(**changes):
            catalog.write_bytes(json.dumps(dict(snapshotId=snapshot, audience="internal",
                                               evidence={**evidence, **changes})).encode())
            return map_audit(root, snapshot, digest(catalog.read_bytes()), catalog=catalog)

        self.assertEqual(check(), map_audit(root, snapshot, original))
        for bad in (dict(geometry="f" * 64), dict(catalogSha256="e" * 64), dict(releaseAllowed=True)):
            with self.assertRaises(ValueError):
                check(**bad)
        (root / "routes.json").write_bytes(b"{ }")
        with self.assertRaisesRegex(ValueError, "Map audit changed"):
            check()


if __name__ == "__main__":
    unittest.main()
