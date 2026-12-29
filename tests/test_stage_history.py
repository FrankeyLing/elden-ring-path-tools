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

    def pack(self, label):
        folder = self.root / label
        objects = folder / "objects"
        objects.mkdir(parents=True)

        def store(raw):
            key = sha256(raw).hexdigest()
            (objects / (key + ".bin")).write_bytes(raw)
            return {"sha256": key, "size": len(raw)}

        pack = store(label.encode())
        index = store(json.dumps({"walk": {"pack": pack}}).encode())
        manifest = {"audience": "public", "projection": "player",
                    "resources": {"routes/00": index, "map": store(b"shared")},
                    "statistics": {"packs": 1, "routes": 1}}
        raw = json.dumps(manifest).encode()
        (folder / "manifest.json").write_bytes(raw)
        stamp = sha256(raw).hexdigest()
        names = "\n".join(sorted(path.name for path in objects.iterdir()))
        receipt = self.root / (label + ".json")
        receipt.write_text(json.dumps({"version": {"manifest": stamp}, "files": 4,
                                       "objectsHash": sha256(names.encode()).hexdigest()}), encoding="utf8")
        return stamp[:16], (folder, receipt)

    def hosting(self):
        old, edition = self.pack("old")
        previous = self.root / "site"
        stage([edition], previous)
        (previous / "_headers").write_bytes(b"/v/*\r\n  Cache-Control: public\r\n")
        current, (folder, _) = self.pack("current")
        folder.rename(previous / "v" / current)
        return previous, old, current

    def test_incremental_preserves_direct_exceptions_and_shares_only_selected_editions(self):
        previous, old, current = self.hosting()
        kept, (folder, _) = self.pack("kept")
        folder.rename(previous / "v" / kept)
        new, edition = self.pack("new")
        stage([edition], self.output, previous=previous, archive=[current])
        self.assertEqual((self.output / "_headers").read_bytes(), (previous / "_headers").read_bytes())
        rules = (self.output / "_redirects").read_text("ascii").splitlines()
        self.assertEqual(rules, [f"/v/{key}/objects/* /v/history/objects/:splat 200"
                                 for key in sorted([current, old])])
        versions = self.output / "v"
        for key, label in [(old, "old"), (current, "current"), (kept, "kept"), (new, "new")]:
            direct = key in (kept, new)
            self.assertEqual((versions / key / "objects").exists(), direct)
            content = versions / (key if direct else "history") / "objects"
            self.assertEqual((content / (sha256(label.encode()).hexdigest() + ".bin")).read_bytes(), label.encode())
            source = edition[0] if key == new else previous / "v" / key
            self.assertEqual((versions / key / "manifest.json").read_bytes(), (source / "manifest.json").read_bytes())
        self.assertEqual(len(list((versions / "history/objects").iterdir())), 5)
        self.assertTrue((previous / "v" / current / "objects").is_dir())

    def test_missing_indirect_pack_and_corrupt_old_bytes_stop_publication(self):
        previous, _, _ = self.hosting()
        _, edition = self.pack("new")
        path = previous / "v/history/objects" / (sha256(b"old").hexdigest() + ".bin")
        path.unlink()
        with self.assertRaisesRegex(ValueError, "Missing"):
            stage([edition], self.output, previous=previous)
        path.write_bytes(b"bad")
        with self.assertRaisesRegex(ValueError, "Corrupt"):
            stage([edition], self.output, previous=previous)
        self.assertFalse((self.output / "_redirects").exists())

    def test_incremental_keeps_previous_edition_direct_by_default(self):
        previous, _, current = self.hosting()
        new, edition = self.pack("new")
        stage([edition], self.output, previous=previous)
        self.assertEqual((self.output / "_redirects").read_bytes(), (previous / "_redirects").read_bytes())
        for key in (current, new):
            self.assertEqual(len(list((self.output / "v" / key / "objects").iterdir())), 3)

    def test_new_pack_must_serve_its_own_indirect_references_even_with_matching_receipt(self):
        previous, _, _ = self.hosting()
        _, (folder, receipt) = self.pack("new")
        (folder / "objects" / (sha256(b"new").hexdigest() + ".bin")).unlink()
        audit = json.loads(receipt.read_bytes())
        names = "\n".join(sorted(path.name for path in (folder / "objects").iterdir()))
        audit.update(files=3, objectsHash=sha256(names.encode()).hexdigest())
        receipt.write_text(json.dumps(audit), encoding="utf8")
        with self.assertRaisesRegex(ValueError, "Missing"):
            stage([(folder, receipt)], self.output, previous=previous)
        self.assertFalse((self.output / "_redirects").exists())

    def test_missing_duplicate_or_direct_rewrite_is_rejected(self):
        previous, old, direct = self.hosting()
        _, edition = self.pack("new")
        rules = previous / "_redirects"
        valid = rules.read_text("ascii")
        for bad in ["", valid * 2, valid.replace("200", "301"), valid + valid.replace(old, direct)]:
            rules.write_text(bad, encoding="ascii")
            with self.assertRaisesRegex(ValueError, "Routing"):
                stage([edition], self.output, previous=previous)
        rules.write_text(valid, encoding="ascii")
        with self.assertRaisesRegex(ValueError, "direct"):
            stage([edition], self.output, previous=previous, archive=[old])
        with self.assertRaisesRegex(ValueError, "already"):
            stage([(self.root / "old", self.root / "old.json")], self.output, previous=previous)
        self.assertFalse(self.output.exists())
