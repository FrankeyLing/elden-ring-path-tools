"""Prepare directed junction proofs for one complete route export.
为同一版本的完整路线制作有方向的岔路口证据。
"""

import argparse
from collections import Counter, defaultdict
from hashlib import sha256
import json
from pathlib import Path

from cartography.geometry.objects import require
from player_delivery import read_walk
from scripts.snapshot_reader import canonical_bytes

from .catalog import _read, _route
from .connections import connection
from .terrain import Terrain


def _inventory(data, audit):
    raw = (audit / "summary.json").read_bytes()
    report = json.loads(raw)
    require(report["rejected"] == 0, "map audit rejected")
    snapshot = report["snapshotId"]
    graces = (data / "grace-walks.json").read_bytes()
    grace = json.loads(graces)
    index = json.loads(_read(data / "walk-index.json", report["inputs"]["walk-index"]))
    require(grace["snapshotId"] == index["snapshotId"] == snapshot, "different editions")
    starts = {key: value[0] for table in (index["routes"], index["partialRoutes"])
              for key, value in table.items()}
    digests = json.loads(_read(audit / "routes.json", report["reports"]["routes.json"]))
    require(starts.keys() == digests.keys() and starts.keys().isdisjoint(grace["routes"]), "route inventory")
    locations = _read(audit / "locations.jsonl", report["reports"]["locations.jsonl"])
    stops = defaultdict(set)
    for row in map(json.loads, locations.splitlines()):
        if row.get("routeId") and row["published"]:
            stops[row["routeId"]].add(row["stand"] == row["landing"])
    require(stops.keys() <= starts.keys(), "unknown departure")
    starts.update((key, entry[0]) for key, entry in grace["routes"].items())
    evidence = {"snapshotId": snapshot, "mapAudit": sha256(raw).hexdigest(),
                "graces": sha256(graces).hexdigest()}
    return evidence, starts, digests, stops


def build(root: Path, audit: Path, terrain: Path, out: Path):
    root = root.resolve(strict=True)
    data = root / "data"
    evidence, starts, digests, stops = _inventory(data, audit)
    snapshot = evidence["snapshotId"]
    tiles = Terrain(terrain)
    evidence["terrain"] = sha256(canonical_bytes(tiles.inventory)).hexdigest()
    counts = Counter()
    errors = []
    records = sha256()
    out.mkdir(parents=True)
    with (out / "connections.jsonl").open("xb") as stream:
        for key in sorted(starts, key=lambda k: (starts[k], k)):
            if key in digests:
                checksum = digests[key]
                route = _route(data, key, checksum, snapshot)
                require(route["origin"] == starts[key], "unexpected departure")
                depart = stops.get(key) == {True}
            else:
                body = read_walk(root, key, starts[key], snapshot, {})
                checksum = sha256(body).hexdigest()
                route = json.loads(body)
                depart = True
            try:
                proof = connection(tiles, route, checksum, depart)
            except (ValueError, IndexError, KeyError) as exc:
                errors.append((key, str(exc)))
                continue
            raw = canonical_bytes(proof) + b"\n"
            records.update(raw)
            stream.write(raw)
            counts["routes"] += 1
            counts["canDepart"] += proof["canDepart"]
            counts["reversibleLinks"] += sum(link["reverse"] for link in proof["links"])
            counts["directedLinks"] += sum(not link["reverse"] for link in proof["links"])
            if counts["routes"] % 2000 == 0:
                print(f"routes={counts['routes']} rejected={len(errors)}", flush=True)
    if errors:
        (out / "rejected.json").write_bytes(canonical_bytes(errors))
        raise ValueError(f"Invalid routes ({len(errors)}): {errors[:3]}")
    evidence["counts"] = counts
    evidence["connections"] = records.hexdigest()
    (out / "summary.json").write_bytes(canonical_bytes(evidence))
    print(json.dumps(evidence, sort_keys=True))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("root", "audit", "terrain", "out"):
        parser.add_argument("--" + name, type=Path, required=True)
    build(**vars(parser.parse_args()))
