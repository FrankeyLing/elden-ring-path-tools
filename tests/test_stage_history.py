from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from stage_history import stage


class SiteHistory(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.output = self.root / "output"

    def edition(self, version, audience="public"):
        folder = self.root / version
        objects = folder / "objects"
        objects.mkdir(parents=True)
        name = sha256(b"shared").hexdigest() + ".bin"
        (objects / name).write_bytes(b"shared")
        data = json.dumps(dict(projection="player", audience=audience, version=version)).encode()
        (folder / "manifest.json").write_bytes(data)
        audit = self.root / (version + ".json")
        audit.write_text(json.dumps(dict(manifest=sha256(data).hexdigest(), files=2,
                                         objectsHash=sha256(name.encode()).hexdigest())), encoding="utf8")
        return folder, audit

    def test_immutable_manifests_keep_one_copy_of_a_shared_file(self):
        editions = [self.edition(v) for v in ("a", "b")]
        stage(editions, self.output)
        files = list(self.output.rglob("*.bin"))
        self.assertEqual([p.read_bytes() for p in files], [b"shared"])
        for folder, receipt in editions:
            key = json.loads(receipt.read_bytes())["manifest"][:16]
            expected = (folder / "manifest.json").read_bytes()
            self.assertEqual((self.output / "v" / key / "manifest.json").read_bytes(), expected)
            self.assertIn(f"/v/{key}/objects/* /v/history/objects/:splat 200",
                          (self.output / "_redirects").read_text("ascii").splitlines())

    def test_corrupt_second_copy_stops_publication(self):
        editions = [self.edition(v) for v in ("a", "b")]
        next(editions[1][0].rglob("*.bin")).write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "Corrupt"):
            stage(editions, self.output)
        self.assertFalse((self.output / "_redirects").exists())

    def test_private_or_unlisted_files_do_not_enter_the_pool(self):
        with self.assertRaisesRegex(ValueError, "public manifest"):
            stage([self.edition("secret", "internal")], self.output)
        folder, receipt = self.edition("a")
        (folder / "objects" / "extra.bin").write_bytes(b"unlisted")
        with self.assertRaisesRegex(ValueError, "inventory"):
            stage([(folder, receipt)], self.output)
        self.assertFalse(self.output.exists())
