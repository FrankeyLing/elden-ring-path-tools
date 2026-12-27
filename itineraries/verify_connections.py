"""Replay the village turn, one-way drops and disconnected floors on actual routes.
用病村岔口、单向落差和未连通的楼层复验实际路线。
"""

import argparse
from copy import deepcopy
import gzip
from hashlib import sha256
from itertools import pairwise
import json
import math
from pathlib import Path
from tempfile import TemporaryDirectory

from cartography.geometry.objects import require
from evidence.routes import problem
from player_delivery import read_registries, read_walk
from scripts.build_route_packs import Walk, write_routes
from scripts.connection_proofs import check_connection, load_connections
from scripts.snapshot_reader import load_active_artifact_manifest

from .build_connections import inventory
from .connections import connection, read_crossings
from .terrain import Terrain, read_faces
from .verify import reject


SHIELD = "walk-ac577e54e23073"
FLAME = "walk-186f7509a72a65"
MUSHROOM = "walk-f035eaf4407f86"
EXILE = "walk-4e1df319adaecc"
GELMIR = "walk-9d2a4cef63c2ca"
NAIL = "walk-50ba3ee51f9121"
CHURCH = "grace-12f78e6290782e"
STEP = "grace-ac55197f4085b2"
FRAME = "walk-0b310e560c6506"
SEAM = "walk-b12d8051738599"


def _meters(points):
    return sum(math.dist(a, b) for a, b in pairwise(points))


def _village(routes, records, project):
    shield = routes[SHIELD]["parts"][0]["points"]
    flame = routes[FLAME]["parts"][0]["points"]
    depart = records[SHIELD]["parts"][0]
    arrival = records[FLAME]["parts"][0]
    require(depart["reverse"] and depart["anchors"][7] == arrival["anchors"][6] is not None
            and shield[7] == flame[6], "missing junction")
    back = _meters(shield[7:])
    path = back + _meters(flame[6:])
    alternative = _meters(shield) + _meters(flame)
    require([round(x) for x in (back, path, alternative, alternative - path)] == [64, 211, 265, 54],
            "wrong village distances")
    moved = deepcopy(routes[SHIELD])
    moved["parts"][0]["points"][7][1] -= 44.6
    reject(lambda: project(moved), "point outside ordered trace")
    require(round(_meters(routes[CHURCH]["parts"][0]["points"])) == 202
            and round(_meters(routes[STEP]["parts"][0]["points"])) == 203, "wrong direction")
    require(all(gap["reverse"] for gap in records[EXILE]["links"]), "stairs must allow a return")
    require(not records[GELMIR]["links"][1]["reverse"] and not records[NAIL]["canDepart"],
            "reversed a drop")
    require(not records["walk-03408062e5f37e"]["links"][0]["forward"], "missing crossing became usable")
    crater = records["walk-0b310e560c6506"]["links"][3]
    require(crater["offsetY"] == -429.629 and crater["rise"] == 0, "map origin became a drop")


def _packs(walks, proofs):
    with TemporaryDirectory() as directory:
        path = Path(directory)
        objects = path / "objects"
        objects.mkdir()
        original, enhanced = {}, {}
        stats = write_routes(path, walks, 1_048_576, original)
        again = write_routes(path, walks, 1_048_576, enhanced, connections=proofs)
        require(stats == again and original.items() <= enhanced.items(), "route packing changed")
        restored = {}
        for name in enhanced.keys() - original.keys():
            ref = enhanced[name]
            body = gzip.decompress((objects / (ref["sha256"] + ".bin")).read_bytes())
            require(sha256(body).hexdigest() == ref["contentSha256"], "damaged bucket")
            for key, row in json.loads(body).items():
                require(name == "connections/" + sha256(key.encode()).hexdigest()[:2], "wrong bucket")
                restored[key] = row
        require(proofs == restored, "lost connection")


def _seams(routes, project):
    # The initial audit and the turn builder must reject the same broken crossing.
    # 初检和岔口制作都应拦住同一处损坏的跨图接缝。
    for key in (FRAME, SEAM):
        route = deepcopy(routes[key])
        meters = route["guide"]["length"]
        require(problem(route, meters) is None, "unverified test walk")
        gap, = (row for row in route["receipt"]["gaps"] if row["reason"] == "map_edge")
        if key == FRAME:
            gap["frameOffset"][1] += 1
        else:
            gap["nokronSeam"]["width"] = 0
        require(problem(route, meters) == "unverified_transfer:map_edge", "bad seam accepted by audit")
        reject(lambda: project(route), "unverified map edge")


def _detours(routes, pins, tiles, project):
    # Replacing both lines with a real edge midpoint used to hide a collision with the chest.
    # 同时修改折线和原轨迹后，旧检查会接受被宝箱挡住的共边中点。
    for key, turns in pins.items():
        faces = read_faces(tiles, [routes[key]])
        for turn in turns:
            moved = deepcopy(routes[key])
            part = moved["parts"][turn["part"]]
            i = turn["trace"]
            edges = faces[tuple(part["faces"][i - 1])]
            edge, = (e for e in edges if e.edge == turn["edge"])
            without_turn = {key: [pin for pin in turns if pin != turn]}
            reject(lambda: project(moved, without_turn), "trace missed crossing")
            for invalid in (edge.midpoint(), edge.a, edge.b, edge.at(1 - turn["fraction"])):
                wrong = [round(x, 4) for x in invalid]
                part["points"][turn["display"]] = part["trace"][i] = wrong
                reject(lambda: project(moved), "trace missed crossing")
            missing = deepcopy(routes[key])
            del missing["parts"][turn["part"]]["points"][turn["display"]]
            reject(lambda: project(missing), "missing measured turn")


def verify(root: Path, audit: Path, terrain: Path, connections: Path, crossings: Path, crossings_digest: str):
    root = root.resolve(strict=True)
    pointer = load_active_artifact_manifest(root)
    registries, starts = read_registries(root, pointer)
    evidence, origins, _, departures = inventory(root / "data", audit)
    require(origins.items() <= starts.items(), "different walk origins")
    records, _ = load_connections(connections, root, registries, evidence["mapAudit"])
    tiles = Terrain(terrain)
    measured = read_crossings(crossings, crossings_digest, pointer["snapshotId"], origins)

    def project(route, table=measured):
        key = route["id"]
        return connection(tiles, route, records[key]["digest"], key in departures, crossings=table)

    walks, routes, sample = [], {}, {}
    for key in (SHIELD, FLAME, MUSHROOM, EXILE, GELMIR, NAIL, CHURCH, STEP,
                "walk-63c0e0168fa6a0", "walk-03408062e5f37e", "walk-fc5b45af132307", "grace-6b06c05519b196",
                FRAME, "walk-ff222ccbeda00c", SEAM, "walk-93996d9478d55f", *measured):
        body = read_walk(root, key, starts[key], pointer["snapshotId"], {})
        walks.append(Walk(starts[key], key, body))
        route = routes[key] = json.loads(body)
        checksum = sha256(body).hexdigest()
        sample[key] = records[key]
        check_connection(records[key], checksum, route)
        require(records[key] == project(route), f"unexpected projection {key}")
    _village(routes, records, project)
    _seams(routes, project)
    _detours(routes, measured, tiles, project)
    _packs(walks, sample)

    changed = deepcopy(records[GELMIR])
    changed["links"][1]["reverse"] = True
    reject(lambda: check_connection(changed, changed["digest"], routes[GELMIR]), "unverified direction")
    for field, value, reason in (("digest", "0" * 64, "wrong walk"), ("file", "/local", "wrong walk")):
        changed = {**records[SHIELD], field: value}
        reject(lambda: check_connection(changed, records[SHIELD]["digest"], routes[SHIELD]), reason)
    changed = deepcopy(records[SHIELD])
    changed["parts"][0]["anchors"].pop()
    reject(lambda: check_connection(changed, changed["digest"], routes[SHIELD]), "invalid anchors")
    print(f"checked {len(records)} registered walks, {len(walks)} transfer and terrain fixtures, "
          f"{sum(map(len, measured.values()))} measured turns")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--crossings-digest", required=True)
    for field in ("root", "audit", "terrain", "crossings", "connections"):
        parser.add_argument("--" + field, type=Path, required=True)
    verify(**vars(parser.parse_args()))
