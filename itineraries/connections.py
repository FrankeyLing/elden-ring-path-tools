"""Verify possible turns on the original walk, in its original point order.
按完整路线的原始点序，核实玩家可折返和转向的位置。
"""

from collections import defaultdict
import json
import math

from cartography.geometry.objects import require
from evidence.routes import map_seam
from scripts.connection_proofs import space, transfer

from .actions import identity
from .catalog import _read
from .terrain import portal, read_faces, terrain_name, verify_corridor


def read_crossings(path, digest, snapshot, routes):
    """Bind measured edge fractions to the exact route and segment under review.
    实测过点按路线和路段登记，同一处绕障可供多条路线复用。
    """
    data = json.loads(_read(path, digest))
    require(data["snapshotId"] == snapshot and data["schema"] == 1, "different crossing edition")
    crossings = {}
    for group in data["groups"]:
        require(group["routes"] and group["pins"], "empty crossing group")
        for pin in group["pins"]:
            require(all(type(pin[k]) is int and pin[k] >= 0 for k in ("part", "trace", "display", "edge"))
                    and 0 < pin["fraction"] < 1 and pin["fraction"] != 0.5, "invalid measured crossing")
        for key in group["routes"]:
            require(key in routes and key not in crossings, f"unknown or repeated walk: {key}")
            crossings[key] = group["pins"]
    return crossings


def _anchors(part, faces, route, pins):
    sources = route["sources"]
    path = part["faces"]
    floor, = {space(name) for name, _ in path}
    points = part["points"]
    owners = {name: sources[terrain_name(sources, name)] for name, _ in path}
    crossings = defaultdict(list)

    def collect(left, right, middle):
        key = tuple(round(x, 4) for x in middle)
        crossings[key].append(sorted((left, right)))

    verify_corridor(faces, part, route=route, crossing=collect, pins=pins)
    anchors = []
    for i, xyz in enumerate(points):
        if i == 0 or i == len(points) - 1:
            face, = path[:1] if i == 0 else path[-1:]
            support = [face]
        else:
            # Shared screen coordinates cannot identify a floor or a boundary edge.
            # 地图上重合的两个点，可能属于不同楼层或相邻的两条边。
            choices = crossings.get(tuple(xyz), ())
            if len(choices) != 1:
                anchors.append(None)
                continue
            support, = choices
        anchors.append(identity(xyz, [(owners[name], name, face) for name, face in support]))
    return {"floor": floor, "anchors": anchors, "reverse": True}


def _edge(gap, part, other, faces, sources):
    # A valid outbound crossing still needs matching terrain on both sides to allow a return.
    # 正向接缝通过核对后，两侧地形也须吻合才能允许折返。
    require(map_seam(gap, part, other, sources), "unverified map edge")
    source, target = tuple(part["faces"][-1]), tuple(other["faces"][0])
    boundary = gap.get("subedge") or gap.get("boundary")
    if not boundary:
        if "nokronSeam" in gap:
            seam = gap["nokronSeam"]
            require(seam["left"] == sources[terrain_name(sources, source[0])]
                    and seam["right"] == sources[terrain_name(sources, target[0])], "wrong seam geometry")
            return portal(faces, source, target) is not None
        return False
    for key, side in ((source, "left"), (target, "right")):
        row = boundary[side]
        require(key == (row["file"], row["face"]) and
                row["digest"] == sources[terrain_name(sources, key[0])], "wrong boundary")
        edges = faces[key]
        # Subedges use a face-local index. Tile boundaries use the global edge index.
        # 子边按当前地面内的序号定位，地块边界按整张地形的边号定位。
        for index, edge in enumerate(edges):
            if (index if "subedge" in gap else edge.edge) == row["edge"]:
                break
        else:
            raise ValueError("missing boundary edge")
        if edge.flag != 4 or edge.neighbour >= 0:
            return False
        for point in row["interval"]:
            if math.dist(edge.a, point) + math.dist(point, edge.b) > math.dist(edge.a, edge.b) + 0.001:
                return False
    pairs = zip(boundary["left"]["interval"], boundary["right"]["interval"], strict=True)
    # Each lip belongs to its own frame. Compare only after validating both native edges.
    # 两侧门槛各用原场景坐标。两条原始边都通过核验后再换算比较。
    if "frameOffset" in gap:
        offset = gap["frameOffset"]
        require("subedge" in gap and len(offset) == 3 and all(map(math.isfinite, offset))
                and gap.get("frameSource") and gap.get("frameDigest") and gap.get("frameCells"),
                "unregistered frame boundary")
        for side, pin in (("left", gap["end"]), ("right", gap["start"])):
            a, b = boundary[side]["interval"]
            require(math.dist(a, b) > 0 and math.dist(pin, [(x + y) / 2 for x, y in zip(a, b)]) < .0001,
                    "off-centre frame boundary")
        return all(math.dist([v + d for v, d in zip(a, offset, strict=True)], b) < .0001 for a, b in pairs)
    return all(math.dist(a, b) < 0.1 for a, b in pairs)


def _link(gap, part, other, faces, sources):
    seam = gap["reason"] == "map_edge" and _edge(gap, part, other, faces, sources)
    return transfer(gap, part["points"][-1], other["points"][0], reversible_seam=seam)


def _object_floor(part, gap):
    stone = gap["stones"]
    (name, _), = part["faces"]
    points = [leg["point"] for leg in stone["legs"]]
    part_name = stone["part"].lower()
    expected = part_name.rsplit("_", 1)[0] + "_h" if part_name.startswith("aeg") else part_name
    require(gap["reason"] == "stone_steps" and name == expected + ".hkx"
            and points[-len(part["points"]):] == part["points"], "wrong object landing")
    return {"floor": stone["map"], "anchors": [None] * len(part["points"]), "reverse": False}


def _gate_floor(part, gap, trigger):
    mechanism = gap["mechanism"]
    require(gap["reason"] == "encounter_gate" and part["points"] == part["trace"]
            and all(mechanism[k] == trigger[k] for k in ("map", "sceneDigest", "eventDigest", "profile"))
            and all("m" + file[1:12] == trigger["map"] for file, _ in part["faces"]), "wrong gate approach")
    return {"floor": trigger["map"], "anchors": [None] * len(part["points"]), "reverse": False}


def connection(terrain, route, digest, can_depart, *, crossings):
    """Use registered floor data only. A final approach does not join two parts.
    只采用已登记的地面证据。接近目标的最后一步不构成两段路之间的连接。
    """
    parts = route["parts"]
    receipt = route["receipt"]
    gaps = receipt.get("gaps", [])
    if receipt.get("approachOnly"):
        require(gaps[-1]["reason"] == "approach", "unregistered approach")
        gaps = gaps[:-1]
        can_depart = False
    require(len(gaps) == len(parts) - 1, "wrong number of crossings")
    # A landing on a scene object has no native floor edges to reverse.
    # 场景物件上的落脚点缺少原生地形边，不能据此连接返程。
    objects = {i: _object_floor(p, gaps[i - 1]) for i, p in enumerate(parts)
               if i and p["faces"][0][0].startswith(("aeg", "h"))}
    if parts[0]["faces"][0][0].startswith("l"):
        objects[0] = _gate_floor(parts[0], gaps[0], receipt["trigger"])
    ground = [dict(p, faces=[]) if i in objects else p for i, p in enumerate(parts)]
    faces = read_faces(terrain, [dict(route, parts=ground)])
    sources = route["sources"]
    pins = defaultdict(list)
    for pin in crossings.get(route["id"], ()):
        index = pin["part"]
        require(index < len(parts) and index not in objects, "measured crossing outside ground")
        pins[index].append(pin)
    floors = [objects[i] if i in objects else _anchors(part, faces, route, pins.get(i, ()))
              for i, part in enumerate(parts)]
    links = [_link(gap, parts[i], parts[i + 1], faces, sources) for i, gap in enumerate(gaps)]
    can_depart = can_depart and floors[-1]["reverse"] and all(g["forward"] for g in links)
    return {"routeId": route["id"], "digest": digest, "canDepart": can_depart, "parts": floors, "links": links}
