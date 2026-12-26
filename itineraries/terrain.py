"""Read and validate only the faces used by the selected complete routes.
逐份读取地形，保留精选路线经过的地面。
"""

from array import array
from collections import defaultdict
from dataclasses import dataclass
from functools import lru_cache
import gzip
from hashlib import sha256
import json
import math
from pathlib import Path
import re

from cartography.geometry.calibration import grid_world
from cartography.geometry.objects import require


def world(mid, point):
    if mid[:3] not in ("m60", "m61"):
        return point
    _, i, j, scale = mid.split("_")
    x, y, z = point
    u, v = grid_world(int(i), int(j), x, z, level=int(scale[-1]))
    return [u, y, v]


@dataclass(frozen=True)
class Side:
    edge: int
    reverse: int
    neighbour: int
    a: list
    b: list
    flag: int

    def midpoint(self):
        return [(x + y) / 2 for x, y in zip(self.a, self.b)]

    def meets(self, other, tolerance):
        return math.dist(self.a, other.b) < tolerance and math.dist(self.b, other.a) < tolerance


def _face(mid, mesh, index):
    start, count, _ = mesh["faces"][3 * index:3 * index + 3]
    require(index >= 0 and count >= 3 and start >= 0 and start + count <= mesh["edgeCount"],
            f"{mid}: invalid face {index}")

    def vertex(number):
        require(0 <= number < mesh["vertexCount"], f"{mid}: invalid vertex {number}")
        point = mesh["vertices"][3 * number:3 * number + 3]
        require(len(point) == 3 and all(map(math.isfinite, point)), f"{mid}: invalid position")
        return world(mid, point)

    for edge in range(start, start + count):
        a, b, reverse, neighbour, flag = mesh["edges"][edge * 5:edge * 5 + 5]
        yield Side(edge, reverse, neighbour, vertex(a), vertex(b), flag)


def _transition(mesh, mid, record, left, right):
    def endpoint(edge):
        require(0 <= edge < mesh["edgeCount"], "unknown transfer edge")
        a, b, reverse, target, flag = mesh["edges"][5 * edge:5 * edge + 5]
        require(min(a, b) >= 0 and max(a, b) < mesh["vertexCount"], "invalid transfer vertex")
        p, q = (mesh["vertices"][3 * i:3 * i + 3] for i in (a, b))
        return reverse, target, flag, world(mid, [(u + v) / 2 for u, v in zip(p, q)])

    edge, other = record["edge"], record["opposite"]
    rev, to_face, forward, depart = endpoint(edge)
    back, from_face, reverse, arrival = endpoint(other)
    require((rev, back, to_face, from_face) == (other, edge, right, left), "wrong transition faces")
    require(record["flags"] == [forward, reverse] and forward == 20 and reverse in (20, 52),
            "disabled transition")
    require(math.dist(depart, record["depart"]) < 0.0001 and math.dist(arrival, record["arrival"]) < 0.0001,
            "wrong transition anchors")
    require(0.1 < math.dist(depart, arrival) < 16 and arrival[1] - depart[1] < (0.1 if reverse == 52 else 4.8),
            "impossible transfer")


class Terrain:
    """Keep a bounded tile cache for a single frozen inventory.
    同一份冻结清单中的地形可在多个批次之间复用，缓存容量固定。
    """

    def __init__(self, root: Path):
        inventory = json.loads((root / "inventory.json").read_bytes())
        self.inventory = inventory

        @lru_cache(maxsize=640)
        def meshes(name):
            payload = (root / name).read_bytes()
            require(sha256(payload).hexdigest() == inventory[name], f"{name}: corrupt terrain")
            document = json.loads(gzip.decompress(payload))
            # Keep only the arrays used for walking. A full tile also contains other movement classes.
            # 地形包含多种移动方式，步行验证只保留所需的地面、边和顶点数组。
            return {
                row["file"]: {
                    "faces": array("q", row["faces"]), "edges": array("q", row["edges"]),
                    "vertices": array("d", row["vertices"]), "vertexCount": row["vertexCount"],
                    "edgeCount": row["edgeCount"],
                }
                for row in document["navmeshes"] if row["file"].startswith(("n", "q"))
            }

        @lru_cache(maxsize=32768)
        def face(name, file, index):
            return tuple(_face(name[:12], meshes(name)[file], index))

        self.meshes = meshes
        self.face = face


def terrain_name(sources, file):
    """A changed overworld tile can retain its original internal mesh name.
    地表发生变化时，地形文件内部可能沿用旧名称。
    """
    name = "m" + file[1:12] + ".json.gz"
    if name in sources:
        return name
    variants = [k for k in sources if k[:10] == name[:10] and k[11:] == name[11:]]
    require(file[1:4] in ("60_", "61_") and len(variants) == 1, f"missing terrain {name}")
    return variants[0]


def read_faces(terrain: Path | Terrain, routes):
    tiles = terrain if isinstance(terrain, Terrain) else Terrain(terrain)
    requested = defaultdict(set)
    transfers = defaultdict(list)
    for route in routes:
        for name, digest in route["sources"].items():
            require(tiles.inventory.get(name) == digest, f"{route['id']}: unregistered terrain {name}")
            require(re.fullmatch(r"m\d{2}_\d{2}_\d{2}_\d{2}\.json\.gz", name), "invalid terrain file")
        for i, gap in enumerate(route.get("receipt", {}).get("gaps", [])):
            if gap["reason"] != "native_transfer":
                continue
            record = gap["transition"]
            file, left = route["parts"][i]["faces"][-1]
            target, right = route["parts"][i + 1]["faces"][0]
            tile = terrain_name(route["sources"], file)
            require(record["digest"] == route["sources"][tile], "stale transition")
            require(file == target and record["map"] in (tile[:12], "m" + file[1:12]), "unexpected transfer tile")
            transfers[tile].append((file, record, left, right))
        for part in route["parts"] + route["returnParts"]:
            for file, face in part["faces"]:
                require(re.fullmatch(r"[nq]\d{2}_\d{2}_\d{2}_\d{2}_\d+(?:_[0-3])?\.hkx", file),
                        f"unknown mesh {file}")
                tile = terrain_name(route["sources"], file)
                requested[tile].add((file, face))

    faces = {}
    for name, wanted in sorted(requested.items()):
        meshes = tiles.meshes(name)
        for file, record, left, right in transfers[name]:
            _transition(meshes[file], name[:12], record, left, right)
        for key in wanted:
            file, index = key
            require(key not in faces, "mixed variants of the same terrain")
            faces[key] = tiles.face(name, file, index)
    return faces


def portal(faces, left, right):
    seam = left[0] != right[0]
    # A native edge must refer back to its paired edge. At a seam the two boundary
    # segments run in opposite directions and must coincide in three dimensions.
    # 原生边必须与反向边相互引用。跨地形的接缝须在三维空间内反向重合。
    for a in faces[left]:
        if a.flag != 4 or (seam and a.neighbour >= 0) or (not seam and a.neighbour != right[1]):
            continue
        for b in faces[right]:
            if b.flag != 4:
                continue
            if seam:
                if b.neighbour < 0 and a.meets(b, 0.1) and math.dist(a.midpoint(), b.midpoint()) <= 0.08:
                    return [(x + y) / 2 for x, y in zip(a.midpoint(), b.midpoint())]
            elif (b.neighbour == left[1] and a.reverse == b.edge and b.reverse == a.edge
                  and a.meets(b, 0.01)):
                return a.midpoint()
    return None


def verify_corridor(faces, part, *, archived=False, crossing=None):
    path = [tuple(face) for face in part["faces"]]
    require(path and len(part["points"]) >= 2, "empty corridor")
    joins, retired = [], []
    for index, (left, right) in enumerate(zip(path, path[1:])):
        seam = left[0] != right[0]
        if seam:
            joins.append(index)
        middle = portal(faces, left, right)
        if middle is None:
            require(seam and archived, f"disconnected faces: {left} -> {right}")
            retired.append({"left": left, "right": right})
        elif crossing is not None:
            crossing(left, right, middle)
    require(joins == part["joins"], "unrecorded seam")
    return retired
