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
from .connections import connection, read_crossings
from .terrain import Terrain


def inventory(data, audit):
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
    # A pickup may end away from the player's actual position. Only exact landings allow a new leg.
    # 领取站位可能偏离指引终点。只有所有站位都与终点重合，才能直接接续。
    departures = {key for key, matches in stops.items() if matches == {True}}
    return evidence, starts, digests, departures | grace["routes"].keys()


def build(root: Path, audit: Path, terrain: Path, out: Path, crossings: Path, crossings_digest: str):
    root = root.resolve(strict=True)
    data = root / "data"
    evidence, starts, digests, departures = inventory(data, audit)
    snapshot = evidence["snapshotId"]
    measured = read_crossings(crossings, crossings_digest, snapshot, starts)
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
            else:
                body = read_walk(root, key, starts[key], snapshot, {})
                checksum = sha256(body).hexdigest()
                route = json.loads(body)
            try:
                proof = connection(tiles, route, checksum, key in departures, crossings=measured)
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
    parser.add_argument("--crossings-digest", required=True)
    for name in ("root", "audit", "terrain", "crossings", "out"):
        parser.add_argument("--" + name, type=Path, required=True)
    build(**vars(parser.parse_args()))
