"""Probe the featured registry without rebuilding unrelated packs.
单独检查精选登记表，避免重新生成其他路线包。
"""

import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from cartography.geometry.objects import require
from player_delivery import read_registries, read_walk
from scripts.build_route_packs import digest, iter_walks
from scripts.featured import load_featured
from scripts.grace_policy import map_audit
from scripts.snapshot_reader import canonical_bytes, load_active_artifact_manifest

from .verify import reject


def verify(root: Path, catalog: Path, audit: Path, itineraries: Path):
    pointer = load_active_artifact_manifest(root)
    registries, starts = read_registries(root, pointer)
    original = registries["player-guide"]["guides"]
    snapshot = pointer["snapshotId"]
    raw = catalog.read_bytes()
    directory = json.loads(raw)
    audit_digest = map_audit(audit, snapshot, digest(raw), catalog=catalog)

    def fetch(key, origin):
        return read_walk(root, key, origin, snapshot, original)

    def read(folder):
        return load_featured(folder, audit, audit_digest, registries, directory, fetch)

    featured, stamp, routes = read(itineraries)
    entries = featured["guides"]
    require(len(entries) == 100 and set(featured["order"]) == original.keys(), "incomplete test catalog")
    require(all("steps" not in row["guide"] and "receipt" not in row for row in entries.values()),
            "duplicated instructions or private receipt")
    require(len(entries["exile"]["return"]) == 3, "missing independent return")
    selected = entries.keys() | {row["routeId"] for row in entries.values()}
    sample = {key: starts[key] for key in selected}
    require(sum(1 for _ in iter_walks(root, sample, original, snapshot, routes)) == 200, "wrong pack inventory")
    routes["exile"] = "0" * 64
    reject(lambda: list(iter_walks(root, {"exile": starts["exile"]}, original, snapshot, routes)),
           "Audited walk changed")

    with TemporaryDirectory() as tmp:
        folder = Path(tmp)
        summary = json.loads((itineraries / "summary.json").read_bytes())
        require(stamp == digest((itineraries / "summary.json").read_bytes()), "unbound migration")
        ledger = (itineraries / "migrations.jsonl").read_bytes()
        (folder / "migrations.jsonl").write_bytes(ledger)
        sheet = (folder / "featured.json")
        control = (folder / "summary.json")
        control.write_bytes(canonical_bytes(summary))
        sheet.write_bytes(b"{}")
        reject(lambda: read(folder), "modified featured.json")

        # Renew the file hash to test semantics independently of the byte check.
        # 重新登记文件摘要，以便单独检验地点、地标和返程。
        for reason, mutate in [
            ("incomplete migration", lambda items: items.pop("twinblade")),
            ("wrong origin", lambda items: items["twinblade"].update(origin=starts["twinblade"])),
            ("wrong labels", lambda items: items["gelmir"]["guide"]["labels"].reverse()),
            ("wrong return points", lambda items: items["exile"]["return"].reverse()),
        ]:
            book = json.loads((itineraries / "featured.json").read_bytes())
            mutate(book["guides"])
            data = json.dumps(book, ensure_ascii=False).encode()
            sheet.write_bytes(data)
            summary["files"][sheet.name] = digest(data)
            control.write_bytes(canonical_bytes(summary))
            reject(lambda: read(folder), reason)

    directory["evidence"] = {}
    example = entries["gelmir"]
    for source in directory["sources"]:
        for site in source["sites"]:
            if site["siteId"] == example["siteId"]:
                site["eligibleItems"] = example["memberOrder"][1:]
    filtered = read(itineraries)[0]
    require(filtered["guides"].keys() == entries.keys() - {"gelmir"}
            and "gelmir" not in filtered["order"], "ineligible reward retained")
    print(f"verified {len(entries)} migrations, {len(sample)} full walks, {digest(canonical_bytes(featured))}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("root", "catalog", "audit", "itineraries"):
        parser.add_argument("--" + name, type=Path, required=True)
    verify(**{key: path.resolve(strict=True) for key, path in vars(parser.parse_args()).items()})
