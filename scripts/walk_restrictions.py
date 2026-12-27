"""Project verified terrain and seal conditions before removing the navigation meshes.
在移除导航面之前，提取已核验的地形和封印条件。
"""

from itertools import pairwise
from math import cos, dist, isfinite, radians, sin
from pathlib import Path
from typing import NamedTuple

from scripts.snapshot_reader import DIGEST, content_digest, read_manifest


class _Seal(NamedTuple):
    flag: int
    center: tuple[float, float, float]
    rotation: tuple[float, float, float]

    def local_points(self, points):
        # Undo the scene's fixed-axis X-Z-Y rotation to place the seal in the local XY plane.
        # 按相反顺序撤销场景沿固定轴的旋转，让封印落在局部横轴和竖轴构成的平面内。
        rx, ry, rz = map(radians, self.rotation)
        sx, cx, sy, cy, sz, cz = sin(rx), cos(rx), sin(ry), cos(ry), sin(rz), cos(rz)
        x0, y0, z0 = self.center
        for x, y, z in points:
            x, y, z = x - x0, y - y0, z - z0
            x, z = x * cy - z * sy, x * sy + z * cy
            x, y = x * cz + y * sz, y * cz - x * sz
            yield x, y * cx + z * sx, z * cx - y * sx

    def crosses(self, points):
        for (x, y, z), (u, v, w) in pairwise(self.local_points(points)):
            if (z <= 0) == (w <= 0):
                continue
            fraction = z / (z - w)
            if abs(x + (u - x) * fraction) < 2 and -1 < y + (v - y) * fraction < 4:
                return True
        return False


# Pin the normalized private input, without including scene measurements in the tool.
# 公开工具只登记私有输入规范化后的摘要，场景测量值留在资料仓。
REVIEW_DIGEST = "0d8927cf4b3c4b2a2860223bff8547db1b30b6173de96d64101b8f269f218e5d"


def _vector(values):
    if (not isinstance(values, list) or len(values) != 3
            or not all(type(v) in (float, int) and isfinite(v) for v in values)):
        raise ValueError("Invalid seal coordinates or rotation")
    return tuple(values)


class WalkReview(NamedTuple):
    seals: dict[str, tuple[_Seal, ...]]
    impact: dict[str, tuple[str, str]]
    impact_prefix: str
    origin: str
    floor: str
    digest: str

    @classmethod
    def read(cls, path: Path, snapshot: str):
        data = read_manifest(path)
        if data.get("schema") != "walk-review@1" or data.get("snapshotId") != snapshot:
            raise ValueError("Walk review does not match the snapshot")
        if content_digest(data) != REVIEW_DIGEST:
            raise ValueError("Walk review changed since approval")
        seals = {}
        for mesh, rows in data["seals"].items():
            seals[mesh] = tuple(_Seal(row["flag"], _vector(row["center"]), _vector(row["rotation"]))
                                for row in rows)
        impact = {row["mesh"]: (row["map"], state) for state, row in data["impact"].items()}
        returns = data["returns"]
        if (not seals or not all(seals.values()) or len(impact) != 2 or set(data["impact"]) != {"intact", "crater"}
                or not returns["origin"] or not returns["floor"] or not DIGEST.fullmatch(returns["digest"])):
            raise ValueError("Incomplete walk review")
        prefixes = {mid.rpartition("_")[0] for mid, _ in impact.values()}
        if len(prefixes) != 1 or "" in prefixes:
            raise ValueError("Impact variants must share a map")
        return cls(seals, impact, prefixes.pop() + "_", returns["origin"], returns["floor"], returns["digest"])


def _collect_conditions(route, restrictions, review):
    # Several maps share coordinates. A seal only applies to a matching navigation mesh.
    # 多个世界会复用坐标，所以每个门洞都必须绑定到对应的导航面。
    key = route["id"]
    flags = set()
    terrain = set()
    for part in route["parts"]:
        meshes = {face[0] for face in part["faces"]}
        for mesh in meshes & review.seals.keys():
            for seal in review.seals[mesh]:
                if seal.crosses(part["points"]):
                    flags.add(f"flag:{seal.flag}")
        terrain.update(meshes & review.impact.keys())
    if flags:
        restrictions["gates"][key] = sorted(flags)

    # The existing crater table already pairs grace routes with their detours.
    # 赐福间的路线已在陨石坑改道表中成对登记。
    if not key.startswith("walk-"):
        return
    receipt = route["receipt"]
    if receipt.get("map", "").startswith(review.impact_prefix):
        faces = route["parts"][0]["faces"]
        if not faces or faces[0][0] not in review.impact or review.impact[faces[0][0]][0] != receipt["map"]:
            raise ValueError(f"Impact terrain at departure changed: {key}")
    if not terrain:
        return
    if len(terrain) != 1:
        raise ValueError(f"Mixed impact terrain: {key}")
    mesh, = terrain
    _, state = review.impact[mesh]
    if receipt.get("variant") is not (state == "crater"):
        raise ValueError(f"Impact terrain disagrees with receipt: {key}")
    restrictions["terrain"][key] = state


def _return_length(route, proof, names, edge, floor):
    key = route["id"]
    origin, destination, meters, _ = edge
    if (route["origin"] != origin or proof["canDepart"] is not True or proof["links"]
            or len(proof["parts"]) != 1 or len(route["parts"]) != 1
            or route.get("returnParts") or route["receipt"].get("gaps")):
        raise ValueError(f"Unverified return path: {key}")
    points = route["parts"][0]["points"]
    part = proof["parts"][0]
    anchors = part["anchors"]
    if (part["floor"] != floor or part["reverse"] is not True or len(points) < 2
            or len(anchors) != len(points) or not anchors[0] or not anchors[-1]):
        raise ValueError(f"Unverified return anchors: {key}")
    if meters != round(sum(dist(a, b) for a, b in pairwise(points))):
        raise ValueError(f"Return distance changed: {key}")
    for field, start, end in (("guide", origin, destination), ("retrace", destination, origin)):
        guide = route.get(field, {})
        steps = guide.get("steps", [])
        if (guide.get("length") != meters or len(steps) < 2 or steps[0][1] != 0
                or steps[-1][1] != len(points) - 1 or any(step[0] != 0 for step in steps)
                or any(a[1] > b[1] for a, b in pairwise(steps))
                or f"「{names[start][0]}」" not in steps[0][4]
                or f"「{names[end][0]}」" not in steps[-1][4]):
            raise ValueError(f"Invalid {field} for return: {key}")
    return meters


class WalkRestrictions:
    def __init__(self, registries, proofs, review: WalkReview):
        self.review = review
        self.book = registries["grace-walks"]
        self.names = registries["player-guide"]["graces"]
        self.proofs = proofs
        self.conditions = {"gates": {}, "terrain": {}, "returns": {}}
        self.records = []

    def collect(self, route):
        _collect_conditions(route, self.conditions, self.review)
        key = route["id"]
        edge = self.book["routes"].get(key)
        if not edge or edge[1] != self.review.origin or edge[0] in self.book["pairs"].get(self.review.origin, {}):
            return
        proof = self.proofs[key]
        meters = _return_length(route, proof, self.names, edge, self.review.floor)
        anchors = proof["parts"][0]["anchors"]
        world = "intact" if key in self.book.get("crater", {}) else "both"
        self.records.append([key, edge[0], edge[1], world, proof["digest"], anchors[0], anchors[-1],
                             self.conditions["gates"].get(key, [])])
        self.conditions["returns"][key] = meters

    def export(self):
        if content_digest(sorted(self.records)) != self.review.digest:
            raise ValueError("Return walks have changed since review")
        return self.conditions
