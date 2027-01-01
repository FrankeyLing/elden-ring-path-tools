"""Admit reviewed pickup walks without changing the frozen acquisition catalog.
在保留原始取物目录的前提下，登记已经复核的步行路线。
"""

from collections import defaultdict
from copy import deepcopy
from itertools import pairwise
from math import dist
import re

from evidence.arenas import exit_record
from evidence.lifts import validate_ride
from scripts.connection_proofs import check_connection, return_climb, transfer, walk_meters, walk_relief
from scripts.pickup_descents import LANDING_SURVEYS
from scripts.pickup_detours import _measured_crossing, rebuild_detour
from scripts.pickup_branches import platform_approach, rebuild_branch
from scripts.pickup_arcade import rebuild_arcade
from scripts.pickup_floors import rebuild_floor
from scripts.pickup_ground import rebuild_approach
from scripts.pickup_moat import rebuild_moat
from scripts.snapshot_reader import content_digest


def _check_stance(old, new, retained, key, *, landing):
    """Check the ground around a stance and return the change in face count.
    核对站位附近的地面，返回地形面数量的变化。
    """
    trace, points = new["trace"], new["points"]
    cursor = iter(trace)
    if (len(points) < 2 or len(trace) != len(new["faces"]) + 1
            or trace[0] != points[0] or trace[-1] != points[-1]
            or not all(point in cursor for point in points)):
        raise ValueError(f"Inconsistent stance trace: {key}")

    before, after = len(old["faces"]), len(new["faces"])
    delta = after - before
    span = slice(-retained, None) if landing else slice(retained)
    if (retained < 1 or retained > min(before, after) or max(before, after) - retained > 3
            or old["faces"][span] != new["faces"][span] or old["trace"][span] != trace[span]
            or new["joins"] != [j + (delta if landing else 0) for j in old["joins"]]):
        raise ValueError(f"Changed ground beyond stance: {key}")
    return delta


def _ladder_event(gap, key):
    action = gap.get("ladder", {})
    registration = action.get("registration")
    # Composite scenes prefix the original tile name to a ladder part.
    # 合并场景中的梯子部件名可能带有原始地块前缀。
    part = re.sub(r"^m[0-9]{2}(?:_[0-9]{2}){3}-", "", action.get("part", ""))
    rise = gap["start"][1] - gap["end"][1]
    if (gap["reason"] != "ladder" or not isinstance(registration, list) or len(registration) != 4
            or not all(type(n) is int and n >= 0 for n in registration)
            or not action.get("entity") or not action.get("scene") or not action.get("model")
            or not part.startswith(action["model"] + "_")
            or not rise or action.get("up") is not (rise > 0)):
        raise ValueError(f"Invalid ladder event: {key}")
    return {field: action[field] for field in ("entity", "registration", "scene", "up")}


# Bind the placements, model markers, registration and constructor call to the exact descent.
# 按下梯站位核对梯子摆放、模型标记、登记事件和初始化调用。
_DESCENT_RETURNS = {
    "a218bc892c880958ea811aa2ef895cab414a035dc73e8ec799e4012f279b5d33",
    "ab173209068269670d8916b82d64245515db641928df0ebdf109594381a93d9d",
    "364b16d422b1afcf2a62a11d8803e528790d8dc32cd4ba67f65032ab270dea96",
    "4ec0aedd06a3f7ed6e9313664bffc0d03c00200b35d6a46848ec78a65724d089",
    "7d637b80bd4a53b04292b75963b9f797b8a1ff93567a3515f5126f9e10e1ffd4",
}


def _ladder_descent(route, patch):
    """Replace a single native drop with the surveyed ladder on the same floor pair.
    用同一对楼层之间实测的下行梯子替换原来的单向落差。
    """
    key = route["id"]
    receipt = route["receipt"]
    if len(receipt["gaps"]) != 1 or receipt["gaps"][0]["reason"] != "native_transfer":
        raise ValueError(f"Expected one native transfer: {key}")
    first, last = route["parts"]
    upper, lower = patch["parts"]
    updated = patch["receipt"]
    gap, = updated["gaps"]
    event = _ladder_event(gap, key)
    if event["up"] or event["scene"] != receipt["gaps"][0]["transition"]["map"]:
        raise ValueError(f"Invalid ladder event: {key}")

    # Count retained faces from the ends furthest from the ladder.
    # 两段路线都从远离梯子的一端开始核对保留的地形面。
    top, foot = patch["retained"]
    before = _check_stance(first, upper, top, key, landing=False)
    after = _check_stance(last, lower, foot, key, landing=True)
    expected = dict(receipt, gaps=[gap], count=receipt["count"] + before + after)
    trigger = receipt.get("trigger") or {}
    if "wakeEdge" in trigger:
        index = trigger["wakeEdge"]
        if not len(last["trace"]) - foot <= index < len(last["trace"]) - 1:
            raise ValueError(f"Invalid ambush edge: {key}")
        expected["trigger"] = dict(trigger, wakeEdge=index + after)
    if updated != expected:
        raise ValueError(f"Changed pickup receipt: {key}")
    route.update(parts=[upper, lower], receipt=expected)
    route.pop("terrain", None)
    return patch["proof"]


def bind_descents(records, descents):
    """Resolve each signed approach once, before admitting its pickup sites.
    在登记取物地点之前，统一解析经核验的共用下坡路线。
    """
    if not isinstance(descents, dict):
        raise ValueError("Invalid descent survey")
    result = records.copy()
    used = defaultdict(set)
    for key, row in records.items():
        if "descent" not in row:
            continue
        patch = row["descent"]
        name, fork = patch["reference"], patch["fork"]
        shared = descents.get(name)
        if not shared or fork not in shared["forks"] or shared["origin"] != row["origin"]:
            raise ValueError(f"Unknown descent or fork: {key}")
        used[name].add(fork)
        guide = row["guide"].copy()
        for field in ("steps", "labels"):
            guide[field] = shared["guide"][field] + guide[field]
        result[key] = dict(row, guide=guide, descent=dict(patch, reference=shared))
    if used != {name: set(shared["forks"]) for name, shared in descents.items()}:
        raise ValueError("Unused descent or fork")
    return result


def _native_descent(route, row, original):
    """Replace one approach and keep the original suffix from its first common face.
    更换一处下坡走法，从第一块共用地形面起沿用原路线。
    """
    key, patch = route["id"], row["descent"]
    source = patch["reference"]
    upper, gap = source["upper"], source["gap"]
    old, tail = route["parts"]
    previous, = route["receipt"]["gaps"]
    fork = source["forks"][patch["fork"]]
    cut = fork["offset"]
    # A gap joins the upper trace's end to the lower trace's start.
    # 缺口连接上段终点和下段起点，所以下落时 start 低于 end。
    if (previous["reason"] != "native_transfer" or gap["reason"] != "native_transfer"
            or gap.get("forwardOnly") is not True or gap["start"][1] >= gap["end"][1]
            or content_digest([old, previous]) != source["replaced"]
            or upper["points"][0] != old["points"][0] or upper["joins"] != old["joins"]
            or type(cut) is not int or not 0 < cut < len(tail["faces"])
            or tail["faces"][cut] != fork["face"] or any(j < cut for j in tail["joins"])):
        raise ValueError(f"Invalid descent binding: {key}")

    faces = fork["faces"] + tail["faces"][cut:]
    trace = fork["trace"] + tail["trace"][cut + 1:]
    indices = patch["points"]
    if (len(trace) != len(faces) + 1 or not indices or indices[0] != 0 or indices[-1] != len(faces)
            or any(type(i) is not int for i in indices) or indices != sorted(set(indices))):
        raise ValueError(f"Invalid descent trace: {key}")
    delta = len(fork["faces"]) - cut
    lower = dict(tail, faces=faces, trace=trace, points=[trace[i] for i in indices],
                 joins=[j + delta for j in tail["joins"]])
    parts = [upper, lower]
    link = transfer(gap, upper["points"][-1], lower["points"][0])
    proof = dict(original, links=[link], parts=[
        dict(original["parts"][0], anchors=source["anchors"]),
        dict(original["parts"][1], anchors=patch["anchors"]),
    ])
    # Match the independently replayed shape and junctions before publishing either.
    # 发布前同时比对独立重放的轨迹和岔口凭据。
    stamp = content_digest([parts, gap, row["guide"], proof["parts"], proof["links"]])
    if (stamp != patch["verified"] or lower["points"][-1] != tail["points"][-1]
            or row["guide"]["length"] != walk_meters(parts) or link["reverse"]):
        raise ValueError(f"Descent replay mismatch: {key}")
    route["parts"] = parts
    route["receipt"].update(gaps=[gap], count=sum(len(p["faces"]) for p in parts))
    route.pop("terrain", None)
    route.pop("contours", None)
    return proof


def _boundary(gap):
    # A new stance may move along the edge, never onto another face or across a different seam.
    # 新站位可以沿共边移动，但必须保留两侧的地形面和原始接缝记录。
    boundary = gap["boundary"]

    def edge(side):
        return {k: v for k, v in boundary[side].items() if k != "interval"}

    return boundary["record"], edge("left"), edge("right")


def _corridor(route, row, original):
    """Reroute a reversible floor without moving the pickup or changing its trigger.
    在同一层重走双向通道，保留取物站位和触发条件。
    """
    key, patch = route["id"], row["corridor"]
    receipt = route["receipt"]
    if (len(route["parts"]) != 1 or receipt.get("gaps") or route.get("returnParts")
            or not route.get("retrace") or not original["canDepart"]
            or row["priorMeters"] != route["guide"]["length"]):
        raise ValueError(f"Unexpected corridor source: {key}")

    old, = route["parts"]
    before, = original["parts"]
    part, trace, anchors = patch["part"], patch["trace"], patch["anchors"]
    points, faces = part["points"], part["faces"]
    cursor = iter(trace)
    joins = [i for i, (a, b) in enumerate(pairwise(faces)) if a[0] != b[0]]
    if (part.keys() != old.keys() or len(points) < 2 or len(trace) != len(faces) + 1
            or len(anchors) != len(points) or part["joins"] != joins or not all(p in cursor for p in points)
            or any(trace[i] != points[i] or points[i] != old["points"][i] or faces[i] != old["faces"][i]
                   or anchors[i] != before["anchors"][i] for i in (0, -1))):
        raise ValueError(f"Changed corridor endpoints or ground: {key}")

    guide, back = row["guide"], patch["retrace"]
    meters = walk_meters([part])
    for direction in (guide, back):
        steps = direction["steps"]
        indices = [step[1] for step in steps]
        if (direction["length"] != meters or not steps or len(steps) != len(direction["labels"])
                or indices[0] != 0 or indices[-1] != len(points) - 1 or indices != sorted(set(indices))
                or any(step[0] != 0 for step in steps)):
            raise ValueError(f"Invalid corridor guidance: {key}")
    updated = dict(receipt, count=len(faces), joins=len(joins), reverse=len(back["steps"]),
                   locks=patch["locks"], walls=patch["walls"])
    if content_digest([part, trace, updated, guide, back, anchors]) != patch["verified"]:
        raise ValueError(f"Corridor replay mismatch: {key}")
    route.update(parts=[part], trace=trace, receipt=updated, retrace=back)
    route.pop("terrain", None)
    route.pop("contours", None)
    return dict(original, parts=[dict(before, anchors=anchors)])


def _mixed_transfers(route, links):
    """Check each one-way landing, preserving the direction of every neighbouring step.
    逐处核对单向落点，保留相邻跨步各自的通行方向。
    """
    key = route["id"]
    gaps = route["receipt"]["gaps"]
    parts = route["parts"]
    cues = [step for step in route["guide"]["steps"] if step[-1] == "衔接"]
    if (any(link["kind"] != "native_transfer" for link in links)
            or not any(link["reverse"] for link in links) or len(cues) != len(gaps)
            or route.get("returnParts") or route.get("retrace")):
        raise ValueError(f"Unexpected mixed transfer: {key}")
    for i, (gap, link, cue) in enumerate(zip(gaps, links, cues, strict=True)):
        t = gap["transition"]
        upper, lower = parts[i:i + 2]
        if (cue[:2] != [i, len(upper["points"]) - 1] or cue[4] != gap["detail"]
                or route["sources"][t["map"] + ".json.gz"] != t["digest"]
                or t["fromFace"] != upper["faces"][-1][1] or t["toFace"] != lower["faces"][0][1]
                or t["fromFace"] == t["toFace"] or t["edge"] == t["opposite"]
                or any(k in gap for k in ("mechanism", "frameOffset", "forwardOnly", "stones", "ladder"))):
            raise ValueError(f"Unmatched transfer: {key}")
        if link["reverse"]:
            continue
        a, b = gap["end"], gap["start"]
        drop, span = a[1] - b[1], dist(a[::2], b[::2])
        if (t["flags"] != [20, 52] or "单向" not in cue[4] or t["depart"][1] <= t["arrival"][1]
                or not 0.1 <= drop <= 4.5 or span > 2 or abs(gap["horizontal"] - span) >= 0.01
                or abs(gap["height"] + drop) >= 0.01 or abs(gap["distance"] - dist(a, b)) >= 0.01
                or dist(a, t["depart"]) > 1 or dist(b, t["arrival"]) > 1):
            raise ValueError(f"Unverified drop: {key}")


def _outbound_seam(route, proof):
    """Check the exact crossing point on each recorded edge. Never infer a return.
    核对两条原始边上实际经过的位置。此项只接受有正向凭据的单向接缝。
    """
    key = route["id"]
    receipt = route["receipt"]
    if len(proof["links"]) != 1 or len(route["parts"]) != 2 or len(receipt["gaps"]) != 1:
        raise ValueError(f"Unexpected seam count: {key}")
    link, = proof["links"]
    gap, = receipt["gaps"]
    boundary = gap.get("boundary")
    a, b = route["parts"]
    if (not boundary or gap["reason"] != "map_edge" or link["kind"] != "map_edge"
            or link["reverse"] is not False or link["forward"] is not True
            or any(k in gap for k in ("mechanism", "portal", "frameOffset", "surfaceCheck", "subedge"))
            or route.get("returnParts") or route.get("retrace")
            or gap["end"] != a["points"][-1] or gap["start"] != b["points"][0]
            or not dist(gap["end"], gap["start"]) < .10):
        raise ValueError(f"Unverified outbound seam: {key}")
    pair = sorted(boundary[side]["map"] for side in ("left", "right"))
    record = boundary["record"]
    if (pair[0] == pair[1] or record["pair"] != "_".join(pair) or not re.fullmatch("[0-9a-f]{64}", record["digest"])
            or type(record["row"]) is not int or record["row"] < 0):
        raise ValueError(f"Wrong seam record: {key}")
    pins = []
    for side, face, point in (("left", a["faces"][-1], gap["end"]), ("right", b["faces"][0], gap["start"])):
        row = boundary[side]
        u, v = row["interval"]
        if ([row["file"], row["face"]] != face or row["digest"] != route["sources"][row["map"] + ".json.gz"]
                or dist(u, v) <= 0):
            raise ValueError(f"Wrong terrain at seam: {key}")
        line = list(zip(u, v, point, strict=True))
        t = sum((p-x)*(y-x) for x,y,p in line) / dist(u, v)**2
        pin = [x + t*(y-x) for x,y,p in line]
        if not (0 < t < 1 and dist(pin, point) < .05):
            raise ValueError(f"Off-edge landing: {key}")
        pins.append(pin)
    # Signed one-way walks can land on a close portion of two edges that diverge elsewhere.
    # 两条边的远端可能分开，只在实际经过的落点核对单向通行。
    if not dist(*pins) < .10:
        raise ValueError(f"Separated seam edges: {key}")
    return [{"kind": "map_edge", "reverse": False, "action": content_digest(gap)}]


def _on_walkable_face(vertices, points):
    """Verify a whole approach on one convex, nearly planar ground face.
    核对站位和跨步点之间的整段路都落在同一块近似平坦的凸地形面内。
    """
    from math import isfinite
    if (len(vertices) < 3 or any(len(p) != 3 or not all(map(isfinite, p)) for p in vertices + points)):
        return False

    def cross(u, v, p):
        return (v[0]-u[0])*(p[2]-u[2]) - (p[0]-u[0])*(v[2]-u[2])

    # Use the widest fan triangle so short edges cannot amplify rounding errors in the height.
    # 用扇形剖分中面积最大的三角形复算高度，避免短边放大舍入误差。
    u = vertices[0]
    v, w = max(pairwise(vertices[1:]), key=lambda edge: abs(cross(u, *edge)))
    area = cross(u, v, w)
    if abs(area) < 0.01:
        return False
    sign = 1 if area > 0 else -1
    for p in vertices + points:
        height = (u[1]*cross(p, v, w) + v[1]*cross(p, w, u) + w[1]*cross(p, u, v)) / area
        if abs(p[1]-height) > 0.05:
            return False
        for a, b in pairwise(vertices + vertices[:1]):
            length = dist(a[::2], b[::2])
            if length == 0 or sign*cross(a, b, p) < -0.0001*length:
                return False
    return True


def _approach(route, gap, faces):
    """Measure the step between paired native edges, with both approaches checked separately.
    在原生边之间测量跨距，分别核验抵达起步点和离开落脚点的两段地面。
    """
    t = gap["transition"]
    a, b = gap["end"], gap["start"]
    start, end = t["depart"], t["arrival"]
    left, right = route["parts"]
    file, face = left["faces"][-1]
    if (len(faces) != 2 or right["faces"][0] != [file, t["toFace"]] or face != t["fromFace"]
            or face == t["toFace"] or route["sources"][t["map"] + ".json.gz"] != t["digest"]
            or a != left["points"][-1] or b != right["points"][0]
            or not 0.1 < dist(start, end) <= 2.5
            or max(dist(a, start), dist(end, b)) > 2.5
            or abs(gap["distance"] - dist(a, b)) >= 0.01
            or abs(gap["height"] - (b[1]-a[1])) >= 0.01
            or abs(gap["horizontal"] - dist(a[::2], b[::2])) >= 0.01
            or not _on_walkable_face(faces[0], [a, start])
            or not _on_walkable_face(faces[1], [end, b])):
        raise ValueError(f"Unverified approach: {route['id']}")


# The native edge pair and both surveyed surfaces are signed together.
# 原生边对与两侧实测地形面共用同一份摘要。
_DROP_SURVEYS = frozenset({
    "494e8a14986d27e53b4477ba9de516752ea8533bf2cb9ecbbb6403e7011b279c",
    "901d8b86eb21319280fbf3867de594b093b264762bdf7bf89f1703adad28cf4c",
    "bd70be2e49320c91bff7512047b59f9a4767c51dd313497090f14c78ff76444b",
    "fd960b6166d657e2f0391c611ef8a666f71858a476133a33cbf7f8e912dd0679",
})
_SEAM_STEP_SURVEYS = frozenset({
    "0a18eebcdaebdbbe48d45450bb095d10f9dc1a49c83217c77fa9ab6602406a00",
    "31ca6ff6a489638fab57a095d0dbff9f6876d159b9ec13d472391bbce32406b4",
})


def _supported_drop(gap, faces, stances):
    """Keep the original drop limits at both the edge markers and the two projected stances.
    原生边的标记与两侧投影站位都须符合原有下落限制。
    """
    x, y = stances
    a, b = gap["end"], gap["start"]
    t = gap["transition"]
    return (.1 <= x[1] - y[1] <= 4.5 and dist(x[::2], y[::2]) <= 2
            and max(dist(a, x), dist(b, y)) <= 1
            and _supported_approach(faces[0], a, x, t["depart"])
            and _supported_approach(faces[1], b, y, t["arrival"])
            and content_digest([gap, faces, stances]) in _DROP_SURVEYS)


def _seam_and_step(route, proof, surveyed):
    """Validate a reversible file boundary followed by one short step on the same map.
    核验同一张地图内跨文件的双向接缝和随后的一次短跨步。
    """
    key = route["id"]
    seam, step = route["receipt"]["gaps"]
    before, after, last = route["parts"]
    boundary = seam["boundary"]
    a, b = seam["end"], seam["start"]
    t = step["transition"]
    entry, exit_point = step["end"], step["start"]
    cues = [s for s in route["guide"]["steps"] if s[-1] == "衔接"]
    if (not all(link["forward"] and link["reverse"] for link in proof["links"])
            or [link["kind"] for link in proof["links"]] != ["map_edge", "native_transfer"]
            or a != before["points"][-1] or b != after["points"][0] or dist(a, b) >= .1
            or any("frameOffset" in g or "mechanism" in g for g in (seam, step))
            or len(cues) != 2 or cues[0][:2] != [0, len(before["points"]) - 1] or cues[0][4] != seam["detail"]
            or step.get("surfaceCheck") is not True or t["flags"] != [20, 20] or t["edge"] == t["opposite"]
            or abs(entry[1] - exit_point[1]) > 1 or abs(t["depart"][1] - t["arrival"][1]) > 1
            or dist(entry, exit_point) > 2.5 or dist(entry, t["depart"]) > .65 or dist(exit_point, t["arrival"]) > .65):
        raise ValueError(f"Invalid boundary and step: {key}")
    for side, face in (("left", before["faces"][-1]), ("right", after["faces"][0])):
        edge = boundary[side]
        if ([edge["file"], edge["face"]] != face or edge["map"] != t["map"]
                or edge["digest"] != t["digest"] or dist(*edge["interval"]) <= 0):
            raise ValueError(f"Changed boundary support: {key}")
    survey = _surveyed_stances(route, 1, step, surveyed[1])
    if content_digest([seam, step, survey]) not in _SEAM_STEP_SURVEYS:
        raise ValueError(f"Unknown boundary and step: {key}")
    return [{"kind": "map_edge", "reverse": True, "action": content_digest(seam)},
            {"kind": "native_transfer", "reverse": True, "action": content_digest(step), **survey}]


def _surveyed_drop(route, link, surveyed):
    """Separate two verified approaches from a one-way drop between native edges.
    逐段检查两侧站位与边缘之间的地面，再核对原生边之间的单向下落。
    """
    key = route["id"]
    gap, = route["receipt"]["gaps"]
    upper, lower = route["parts"]
    event, = surveyed
    faces, offset = event["faces"], event["faceBase"]
    t = gap["transition"]
    file, face = upper["faces"][-1]
    a, b = gap["end"], gap["start"]
    start, end = t["depart"], t["arrival"]
    cues = [s for s in route["guide"]["steps"] if s[-1] == "衔接"]
    # Transfer indices count faces across files. The signed walk uses indices local to one file.
    # 衔接编号跨文件累计，原始路线按文件内的地形面编号记录站位。
    if (link["kind"] != gap["reason"] or not link["forward"] or link["reverse"]
            or gap["reason"] != "native_transfer" or t["flags"] != [20, 52]
            or type(offset) is not int or offset < 0 or t["fromFace"] != offset + face
            or lower["faces"][0] != [file, t["toFace"] - offset] or t["fromFace"] == t["toFace"]
            or t["edge"] == t["opposite"] or route["sources"][t["map"] + ".json.gz"] != t["digest"]
            or any(k in gap for k in ("mechanism", "frameOffset", "forwardOnly", "stones", "ladder", "surfaceCheck"))
            or len(cues) != 1 or cues[0][:2] != [0, len(upper["points"]) - 1]
            or cues[0][4] != gap["detail"] or "单向" not in gap["detail"]):
        raise ValueError(f"Unverified drop connection: {key}")
    if (a != upper["points"][-1] or b != lower["points"][0]
            or not 0.1 <= a[1] - b[1] <= 4.5 or not 0.1 <= start[1] - end[1] <= 4.5
            or dist(start[::2], end[::2]) > 2 or max(dist(a, start), dist(end, b)) > 1
            or abs(gap["distance"] - dist(a, b)) >= 0.01
            or abs(gap["height"] - (b[1] - a[1])) >= 0.01
            or abs(gap["horizontal"] - dist(a[::2], b[::2])) >= 0.01
            or len(faces) != 2):
        raise ValueError(f"Unverified drop approaches: {key}")
    result = {"kind": "native_transfer", "reverse": False, "action": content_digest(gap),
              "faceBase": offset, "faces": faces}
    if "stances" in event:
        if not _supported_drop(gap, faces, event["stances"]):
            raise ValueError(f"Changed drop stances: {key}")
        result["stances"] = event["stances"]
    elif not (_on_walkable_face(faces[0], [a, start]) and _on_walkable_face(faces[1], [end, b])):
        raise ValueError(f"Unverified drop approaches: {key}")
    return [result]


def _projected_stance(vertices, point):
    """Check membership, then fit the local plane from every unrounded vertex.
    先检查站位落在地形面内，再用全部未舍入的顶点拟合局部平面。
    """
    from math import fsum, isfinite
    if (not 3 <= len(vertices) <= 48
            or any(len(p) != 3 or not all(map(isfinite, p)) for p in vertices + [point])):
        return False
    # A short transfer can start on a concave face. Check the actual stance by ray casting.
    # 短跨步可能从凹多边形内起步，用射线法检查实际站位。
    inside = False
    for a, b in pairwise(vertices + vertices[:1]):
        if (a[2] > point[2]) != (b[2] > point[2]):
            crossing = a[0] + (b[0] - a[0]) * (point[2] - a[2]) / (b[2] - a[2])
            if point[0] < crossing:
                inside = not inside
    if not inside:
        return False

    # Centering removes the constant term from the two normal equations.
    # 以顶点平均位置为原点，两条正规方程就可以消去常数项。
    center = [fsum(axis) / len(vertices) for axis in zip(*vertices)]
    x, y, z = zip(*([p[i] - center[i] for i in range(3)] for p in vertices))

    def dot(u, v):
        return fsum(a * b for a, b in zip(u, v))

    xx, xz, zz, xy, yz = dot(x, x), dot(x, z), dot(z, z), dot(x, y), dot(y, z)
    det = xx * zz - xz * xz
    if det <= 1e-12 * (xx + zz) ** 2:
        return False
    dx, dz = (xy * zz - yz * xz) / det, (yz * xx - xy * xz) / det
    height = center[1] + dx * (point[0] - center[0]) + dz * (point[2] - center[2])
    return abs(point[1] - height) < 0.001


# Each entry binds both directed native edges, all face vertices and the measured stations.
# 每项摘要都绑定两条相反方向的原生边、两侧地形面的全部顶点和实测站位。
_APPROACH_SURVEYS = frozenset({
    "0b55d237fe944a96ab59ad965382b4b23452d29d1c55435e8ffdf1ad87e6fd5d",
    "134fcbad295a08cc391d37bb29cbe5422f77b182d2b7ce652fa183379d52c15e",
    "1c6ca82f01cd1566e2fa7d27969d5f20c272caa75a6d15035e448f941df27a70",
    "364e64213e5ff80b7f4faf3cb98027d307b834b114fe85b5bfdc44a0d118f792",
    "39c10bab7e315f3f8c802f9e5b20b5b495e5b6ca7a860d9a36a1dd52afc5f78e",
    "4d719d44953034954fce3a406acec5f76f9ae6e159766ec7933962c9a89e9a52",
    "520fa35e31be2f9290fe9ecbd67822d6707e68097f31034796ce8a04cbbd53d1",
    "56161f7c7c8b63860ba8956b791379df95133d5ff85fa95563a2702d06a5fcd9",
    "5f684bd71d57119e78105d70a76cceb985f9f6ba65c904dfa0ed4466ea6ddd13",
    "6cd56307ca512c3fb659519bbea33f566e5cc5633039cc4e327e5f160401d39f",
    "767f07db8f775ea72f24387e0444a113d6ac8bf8cb7325e02c83cb78c6829d74",
    "7e381cc6c9c9926bf4ae7a3be68ea011c5c0f96b2610a38efa6127cbcb531335",
    "84524896515e14916164b5406236bade1b377f12665b1976917b0c08b636f0fc",
    "847e288a636d34613bda0bb2e063c5f606eea8cef27a4d8b3bc63293a8cb3b47",
    "8af93826a576f76af4625490927aa9f2c09871ed3f9275c93860d22009cfa5e7",
    "9aa7687dcad5413f0f55eb69f448551e2405c99f90fcecd8129832f31dcdbd7f",
    "c0dedd1b33daeeeff36e15cfcb8caab05e6b1b373f64e7fd8dacd2cb6405300c",
    "daf07738bd5f8bd8e24121c033450ac840e4fdf86af38b3194672fbfc8bdb4e7",
    "f16b83f89a3ecaec3ef5aa03376f0702a0b861211a0fe8197d3258c78658a892",
})


def _supported_approach(vertices, point, stance, marker):
    """Check both projected endpoints and reject every boundary crossing, including tangencies.
    核对接近线两端的投影高度，整段不得穿过或触及地形面边界。
    """
    if (dist(stance, marker) > .06 or dist(point, marker) > 2.5
            or not 0 < dist(point, stance) <= 2.5 or abs(point[1] - stance[1]) > 1
            or not _projected_stance(vertices, point) or not _projected_stance(vertices, stance)):
        return False

    def same_side(a, b, p, q):
        def cross(x):
            return (b[0] - a[0]) * (x[2] - a[2]) - (b[2] - a[2]) * (x[0] - a[0])
        return cross(p) * cross(q) > 0

    # A fitted plane is affine along a line, so the endpoint errors bound the whole approach.
    # 拟合平面沿直线的高度呈线性变化，两端的误差上界也适用于整段接近线。
    return all(same_side(u, v, point, stance) or same_side(point, stance, u, v)
               for u, v in pairwise(vertices + vertices[:1]))


def _supported_step(route, gap, survey):
    """Measure the actual paired crossing separately from the two supported approaches.
    单独测量两条原生边之间的跨距，并核对两侧接近线。
    """
    left, right = route["parts"]
    a, b = gap["end"], gap["start"]
    t = gap["transition"]
    name, face = left["faces"][-1]
    offset = survey["faceBase"]
    u, v = survey["stances"]
    first, last = survey["faces"]
    cues = [s for s in route["guide"]["steps"] if s[-1] == "衔接"]
    if (type(offset) is not int or offset < 0 or face + offset != t["fromFace"]
            or right["faces"][0] != [name, t["toFace"] - offset] or t["fromFace"] == t["toFace"]
            or "m" + name[1:12] != t["map"] or route["sources"][t["map"] + ".json.gz"] != t["digest"]
            or a != left["points"][-1] or b != right["points"][0]
            or len(cues) != 1 or cues[0][:2] != [0, len(left["points"]) - 1] or cues[0][4] != gap["detail"]
            or abs(gap["distance"] - dist(a, b)) >= .01 or abs(gap["height"] - (b[1] - a[1])) >= .01
            or abs(gap["horizontal"] - dist(a[::2], b[::2])) >= .01
            or not .1 < dist(t["depart"], t["arrival"]) <= 2.5
            or not .1 < dist(u, v) <= 2.5 or abs(u[1] - v[1]) > 1
            or not _supported_approach(first, a, u, t["depart"])
            or not _supported_approach(last, b, v, t["arrival"])
            or content_digest([gap, survey]) not in _APPROACH_SURVEYS):
        raise ValueError(f"Unverified two-way approach: {route['id']}")
    return survey


def _surveyed_stances(route, index, gap, event):
    """Bind the two projected stances to the recorded short step and its cue.
    核对短跨步两侧的投影站位、原始衔接和对应指引。
    """
    t = gap["transition"]
    if not 0.1 < dist(t["depart"], t["arrival"]) <= 2.5:
        raise ValueError(f"Unverified projected step: {route['id']}")
    return _projected_crossing(route, index, gap, event)


def _projected_crossing(route, index, gap, event):
    """Verify both landings after the specific step or drop limits have passed.
    跨步或下落符合各自的距离限制后，再复核两侧落点。
    """
    upper, lower = route["parts"][index:index + 2]
    file, face = upper["faces"][-1]
    t = gap["transition"]
    a, b = gap["end"], gap["start"]
    faces, offset = event["faces"], event["faceBase"]
    cues = [s for s in route["guide"]["steps"] if s[-1] == "衔接" and s[0] == index]
    if (type(offset) is not int or offset < 0 or t["fromFace"] != face + offset
            or lower["faces"][0] != [file, t["toFace"] - offset] or t["fromFace"] == t["toFace"]
            or route["sources"][t["map"] + ".json.gz"] != t["digest"]
            or a != upper["points"][-1] or b != lower["points"][0]
            or len(cues) != 1 or cues[0][1] != len(upper["points"]) - 1 or cues[0][4] != gap["detail"]
            or abs(gap["distance"] - dist(a, b)) >= 0.01
            or abs(gap["height"] - (b[1] - a[1])) >= 0.01
            or abs(gap["horizontal"] - dist(a[::2], b[::2])) >= 0.01
            or len(faces) != 2 or not _projected_stance(faces[0], a) or not _projected_stance(faces[1], b)):
        raise ValueError(f"Unverified projected step: {route['id']}")
    return {"faces": faces, "faceBase": offset}


# Verified crossings can be shared by routes that land on the same two faces.
# 只有起落地形面完全相同的路线才能复用已核验的动作。
_STONE_SURVEYS = LANDING_SURVEYS | frozenset({
    "29bbe689f2c0ffdbac08fc2379743ee104117c1ab00e70201ff1e93f541706d9",
    "66767ad802d5d8f87f77daf39b1242df1ad1e76478fe4b3d1c2a79720de75c19",
    "df644b0b73e763728a19434c30e7a55d6a3d59d79736ab40672cee4e9e919a7e",
    "6228ba768a43d598310ec1315dbbd8dd2fc18fc5ce53e5e5177ec3600f79b39e",
    "551afd660abf09e6a3607f26c7ae55ad763b543ef4d6340135c9209dc218caf3",
    "0e6c1c12bf8113856c66d0a2a9a1c9186a67a3fc112df74f8209741fe21cc0eb",
    "f5ca5af6b89162efb10a001ae1546b8d19bd172a3ef5c02005ea103827740d86",
    "7518b2932d768f7a6828170b5f10f17cc948210fd6e3e120a740d2e09545e632",
    "84aa620a45ee5d28f0330fa47eaa1a9f8d623a8c840d0c160cec5e85c62564db",
    "fafd2fe2b16207c1219d619a17384b79c0c4fde445abd721b2374e5b2cd8eb40",
    "42616ba954ed9773d078020860fb0f03e70cacdf6f1ec3eaae6dcf4ee495a78b",
    "e662a48d6a745a314f8430abbd33ffdeddf7944f710add7464f1cec3d9d88d25",
    "07ac672ad7cf64d8b84c4421d111c8a01bc85c5956128bad426b2178043edcc1",
    "c24f6afc2d5e909d985fab0df031590dc74f06e2e46b065dbba57df5d46e192e",
    "3c78d8ef26ac47940d1f9cb642ace5530c6fc074b72da52122c7f3ec3e5fd048",
    "c367dc3d908fdf7f4873dd7aa39247648b742a58261c5868b2b18c66d373c6d8",
    "db6fa19b6fdfc3c4e8a3cb7a3be5b4839b734b4fb33dcd59a465ca67bb321c14",
    "1398600811768f3bb331269d833b6e751e06a68690a45df1604beddd617076bf",
    "4be69c1a8d9dd71b0fd36464e3082b9bc1c000fbb31db96581c54c7a2c39b4e4",
    "a8292315acb8a1fbdbbf73849dd661bcb7cc9b2f101dfcc38578eb784d05a6ca",
    "ca941e7aa7986d99afc459aa4fa84087a08d891fccb9112a70971dae7c108c7f",
    "4444408d0224f1623a71767bbf55941e906eea9527ce6c8c8f08b94b011944e6",
    "a8cfaca0b22c21a1dfa2468219c854972eb8d47d551ec974f89d577eb6f0c6bf",
    "067407f083fda0618b22c78e783a0d61431464cd9d738c497e408c98e56b06a0",
    "4e2bbdbaebcca6059a1417a28b19f62c101e0b72df1e02fe0704cb13ce40e7a6",
    "c0f3d0234fe7f76420ec71ed134ca7fc529fa9aab3ae13159f6d1a0bdc782f2e",
    "d1d9f669a2686146e95b73ad8a482b3efd18b0d8f48804ebdf495505c84668a3",
    "2c0db67d6e89703f4068bd2726334768b8adb01f681f08caf6c06b8bcd950a06",
    "5059e19492598fe7820d0bb6f60f673aebf4dcda6db2bf8a34f793a8722bb17c",
    "692c282647b14dda8a8206f0c5534f34581ea6bb9f4fa21a17e53691baf747fa",
    "065deed461809fda9845bd51f0d702e77569561a73d201a2a154475afe034160",
    "603565bf06acbf98e116656a8ac0efab05db4b248fc18bf444abb7219e068c4c",
    "23d56d35ef05470828dfe30ee9d4361576785c8969833bdf88683207713514b1",
    "cda5bc3b193f96b7f804760e6c64c2f2e95d83148d15473f64168d42cdd8bb0f",
    "0371c06d3d8ba19a29917dc2723dbd07eaa919279aed03323ffc1fdabbccb655",
    "24ffc2be8d2edf6128721125d2b10735abf853e16595de72be8b4c3ccf0de543",
    "098965894df275e7437af37dee0c466441fad7f6466a6f496820ec4520aad914",
    "0b9d4b3c23871874ba962d0ddd681a8312ef39fd3ee6f1703697bf077af8fe32",
    "0c257223903b7ebf6c973fdc899da3440415a160b4fdf55f5839dc0880e46401",
    "0f611ad9db308cbe364d4baafd5ca232a39f0fa67fc43752490f05f37fcf3958",
    "10d98a67195d303b6cbdac9159713c2a5d240f89ceb4598e4e2e42162350a840",
    "117be694f6292604e9052e910171236464d81d2abc363c4ea7abc56682dd6339",
    "13293df8c60e11174cb5bb337040b2790555d155ca567c431fe3dcf385cb9690",
    "13816983f842e569a3c84af230762739b82340b820a5290ac765de4384c6e455",
    "14bba5913c437bef505fe62ab2a003f0fd3d0f95b59989e46acd5cbf28e5cc02",
    "20f5feb9f7816c07bdb00d191c6e1232f58d6b41da5e8f24aaef8fa38ae36646",
    "26d6c42532c44984536463d6deb39a1a316bd9ca90c24cfa5ebb03c1d6d40305",
    "29f9c8408b275ad5f35a08e35aaa093b46dde3227aa841a8edcdb6198b22f274",
    "2b9ee87514bfdf3d4d526c3b4c9a7b7f35256e5c399e0df9596fc97ba2355cea",
    "2fa4912bec945c32b965ffb38f627a2a4ed9b2792864bd590d935a92d872b155",
    "3205535bbc28279bfb62e9a06c29d6488cc2ebb4d68c229f14002cf4ec97cc72",
    "3243b3e62e1f74c6e62aeb2bbb3834a1ed436ae12bad33bf96ab4ad95b5d42e2",
    "330d67720a445cb74642718c40ab2b380b794250ecc9fd708a34666aefe2326d",
    "33d30267fabe4bb98485a2384609918427d4c42dc9e95ca51625a5936e9b0fe3",
    "34bc380118df2438a300f493c13d409d031d46e632585beef606c5bd2303ef03",
    "359e39e90fb5aea2a8b860648db2116712d6008307844abbbf8829149bf7b204",
    "4294f5f4cfeac65bf057b78a763cdb377b2bf3985a9a2f6bbdbf3e11c722168f",
    "45496c6f54fde13d26edeff1c0ab37fdc2c16ce6237ae7c7d5d5752eb6b02a1a",
    "45e96b4002ffcb92ebc88ea1b7185214a43cc2ab629537f60d767a546a473c6e",
    "47f5886cd40029a7572e134e9d71e64138a213f86cd54bd8f32d61e1f2659ce6",
    "49ae8ddff098204c732c66b1f82834d7af315c859850177cde2a557187e71fe4",
    "49f76b585df985e6f1d6ed144cc4ce7a7d6489250e2deb3eb98c1ef241f8ad27",
    "4cd391d3412b7e13c9cf4257773351595090020e85c6348b2d6050e9e2250d20",
    "506773d53882d7b02967a022042c44af9e8bd5ace89e7bf44dd1d94efe16777e",
    "53e868b162d6b5c8fc2e8d5488123cf99e9939f6e7c25bb2542774331f60a377",
    "566667cdf0bbbd6c27b70692f4d2e7c09526a239fcad6fc4d593ce17a603fbc3",
    "590e19e6d41e25ea079c128700f3b83c57c3a856f6abfaa68be5700924c0f13d",
    "625cb2c43b17d7faacfbcbac5565a3d4dcf951bc049704ccd2ef2c8e9cca3da3",
    "628b651d1fb7822b29f7f37c339f542b107d35d6314c6a10bcb105fcf7208f7d",
    "64085428913a769058c781bb75c1148ae850189a0f55e23aef8d4e88095e1323",
    "6682097a4591c31d6aa098c5a5c9275b8ef67181dbcb150b3de83e015c3892dc",
    "68f024840423976881ee1ef37a460f0a43911cfd7c20b319719e0ca9115cc096",
    "6e254a0f99adff963927a558e71a170bf554fd43c4e4af2d341651d55a9b4eed",
    "6f13c639a08e231c1d1af051e8443c4d079863aec038ce096d4a303e5f3d164a",
    "72a6bc93f3ba6d7a9839ea024751ea1f2b9c53eae7b15eeb188cf4fa7034489a",
    "735572a3976cc5b0040d775e9e14d94f7f80cc89ba9562d5378ffb440febe0ca",
    "74408f9fcd953a4524ca5b05e308a6f2af83b85e6e45fbd06b298ceaa54317d4",
    "7ab4c6e751c0fc4e4021ae61df959255a8f3ebf1330fabea6459c9359c8c9a8f",
    "7c967c5bce7a52186793be4ce511caf796c9b567ba3ca0b301810079cd2bf3ae",
    "805a18813dec55699c5b93a31847f60ceca98ed00373b8b4458fb0e4448cd905",
    "82cbdec2859ac98d8c6551b49926fab19e0aba8c0e5d02c90c97791268f84ee0",
    "845c2bfe6f2cfcf7ad89fff71fd5e07fca3e558db27452fa8a46795d5c16f5c0",
    "876b94ba056662164053e0c7b502f85d58a80b425e225af790e1a9dda0b57472",
    "87ed31ef7d707f792761ec7c51158753b3932eb4fdc2f70a08187522c3814b68",
    "894b8834a7f083657b63647722b67abca975e3bbafe3664fedf075b2b863ee58",
    "897dbf9e9ddef2fb9084bfc195738349cd027a92e0c05abd144dfc8cb9cafecb",
    "899a3fc5df4e6ca569ec5b2f66a48083371a731dfa294cc33d337be8eebdf8ce",
    "89a8d373a84b630caf8338e552935861e7cd20858f9afd22a77e0b8fbc81f243",
    "8ce184f4bd97f87b13360e798722f51763c226eeb04173f6ef2d3a1a0cfe9391",
    "8e5f3829ebe243a478c0eaa339ed542540ac93b1eaa45422827fde49a0499f09",
    "8f8c799fa3aa837827fd30aaa1f28a5da8734febf307dce455433e1df370735a",
    "9246b4040e2bb7d776d475fdb43309b500efa4be5292d6fbed186240aa46ef52",
    "941283a06752c0d0abd7490f5cd231440097368fb3d701b93450f2f387c96417",
    "970f4ebb93c760def430cd7e25d2cb77ca710d90890498d758f88cb87e00e033",
    "97856f8091c72e6549677a1375704daf022b52a7ef4444fec6e6cb42c35ea561",
    "9a86ce71552cf1180f7fdf0584a6253ff0dbeb456933ec68000affbe991c33e6",
    "9c6c30a01ff55a12677d3f4c2ab20ffddc060fb064cdbbd1e53e1ac2bc9eeac3",
    "9d4444d602628d7c727fecfd96dd5561e92f0fffc6e5acb55b970a975a8cd3cb",
    "9dd466606de7703ac1c5e18d2ee22768da50771941b75e515c71257944c0033d",
    "9ddf68bab8e92646d5dad3da6cefa01212ea2e7a41f0ab91e0cc91c0aceaf0e3",
    "a23df2e37de60d58e8a2fef1fcc5cf3865ec1123025383d74482d29530d31a90",
    "a2689d2c103a94414aa98eb9f6fa3929e8390dfdbb863c7a5760b20537f4b1f6",
    "a46d3ab9522812290c6c7c3b4fd55ad58dc6e18f8a6c96af58350d87ad99d0bc",
    "a61cdd0076135ed8b64c38ce133f2b167867be060987eb6d97c29b751df5e1aa",
    "a7178004bc93edc1dd8d9851f255977b1719632e915a2fabd69b1f44073c12cc",
    "a82a623e70a76bf178c7f472ffda73639e55e7e15d814f9911d8904f572870e8",
    "aa247a72bf15629335c000e4cc05a78e37cab32565db91cb7a1bbfd5b6059d03",
    "ada0e9d378b8d5f31fbf31362df166491f14e5cdc45e3449eebc4eaf27e86a5f",
    "adbc3f373c6aeccb29eaeb688cea192acba50e631d81762e8f6b1595e3e327c5",
    "b2188b33daf3c9b27ac022988ca2381252112166bcdac1fe000787477686ff94",
    "b4f6de1649b654136b50f61707d724cc328e1b81baaadfbe4d33b8cb4ff137d2",
    "b79836394aad42007dee922bd6380db46d9f786035f964704c75d5dc454dab25",
    "b803163f2bcc239960cc85e81b7c70c03e78114ed36be1af3ad97d8121c0c39f",
    "b9944aa8d991a65bf8aa467a8fe1ffb87130831efcb401ffecdfdb1d69ab7bce",
    "bbee39309bf70fe537088c9123374679fb173426e2cb825d6ddd6dca8a935576",
    "be5eef535d58ed87f2f2936dc9b2a3f335697cc1ffcb04c64ece2742518db842",
    "c010a483788c90fbc570464ada25797d5b5d04a709c0d8bb37a8a6053e2ce3b2",
    "c21ab22be472568eca6048313288d5af657e55af40c90bbb24e9324e23c9fde2",
    "c26c557215991e265d7d49fa36332e07d159401649177808e003b6bad4831a80",
    "c4263944a45a22819d7f83aa321cf35d3036286eeed2ca8c326ef3c43552a279",
    "c6549d4d4b145a1c5100a9744db6c7a0e0583a0190f31bd048d4aa934da34d4b",
    "c89e515ad7576e75cb2548fba5c374911288231ff3612017037c872d05eeb86a",
    "ce233029f71d36f0d8ac65cf5266f544c639fcd96b93c726dfa16fbd065d64e4",
    "ce5846bccb36b475f74e6283644fae9f7a238e9f335301fc60655b7d696a3439",
    "cff811e9d40978b3cfd3996c7286d21f5651193b55a83ec51b1e5b5e2c453f99",
    "d228bf794c742060cb0a588e3b78faac20e817857f85735765446167360cd9bb",
    "d40395b7a0730397ebf20d063bf5414b54a6184b042ec95f8c550973b3ecabb4",
    "d5dacd271f51d4799e8782aa571ec8fc55492fb95f4b165e1ba1e6e03db9a15d",
    "d71ea0b20bb3d9003ca674b68828463253999de44a05539b69d4b5a0a61fb882",
    "d8012c009df326591394d8f8074112efe812f459afc6dc62063dab6178edbb1b",
    "d84643f7aaae999ea256c4583420965fcd6667b2fd3cbddaba5df3e95f68f2b0",
    "d9ae87068c0bb6448ff6c274a833c757468ef20a28f38e35e2fd54e25275936e",
    "de8e7e4a356080d9020a4df13db02193519088a73974d49ee9038c9fec4bcf39",
    "e7c1f7f230e9c45be289a12ce56319371d590bd22176ddf08eb077d0e2d2f601",
    "ebec631ad12bb061005f742f02aa09b75f3eb8388d8654b13f196d814a1a4d41",
    "f1ffac5e57bfc9f0a1fc4282e18224b91324d06c86ba52f4ba4527a7e82a11df",
    "f2f031dba12c9c61ddde60a4eab76b7faa3a8c319136dc0e471a5cc4097d4db2",
    "fa000901ba30c9a57f6f1a2fd6cc924120a2b7fcfaf4efdb95d11816781d6949",
    "fd3dc263a53d8427bf7d0cad299eaa63c13d115f893f68cfea1b6690156f9c3d",
    "fd614dfb40c87e46944ce5dc5d2503489986ce2e634a6526025efd2585115b77",
    "015112e4aa83655e573ec00ad376d326cdcd57d64f922538c45856874f5c52a8",
    "0d7b4cfb44ab8e8bb9024416f69f124008329051b774c3a0cebd1aafc9750667",
    "15f8c291d79468e30ce5aa189a3ba294d3cb88f178ca722432f8e21df3e2b1bc",
    "1d5a9f7495fee6457176fee3970e6ba6fc73c38804e2179cf861997605189826",
    "2e0f6ee0dbd5de6c9600df0ba5deaca5092972359a6eaa22f74187223ea521c5",
    "2fd5dd696080bd9049d15f64f391f64ad4ed28968b1b8ace7530c6fe7e9a6609",
    "30cab683c13a0894d530816bb12a29d09f7489d64f6df39797e6dfce4e52c61a",
    "32605ed943b4213fde5f70ca52a4ad486a400f53c2fe5b25639561b532ab1691",
    "342d83fe998de47e40b51336b82e0241a300cebd7d207e97c0390258655abffb",
    "36de1a97497a7957dbdc7f05d62c98de5af1ecb9167527f570ecb5c0880fadf0",
    "43291b9987da54e5e3842dcff4e214b326b27b108527682b1a9e2398fd26f687",
    "4d03bd6a74191f48a8b9b2baf4491a450c7fcb698e54dbfa379b5faf4eca9da7",
    "50f09755e6b705ce333a7059a54137fc108b17da80bae96571400ffad76bf26f",
    "53ec09ea4a8e5a9f160e6fb8fa97cd80acf62f12fd2e7311d00afb3599809bea",
    "7eed694ea8ed9bd08f1420637ed7267f5549b0f6816fcd69c681b8dd9dd85e34",
    "87b86378f5bd903545b2d51097727244041f47fce799c3f83d29d91352e9992d",
    "8c4cdf50428f858cc70f9b46b3d13a45be543f2ce945ddbd809d246be27e5b7a",
    "a6c283603617488343dbeeecb1128247b9ad13a19d349162f36af36922ee90bc",
    "b06fd21734b17d3fa5596d2e9dfe79c4af0ad4a69c7f50c6d21a8c960b4c03f0",
    "c0e873b64370c56c707884f279d5e3e0ce7b51db0e180f07d7c56c71f1bf8701",
    "c35312589a1e17cfe1384612eef5f40717b7f6ec09b15d06afcffd4e8a4a02e3",
    "c5a3c764e5b4f667f9e34d5d86ea1dd49239ec9f19960c4020f65c20b6d712ad",
    "c885921bcfbd49211c0e2f20fbbe62e410049816c5defb875babb9022e441c76",
    "d5b7975e73e62750059eaa78f7c2bdce47508e07aec56c2b847c81611bf580c9",
    "d94f4c6d45f9f62e6387015a3cc3320003692215d6fdc2bfa6bfd9ffeef190a1",
    "ddd75063cca3365c0a1566ae28056e484ae6784bcc8aa3feb0f81334c596f68b",
})


def _stone_face(route, tile, file):
    """A changed exterior can keep its old mesh name. The survey still binds the changed file.
    变化后的室外地块可能保留旧网格名。测量凭据仍须绑定变化后的地形原件。
    """
    name = "m" + file[1:12]
    if tile == name:
        return True
    if (tile[:4] not in ("m60_", "m61_") or not tile.endswith("_10")
            or name != tile[:-2] + "00" or route["receipt"].get("variant") is not True):
        return False
    variants = [key for key in route["sources"] if key[:10] == tile[:10] and key[11:] == "0.json.gz"]
    return variants == [tile + ".json.gz"]


def _stone_survey(route, index, gap, survey):
    """Bind the measured action to both adjacent faces and the displayed crossing.
    按实测记录核对两端的地形面及交给玩家的衔接提示。
    """
    key = route["id"]
    stones = gap["stones"]
    tile = stones["map"]
    terrain = route["sources"][tile + ".json.gz"]
    left, right = route["parts"][index:index + 2]
    ends = [left["faces"][-1], right["faces"][0]]
    # Verify the two native meshes independently when a jump crosses a tile boundary.
    # 跨地块跳跃时，起跳和落地须分别绑定所在的原始地形文件。
    landing = survey.get("landingMap", tile)
    if "landingMap" in survey:
        if not isinstance(landing, str) or landing == tile or landing + ".json.gz" not in route["sources"]:
            raise ValueError(f"Invalid landing map: {key}")
        terrain = [terrain, route["sources"][landing + ".json.gz"]]
    offsets = survey["offsets"]
    a, b = gap["end"], gap["start"]
    legs = stones["legs"]
    cue, = [s for s in route["guide"]["steps"] if s[0] == index and s[-1] == "衔接"]
    # Some guides derive their wording from the gap. Seal that wording with its original measurements.
    # 部分提示由断口记录生成。提示原文和原始测量须一并核验。
    directions = gap.get("directions")
    if "directions" not in gap:
        directions = survey.get("instructions")
        if cue[4:6] != [gap["detail"], gap["cue"]]:
            raise ValueError(f"Changed landing instructions: {key}")
    elif "instructions" in survey:
        raise ValueError(f"Duplicate landing instructions: {key}")

    faces = [face + n for (_, face), n in zip(ends, offsets, strict=True)]
    # A two-stage descent can touch a prop without a mesh face. It never creates a new stop.
    # 连续落下时可能踩到没有导航面的场景物件。中途落脚点不单独接入路网。
    if "ledge" in survey:
        ledge = survey["ledge"]
        if (stones["kind"] != "drop" or len(legs) != 2 or any(leg["rise"] >= 0 for leg in legs)
                or ledge["point"] != legs[0]["point"]):
            raise ValueError(f"Invalid intermediate landing: {key}")
        faces.insert(1, ledge["face"])
    if (gap.get("requiresMount") or gap.get("mechanism") or gap.get("trigger")
            or (stones["kind"] not in {"leap", "jump", "drop", "threshold", "climb", "hop"}
                and not (stones["kind"] == "seam" and "returnSlope" in gap))
            or not stones["part"] or not re.fullmatch("[a-f0-9]{64}", stones["digest"])
            or not legs or a != stones["departure"] or b != legs[-1]["point"]
            or a != left["points"][-1] or b != right["points"][0]
            or directions != cue[3:7] or not cue[4] or not cue[5]
            or any(type(n) is not int or n < 0 for n in offsets)
            or not _stone_face(route, tile, ends[0][0])
            or not _stone_face(route, landing, ends[1][0])
            or faces != stones["faces"]):
        raise ValueError(f"Invalid stone landing: {key}")
    length = 0
    for leg in legs:
        p = leg["point"]
        rise = p[1] - a[1]
        run = dist(a[::2], p[::2])
        if (not -14 <= rise <= 1.2 or not 0 < run <= 6
                or abs(leg["rise"] - rise) > .011 or abs(leg["run"] - run) > .011
                or abs(leg["distance"] - dist(a, p)) > .011):
            raise ValueError(f"Invalid stone measurement: {key}")
        length += dist(a, p)
        a = p
    # Bind each approval to the archived checker, route instruction, terrain and original face numbers.
    # 每项许可都绑定原始校验器、动作提示、地形原件和两端面编号。
    witness = {"terrain": terrain, "ends": ends, "action": content_digest(gap), "survey": survey}
    if abs(length - stones["distance"]) > .011 or content_digest(witness) not in _STONE_SURVEYS:
        raise ValueError(f"Unreviewed stone crossing: {key}")
    return survey


# Each signature covers the shared approach through the first footfall after a jump.
# 每份签名都覆盖两条路线的共同路段，直到分岔前最后一次跨越的落脚点。
_PASSAGE_PREFIXES = frozenset({
    "e9b7a5729561eea9a00ee075a85eb3004078c2f19ee3be594092f4f698fa4cc5",
    "eff67ba81145b5fec931182ad179e2b7854242eba2e92270ad08c0f4ca4a9386",
    "01c2b4ee3d98cbb5187aaf6238b27b17c812cf7e26833bf7eec42aa9955913fc",
    "df5584ac2d344de24160160a8ce26979f9845e9dc6508ffe23fdb6a8709b0e1c",
    "25790e4787e8d25f3e6a258f8fb87441a1bfdb4aa81d69e65316a449b43085a6",
    "ab19346a13809132cef0386ddf1c82940a9c567419ac461406508dea4eba449e",
    "e5e9810a257c916d5a5cb62f74dcf72e97475a4557e184e6fdc29b7f6c980261",
    "2e63f74639abcdd8f91796e223aa62d3d90b70f7e20e68bc5a8dfb40ea11b6b4",
    "c3fd25731a89b2d91a570d0ded348feddb89a1d32b50d8ce576757d7e2c83855",
    "3d43df93f355fd3795348abb6c59404f6939eba87c044d53a90fa3f5962fafed",
    "ade08accff4410b5b0cf4c421406cbf20c839551e399191a63ac17636bdc503f",
    "7b9cd401fe175672d528a9ef24097ce36f0a6d7e4999c554d3471c0fb0c48a37",
    "804f8f5ff1e6588fca61bf934e54a6e75aa05e3fccb009f92e9f041c554f74ee",
    "c48dce1776e64d6e431a4307de5ec68b30c1ef94c9a9bec1f1c0901f7feb9c45",
})


def _passage_prefix(route, row, proof):
    key, parts, receipt = route["id"], route["parts"], route["receipt"]
    if (not proof["canDepart"] or not all(p["reverse"] for p in proof["parts"])
            or not any(not step["reverse"] for step in proof["links"])
            or any(receipt.get(name) for name in ("crossMap", "locks", "trigger", "walls", "portcullis"))
            or row["guide"] != route["guide"] or row["guide"]["length"] != walk_meters(parts)):
        raise ValueError(f"Invalid passage pickup: {key}")
    # Wording can differ between guides. Bind actual movement and both permitted directions.
    # 取物与赐福指引的措辞可能不同，核对时以动作数据和双向通行许可为准。
    actions = [{k: v for k, v in gap.items() if k not in ("detail", "directions", "cue", "forwardOnly")}
               for gap in receipt["gaps"]]
    last, floor = parts[-1], proof["parts"][-1]
    stamp = content_digest([row["passagePrefix"], route["origin"], parts[:-1], actions, proof["links"],
                            last["faces"][0], last["points"][0], floor["floor"], floor["anchors"][0]])
    if stamp not in _PASSAGE_PREFIXES:
        raise ValueError(f"Changed pickup junction: {key}")
    return proof


# Only Belurat's first intact staircase can trigger this fall (41000500 in region 41002500).
# 这次坍塌只会在贝瑞特监牢第一处完整的楼梯上触发，事件 41000500 对应区域 41002500。
_FIRST_STAIR = "e85baed1c5caf1ef7fbb55e1cde65646e7d75c9b0187848d5318f029c9a2ae99"


def belurat_stair(route):
    gaps = route.get("receipt", {}).get("gaps", ())
    return (len(gaps) == 1 and route.get("origin") == "grace_shadow_realm_belurat_gaol"
            and route["receipt"].get("map") == route["receipt"].get("endMap") == "m41_00_00_00"
            and content_digest(gaps[0]) == _FIRST_STAIR)


# These records include intermediate steps on solid ground as well as jumps.
# 现场记录包含地面步行和跳跃。按整条路线核验每一脚，不能把连续坡道当作一次跳跃。
def _scene_walk(route, proof):
    key = route["id"]
    if route["guide"]["relief"] != walk_relief(route["parts"], proof["links"]):
        raise ValueError(f"Unverified scene walk: {key}")
    # Bind every step to the full route and its original direction in the reviewed roster.
    # 每个落脚点都要和复核清单中的完整路线及原始方向相符。
    seal = content_digest([route, proof])
    result = []
    for i, (gap, link) in enumerate(zip(route["receipt"]["gaps"], proof["links"], strict=True)):
        a, b = route["parts"][i:i + 2]
        cue, = [s for s in route["guide"]["steps"] if s[0] == i and s[-1] == "衔接"]
        stones = gap["stones"]
        start, end = a["points"][-1], b["points"][0]
        if (gap["reason"] != "stone_steps" or link["kind"] != "stone_steps"
                or link["reverse"] or not link["forward"] or gap.get("requiresMount")
                or gap.get("mechanism")
                or ((stones.get("trigger") or stones.get("event")) and not belurat_stair(route))
                or start != stones["departure"] or end != stones["legs"][-1]["point"]
                or cue[4] != gap["detail"] or cue[3:7] != gap.get("directions", cue[3:7])):
            raise ValueError(f"Invalid scene action: {key}")
        stands = content_digest([a["faces"][-1], b["faces"][0], start, end, cue])
        result.append({"kind": "stone_steps", "reverse": False, "action": content_digest(gap),
                       "sceneWalk": content_digest([seal, stands])})
    return result


def _ground_events(route, proof, surveyed=()):
    """Validate each action against the original directed connection.
    每个动作均与原有连接凭据逐项核对方向。
    """
    key = route["id"]
    receipt = route["receipt"]
    gaps = receipt["gaps"]
    if (not gaps or not proof["canDepart"] or not all(p["reverse"] for p in proof["parts"])
            or any(receipt.get(k) for k in ("crossMap", "approachOnly", "locks", "walls", "portcullis"))
            or len(gaps) != len(proof["links"]) or not any(
                g["reason"] in ("native_transfer", "stone_steps", "map_edge") for g in gaps)):
        raise ValueError(f"Unsupported ground route: {key}")
    if any("sceneWalk" in entry for entry in surveyed):
        return _scene_walk(route, proof)
    if (surveyed and len(gaps) == 1 and gaps[0]["reason"] == "native_transfer"
            and not proof["links"][0]["reverse"]):
        return _surveyed_drop(route, proof["links"][0], surveyed)
    if len(surveyed) == 2 and [gap["reason"] for gap in gaps] == ["map_edge", "native_transfer"]:
        return _seam_and_step(route, proof, surveyed)
    if any(g["reason"] == "map_edge" for g in gaps):
        return _outbound_seam(route, proof)
    if any(link["kind"] == "native_transfer" and not link["reverse"] for link in proof["links"]):
        _mixed_transfers(route, proof["links"])
    events = []
    for i, (gap, link) in enumerate(zip(gaps, proof["links"], strict=True)):
        a, b, kind = gap["end"], gap["start"], gap["reason"]
        event = {"kind": kind, "reverse": link["reverse"], "action": content_digest(gap)}
        if link["kind"] != kind or not link["forward"] or gap.get("frameOffset"):
            raise ValueError(f"Unresolved ground action: {key}")
        if gap.get("surfaceCheck") and not (
                gap["surfaceCheck"] is True and kind == "native_transfer" and link["reverse"]
                and len(surveyed) == len(gaps) and "faceBase" in surveyed[i] and "faces" in surveyed[i]):
            raise ValueError(f"Unresolved ground action: {key}")
        if kind == "native_transfer" and link["reverse"]:
            # Short two-way transfers require two enabled mesh edges and close landings.
            # 双向短跨步的两条原生边必须都能通行，两侧站位须靠近对应边。
            t = gap["transition"]
            if (t["flags"] != [20, 20] or t["edge"] == t["opposite"]
                    or abs(b[1] - a[1]) > 1 or abs(t["depart"][1] - t["arrival"][1]) > 1):
                raise ValueError(f"Unverified two-way step: {key}")
            if gap.get("surfaceCheck"):
                event.update(_surveyed_stances(route, i, gap, surveyed[i]))
            if len(gaps) == len(surveyed) == 1 and "approachSurvey" in surveyed[i]:
                event["approachSurvey"] = _supported_step(route, gap, surveyed[i]["approachSurvey"])
            elif dist(a, b) > 2.5 or dist(a, t["depart"]) > 0.65 or dist(b, t["arrival"]) > 0.65:
                if gap.get("surfaceCheck"):
                    raise ValueError(f"Unverified projected approach: {key}")
                if len(gaps) != 1 or len(surveyed) != 1 or not surveyed[0].get("faces"):
                    raise ValueError(f"Unverified two-way step: {key}")
                _approach(route, gap, surveyed[0]["faces"])
                event["faces"] = surveyed[0]["faces"]
        elif kind == "ladder" and not link["reverse"]:
            _ladder_event(gap, key)
        elif kind == "stone_steps" and not link["reverse"]:
            if len(surveyed) == len(gaps) and "survey" in surveyed[i]:
                event["survey"] = _stone_survey(route, i, gap, surveyed[i]["survey"])
                events.append(event)
                continue
            # A documented jump never grants a return path.
            # 逐段核对石阶的起跳与落脚位置，跳跃凭据只授权去程。
            stones = gap["stones"]
            legs = stones["legs"]
            if (stones.get("kind") not in ("climb", "leap") or not stones.get("part")
                    or not re.fullmatch("[a-f0-9]{64}", stones.get("digest", ""))
                    or stones.get("departure") != a or not legs or legs[-1]["point"] != b
                    or not gap.get("directions")):
                raise ValueError(f"Incomplete stone evidence: {key}")
            prev = a
            for leg in legs:
                end = leg["point"]
                rise = end[1] - prev[1]
                if (not -2 <= rise <= 1.2 or not 0 < dist(prev, end) <= 2.5
                        or abs(leg["rise"] - rise) > 0.011 or abs(leg["distance"] - dist(prev, end)) > 0.011):
                    raise ValueError(f"Unsupported stone step: {key}")
                prev = end
        elif kind != "native_transfer":
            raise ValueError(f"Unsupported transfer: {key}")
        events.append(event)
    return events


def _lift_seam(route, index, gap):
    """Follow an existing two-way seam without granting a reverse lift ride.
    续走已核准的双向共边，乘梯方向仍按原凭据单独核验。
    """
    key = route["id"]
    tile = route["receipt"]["map"]
    left, right = route["parts"][index:index+2]
    boundary = gap["boundary"]
    a, b = boundary["left"], boundary["right"]
    if (not boundary["record"].get("forward") or not boundary["record"].get("reverse")
            or a["file"] == b["file"] or gap.get("frameOffset") or gap.get("surfaceCheck")
            or gap["end"] != left["points"][-1] or gap["start"] != right["points"][0]
            or dist(gap["end"], gap["start"]) >= .10
            or any(dist(u, v) > .0001 for u, v in zip(a["interval"], b["interval"], strict=True))):
        raise ValueError(f"Changed lift seam: {key}")
    for side, face, point in ((a, left["faces"][-1], gap["end"]), (b, right["faces"][0], gap["start"])):
        u, v = side["interval"]
        if (side["map"] != tile or side["digest"] != route["sources"][tile + ".json.gz"]
                or [side["file"], side["face"]] != face or dist(u, v) <= 0):
            raise ValueError(f"Changed lift seam floor: {key}")
        line = list(zip(u, v, point, strict=True))
        t = sum((p-x)*(y-x) for x, y, p in line) / dist(u, v)**2
        if not 0 < t < 1 or dist(point, [x + t*(y-x) for x, y, _ in line]) >= .05:
            raise ValueError(f"Changed lift seam station: {key}")
    return {"seam": content_digest(gap)}


# Each signature includes the original classroom walk, its item sources and its boarding record.
# 每个签名都包含校舍原路线、取物来源和登车记录。
_WHEEL_PICKUPS = frozenset({
    "816eca1c78c97890b18973931783dba498e7cdb551ac1bd4ed0159fdda9147b4",
    "722074f5930a2c238bcd29f804fcd59272d8b658f028e08083a171549735cded",
    "67b78be17f6ef077331c1a45f781f1b8fb6029651496f6f1a9ae6adf1acd9da2",
    "0a2c51dfb2bb98f248917c3ee9417ccfbd5df31188ef5780f8614602b9e4cb6a",
    "094c9389861a665a767823b8dc7a3caf113757909d1fd0127ed10d71a15ce07e",
    "05a171309f25064ad08412f3ddfa0cc8a908744cfc169440d598fd6cacac3539",
    "97208a81e13c69d955a10d05747a66b096f946458a61338572bd6bf22711d52c",
    "3e6fd790a6a25789e231366a78ed84649e6c8d6e5d56595b5660c333ef91a954",
    "2889b6c16bb343a8d5b68b06ebfcc88bae46751660efa389fe4f90d6b85dc610",
    "9eee03206bd6900b7fc39832c3488ce50937719386d27c5c0e1f1a548ed65ea7",
    "36d720c3d2607474ef53c12e9eba2880ea07bed2ef985a4a3f3a7dadeaf2c18d",
    "23a0b747131176b59486739edbb000ee58da45a125f1452217861796aa71ffdd",
    "62cf18c81e038ecc86bb9016e77ec30804f887040f776d72a09b3a3b7878735e",
    "5671a83a97bd6bf7e7071f7f73502ba96113489cded8195c9ff3fbdb65710752",
    "bd01bc9f5da76ed1efb42d11a30a8775980e9a14c2f26ea436021bf6c4a49e6c",
    "b4a563694424d315afcb590c270c068df82f509f0fef880869d799504fdd6b9f",
    "a4a77cd7ecb87609d5ac17f7565a3f6851b8606a0e718365d5c9f62f63e2f478",
    "5866f91773391f6a0db82fcb7214115838c08de9adba363581ed921a28966e8d",
    "b19a50904e802be0d63a85930e8215563e9efba7c15c92426e08de78f54ece5b",
    "3140c129758b733b160af664964dcbe2af00201ed1efab3e577bcd65e07c5f63",
    "b1910c450f7fd0f528711c6e58f8a3d7855315f592f82d4089b995ce5deef1a6",
    "51e310424a70fc0b2d8f025bedb7d0918013bdba06c396320f275c44c923db38",
    "f635d02d9e6175c1939183f2f08504bfbbc643bf0a7bfff1702fbc8320e6d441",
})


# The same platform can serve multiple heights. Bind the precise exit, including the jump.
# 同一平台可以通往不同高度，须把离开平台的跳跃和落脚处一起核对。
_MOVING_EXITS = {
    "04aad937526fc2a4722835f763181beb3c6a1c64d58982422c914fbf466b6058":
        ("m30_05_00_00", "cryptRide", "c003e228a4382a7f9b6964e6"),
    "71e8f7f03822c9bfe5efa7b501ac2ad65bb4134f679ca14213d1a58c75de50af":
        ("m32_01_00_00", "limgraveLift", "7a443219b340f85bbc582b5b"),
    "c7b5591f4f97299fbdfbaceb4fd42497312bc9bfde0e79ba5434025a8df56f18":
        ("m32_01_00_00", "limgraveLift", "b9e34c9319a205d4015de28f"),
    "063a401f0708871264cd85a21514add3bee383152ec26494a5afc74b8da26b62":
        ("m40_01_00_00", "spikeCeiling", "18281f79f7c165b7b53b02e2"),
    "a57a4af0a857e154f1fb2ca5294257a50402ca6aba1b26e879946a31413343bc":
        ("m40_01_00_00", "spikeCeiling", "33d417f50e479033d66a16ed"),
    "34e3b73a98366d85fdcc2b5c2cda3e60a4eb5b89e93b507e63f14c7c71d80315":
        ("m40_01_00_00", "spikeCeiling", "4af25b2cb223bc1ac73426e8"),
    "f07fd22dd9ab05adb27423492ba4eab5076ce536170263a9a4dd9ead076c8b07":
        ("m30_06_00_00", "crystalLift", "9d7f1e7752045c4f5a10d88d"),
    "ee928ce0082b7f455375f8655a8756855674465037270de8a83ebbee288f8f56":
        ("m30_01_00_00", "impalerFloor", "d1228c55711ff616cc3c5a84"),
    "d490f47663f66f72b45e69d48d9b3e2496c7d1a6ea66b46efea595502ed99487":
        ("m30_07_00_00", "crystalLift", "e7e98d8f7017c4bfad6ea05e"),
}


def _moving_exit(route, proof, row, gap, cue, record):
    receipt, key = route["receipt"], route["id"]
    mechanism = gap["mechanism"]["kind"]
    sequence = ["ladder", "event_lift"] if mechanism == "spikeCeiling" else ["event_lift"]
    exit_id = content_digest(gap)
    landing = proof["parts"][-1]["anchors"][0]
    if (_MOVING_EXITS.get(exit_id) != (receipt["map"], mechanism, landing)
            or record != {"movingExit": exit_id} or any(link["reverse"] for link in proof["links"])
            or [step["reason"] for step in receipt["gaps"]] != sequence
            or row.keys() != {"original", "origin", "sites", "guide", "liftEvents"}
            or cue[3:7] != gap["directions"] or cue[4:6] != [gap["detail"], gap["cue"]]):
        raise ValueError(f"Changed moving platform exit: {key}")


def _check_wheel(route, proof, row, gap, cue):
    """The paddle only descends. The cemetery exit uses a separate grace walk.
    这块踏板只供下行。墓地出口借用通往杜鹃教堂的另一段步道。
    """
    key = route["id"]
    if (content_digest([key, row]) not in _WHEEL_PICKUPS
            or row["liftEvents"] != [{"wheel": content_digest(gap)}]
            or gap["reason"] != "event_lift" or gap["mechanism"]["frames"] != [170, 836]
            or proof["parts"][1]["anchors"][0] != "d74fb9b6afa06ee2ccb97af6"
            or cue[3:6] != ["乘大水车到北侧墓地", gap["detail"], gap["cue"]]):
        raise ValueError(f"Unverified cemetery paddle: {key}")


# Each stop is an existing edge on the original floor. The rider never crosses the shaft on foot.
# 停靠点取自原有地面的边界，升降井内的位移不计入步行。
_LIFT_STOPS = {
    13002512: (1, 2, [-170.1795, -44.023, 203.5445]),
    13002517: (1, 8, [-69.096, -50.0, 507.6379]),
    11002526: (0, 2, [-199.7362, 20.55, -362.6774]),
    11052526: (1, 2, [-199.9087, 20.55, -362.7357]),
}


def _lift_stop(route, row, proof):
    """Trim the shaft end of one trace and keep every intervening floor and seam.
    只从井口一端截短原始轨迹，沿途地面和接缝都必须保留。
    """
    key, receipt = route["id"], route["receipt"]
    gaps, plan = receipt["gaps"], row["liftLanding"]
    side, cut, display = plan["side"], plan["trim"], plan["display"]
    if ([g["reason"] for g in gaps] not in (["paired_lift"], ["paired_lift", "ladder"])
            or row["priorMeters"] != route["guide"]["length"] or side not in (0, 1)
            or set(plan) != {"side", "trim", "display", "anchors"} or not proof["canDepart"]
            or any(receipt.get(k) for k in ("variant", "crossMap", "trigger", "walls", "locks", "portcullis"))):
        raise ValueError(f"Unexpected lift approach: {key}")
    ride = gaps[0]
    mark = ride["landmarks"][side]
    part = route["parts"][side]
    path, trace, joins = part["faces"], part["trace"], part["joins"]
    keep = slice(cut, None) if side else slice(None, -cut)
    anchor = trace[keep][0 if side else -1]
    if (_LIFT_STOPS.get(mark["entity"]) != (side, cut, anchor)
            or anchor[1] != ride["start" if side else "end"][1] or len(path) <= cut
            or len(path) + 1 != len(trace) or not display or display[0] != 0
            or display[-1] != len(path) - cut or display != sorted(set(display))
            or any(j <= cut if side else j >= len(path) - cut for j in joins)):
        raise ValueError(f"Unreviewed lift stop: {key}")
    retained = trace[keep]
    part.update(faces=path[keep], trace=retained, points=[retained[n] for n in display],
                joins=[j - cut if side else j for j in joins])
    receipt["count"] -= cut
    ride["start" if side else "end"] = anchor
    a, b = ride["start"], ride["end"]
    ride.update(distance=round(dist(a, b), 2), horizontal=round(dist(a[::2], b[::2]), 2))
    route["guide"] = row["guide"]
    parts = proof["parts"].copy()
    parts[side] = dict(parts[side], anchors=plan["anchors"])
    if (receipt["count"] != sum(len(p["faces"]) for p in route["parts"])
            or route["guide"]["relief"] != walk_relief(route["parts"], proof["links"])):
        raise ValueError(f"Inconsistent landing trace: {key}")
    return dict(proof, parts=parts)


# Each approved sequence binds all landings and directions, including the intervening walks.
# 每份实测记录要同时核对各段步行两端的落脚点及经过机关的方向。
_TIMED_DROPS = {
    "m30_07_00_00": (2, -10.111, "520d700712c6d7d7ad007f00f3077b48570f7cdba6d090ab912b3240aa2f6e36"),
}


_HERO_RIDE = "ef64fed6fde0c2bcd10691595c6c7d15e56b07c54399360bc3b35fc67fd99a98"

_PLATFORM_SEQUENCES = frozenset({
    _HERO_RIDE,
    "20cbb5b57bc9b481183b2671f69bb2c79eef18f2048fc4347365164c6d58ffb3",
    "5c434af1b45dd203ee0cb323869937c742f1439cd5f07a42fa1b65afa3856312",
    "88afec1097cda970d14d814822c5c32de5b5b352584567957d58a5264c447410",
    "9bb06a17a2729d3b01b95ef1ee9770ae8d1cd41fbe6ff5501d77292dadff1714",
    "a8871ff24f206c4ab5436e9fe8d0567740fb9da60d030a719ff96ce44fd5b778",
    "3a03975d3f0d965e3a7259cce9af4d3037fdbadd836fa0f27848e1b7a282fbf0",
    "37a1a6c7c73e1ae38ef956aa0d96fe8bfaabb20cdf8d7a8f398af5b3a0923519",
    "990b18d7b0e556de68d3dd14502e1254ecc1a7feb0215fcf6e2999397da19c72",
    "102e8a2fa5d4d391f0a6f426ab65b44abe28dc9b4a7cd1a8ad817bc55fca0df5",
    "11cc387b7648aca24c16db8f6fc53c0e80e01708358efd48049d052f714dc481",
    "36222f1e5da8b33f19cbf3fbcb9ac13dd9093c35cd018f559f5f10af2fbe3c84",
    "40adc237e81391888cfc587b2e8977985d29c88ef24dac93627608b84943ca5d",
    "58dfd53c86ad9537fd590d2b1e80d37f4da8a132269a246d37acc0208360a9c2",
    "68ebdcd562c2feb272933fc6dc95550d16e6a8c43ffffb9133c633239c645993",
    "6d275c91ae7928370372ce7a725c7b6bb5282621bfa957b0f90c4ceb4ce3f495",
    "722e51ec662e156249cf43f302f893a52682b5bb72f777c0a0e293d0942d8d56",
    "8c0712ae8791f4c44cbad2ef9ebac38b390eef032efbb7038747887f7d7cccf0",
    "8f3f05687836f7fee187c606670eb969fe8e0a88204175e855f15702351757db",
    "a0f8c3abdc0d74bddba54bec82ae6e388d96216818adb550b9638a536266c704",
    "b23b0bdb4a70fada06dddc131507b59fda9ca207f3b32b07fce56fc3cc84a62a",
    "b5d14c85c8ca5ed304ec6a14374cdb5d7c60231659b91b1981d8166ce0cd28a1",
    "bc0a5b6933c723b6b91b670e6208302740f52942f993394a93160e12344a82d1",
    "bdf2e4ab146e495a8090b5ac824ee091f9084318e1c519429d7b95551d2b51cf",
    "c192ecd5069c8b308bcdae6b33bdc8c54cf0d224364ee9a6cd0b1d6a1fe666f5",
    "ccf7e7f6df280ceda7171583124322de46f1054f25943f7209b65d28bf3d25ec",
    "d565e5bddd3046ca9688f97314aa1f41b3384b08e1e8f59e294e4a41a5ad1a5c",
    "ec58f488cbd46e5420835a7ba8ef14120b09ec688365a330db2d3333f89a09aa",
    "ff684e1219c65d0a77084297c4a492a05a3a2ed6f7a9439a0befef160d7c6552",
})


def _cabin_departure(row):
    """Keep the outward sequence intact when adding separately verified upward rides.
    返程凭据单独核对，原有去程的每一步都须保留。
    """
    if "returnRides" not in row:
        return row
    if row.get("platformSequence") not in {
        "8c0712ae8791f4c44cbad2ef9ebac38b390eef032efbb7038747887f7d7cccf0",
        "37a1a6c7c73e1ae38ef956aa0d96fe8bfaabb20cdf8d7a8f398af5b3a0923519",
        "990b18d7b0e556de68d3dd14502e1254ecc1a7feb0215fcf6e2999397da19c72",
    }:
        raise ValueError("Unverified cabin sequence")
    return {k: v for k, v in row.items() if k != "returnRides"}


def _platform_sequence(route, proof, row):
    key, receipt, parts = route["id"], route["receipt"], proof["parts"]
    anchors = [[a["anchors"][-1], b["anchors"][0]] for a, b in zip(parts, parts[1:])]
    signature = content_digest([receipt["map"], route["origin"], receipt["gaps"], proof["links"], anchors])
    if (signature not in _PLATFORM_SEQUENCES or signature != row.get("platformSequence")
            or row.keys() != {"original", "origin", "sites", "guide", "liftEvents", "platformSequence"}
            or len(parts) != len(receipt["gaps"]) + 1 or any(p["floor"] != receipt["map"] for p in parts)
            or any(link["reverse"] for link in proof["links"])):
        raise ValueError(f"Changed platform sequence: {key}")


_FOG_STAIRS = (
    "313a8c391b0ab14e14546ee46059a0ff9598bebe87066c7f64ab0f457995b020",
    "01b6cfe57268c714ad151c6cdc02c717dc8d9606b0d444a2783c4e000dbf772a",
)


def _stair_descent(route, proof, row):
    """Extend the Fog Rift stairs by one face and move the landing along the same hall.
    雾谷的楼梯路线延长一个地形面，落脚点沿原来的大厅地面前移。
    """
    key, receipt, parts = route["id"], route["receipt"], route["parts"]
    plan, gaps = row["stairDescent"], receipt["gaps"]
    previous = [parts[1:3], proof["parts"][1:3], gaps[1], proof["links"][1]] if len(gaps) >= 3 else []
    if (route["origin"] != "grace_shadow_realm_fog_rift_catacombs" or receipt["map"] != "m40_00_00_00"
            or receipt["endMap"] != receipt["map"] or len(gaps) < 3
            or row["priorMeters"] != route["guide"]["length"] or row["guide"]["length"] != row["priorMeters"] + 1
            or (content_digest(plan), content_digest(previous)) != _FOG_STAIRS):
        raise ValueError(f"Changed staircase survey: {key}")

    gap, upper = plan["gap"], plan["walk"]
    lower = dict(parts[2], points=plan["display"], trace=[gap["start"], *parts[2]["trace"][1:]])
    if (_check_stance(parts[1], upper, len(parts[1]["faces"]), key, landing=False) != 1
            or _check_stance(parts[2], lower, len(parts[2]["faces"]), key, landing=True)):
        raise ValueError(f"Changed staircase approach: {key}")
    link = transfer(gap, upper["points"][-1], lower["points"][0])
    parts[1:3], gaps[1], route["guide"] = [upper, lower], gap, row["guide"]
    receipt["count"] += 1
    return dict(proof, parts=[proof["parts"][0], *plan["proof"], *proof["parts"][3:]],
                links=[proof["links"][0], link, *proof["links"][2:]])


def _lever_action(route, proof, *, gate_record=None):
    """Keep the pull even when the player stands still on both sides of it.
    玩家拉动开关时站位不变，因此接续时须保留拉杆操作。
    """
    key = route["id"]
    receipt, parts = route["receipt"], proof["parts"]
    if gate_record is None:
        _, lever, gate, ride, _ = receipt["gaps"]
        if ride["mechanism"]["entity"] != 30081500:
            raise ValueError(f"Changed blade platform controls: {key}")
    else:
        # The side paths leave the platform approach at the far side of the gate.
        # 通往取物点的岔路从铁门内侧分出，沿途与升降台的走法共用同一处拉杆。
        _, lever, gate = receipt["gaps"]
        guide, spans, links = route["guide"], route["parts"], proof["links"]
        if (set(gate_record) != {"original", "origin", "sites", "guide", "heroGate"}
                or len(parts) != 4 or len(links) != 3 or not proof["canDepart"]
                or not all(p["reverse"] and p["floor"] == receipt["map"] for p in parts)
                or receipt["endMap"] != receipt["map"]
                or any(receipt.get(k) for k in ("variant", "walls", "locks", "trigger", "portcullis", "crossMap"))
                or guide != gate_record["guide"] or guide["length"] != walk_meters(spans)
                or guide["relief"] != walk_relief(spans, links)
                or [s[3:7] for s in guide["steps"] if s[-1] == "衔接"] != [g["directions"] for g in receipt["gaps"]]):
            raise ValueError(f"Changed gate approach: {key}")
        approach = content_digest([route["origin"], spans[:3], receipt["gaps"], parts[:3], links,
                                   parts[3]["anchors"][0], spans[3]["points"][0]])
        if (approach != gate_record["heroGate"]
                or approach != "6d7be4e5ab66f760ef4929fc076e9869c588cca7e810c2e8b1b922e42a76ce79"):
            raise ValueError(f"Unverified gate approach: {key}")
    before, after = parts[1]["anchors"][-1], parts[2]["anchors"][0]
    if (route["receipt"]["map"] != "m30_08_00_00" or lever["start"] != lever["end"]
            or before != "3d6edd717806a674d731d081" or after != before
            or lever["mechanism"]["entity"] != 30081543 or gate["mechanism"]["entity"] != 30081542
            or any(gap["mechanism"]["flag"] != 30080542 for gap in (lever, gate))):
        raise ValueError(f"Changed blade platform controls: {key}")
    # Only the approach can be a junction. The second visit follows the lever action.
    # 只在拉杆前允许换路。拉杆后的同一站位属于开门动作。
    departure = dict(parts[2], anchors=[None, *parts[2]["anchors"][1:]])
    return dict(proof, parts=[*parts[:2], departure, *parts[3:]])


def _check_lifts(route, proof, row):
    """Check the outbound proof before considering a separately surveyed return.
    先核实原始去程凭据，再单独检查返程登记。
    """
    key = route["id"]
    receipt = route["receipt"]
    steps = [s for s in route["guide"]["steps"] if s[-1] == "衔接"]
    if (row["guide"] != route["guide"] or row["guide"]["length"] != walk_meters(route["parts"])
            or not proof["canDepart"] or not all(p["reverse"] for p in proof["parts"])
            or any(receipt.get(k) for k in ("crossMap", "locks", "walls", "portcullis"))):
        raise ValueError(f"Unverified lift walk: {key}")
    if "platformSequence" in row or any("platformStep" in e or "compositeStop" in e or "timedDrop" in e for e in row["liftEvents"]):
        _platform_sequence(route, proof, _cabin_departure(platform_approach(route["id"], row)))
    rides = 0
    for i, (gap, link, cue, record) in enumerate(zip(
            receipt["gaps"], proof["links"], steps, row["liftEvents"], strict=True)):
        if (link["kind"] != gap["reason"] or not link["forward"] or link["reverse"] != (gap["reason"] == "map_edge")
                or cue[:2] != [i, len(route["parts"][i]["points"]) - 1]):
            raise ValueError(f"Invalid lift direction: {key}")
        if gap["reason"] == "ladder":
            event = _ladder_event(gap, key)
            if ("梯" not in cue[3] or "攀爬" not in cue[4] or record != {"ladder": event}
                    or gap.get("frameOffset") or ("上" if event["up"] else "下") not in cue[3]):
                raise ValueError(f"Changed ladder before or after lift: {key}")
        elif gap["reason"] == "map_edge":
            if record != _lift_seam(route, i, gap) or cue[4] != gap["detail"]:
                raise ValueError(f"Changed seam before or after lift: {key}")
        elif "timedDrop" in record:
            # Only the surveyed descent is valid once the moving surface clears the landing.
            # 待活动平台离开落点上方后，玩家只能沿实测方向下落。
            stamp = content_digest(gap)
            if (_TIMED_DROPS.get(receipt["map"]) != (i, link["rise"], stamp)
                    or record != {"timedDrop": stamp} or gap["reason"] != "native_transfer"
                    or gap["transition"]["flags"] != [20, 52] or not gap["surfaceCheck"]
                    or gap["end"] != route["parts"][i]["points"][-1] or gap["start"] != route["parts"][i + 1]["points"][0]
                    or cue[3:7] != gap["directions"]):
                raise ValueError(f"Changed timed descent: {key}")
        elif "compositeStop" in record:
            # Only the top and middle boxes of this specific shared shaft match this controller.
            # 此处只登记共用竖井的上站和中站，底层轿厢使用另一组触发区。
            if (i != 0 or receipt["map"] != "m30_18_00_00" or cue[3] != "乘升降机下行"
                    or gap["reason"] != "paired_lift" or gap["height"] != -79.98
                    or content_digest(gap) != "6471bd4a4720d0786bc4bab3951a5f9bb9f7fc94e210928ecf3f715393e9f800"
                    or record != {"compositeStop": "d6f33911174586e552752a05d60f5423d42fa20a5d90644c1e7fd61ebc532f33"}):
                raise ValueError(f"Changed shared lift station: {key}")
            rides += 1
        elif "platformStep" in record:
            lever = row.get("platformSequence") == _HERO_RIDE and i in (1, 2) and gap["reason"] == "switch_door"
            if ((not lever and gap["reason"] not in {"event_lift", "stone_steps"}) or record != {"platformStep": content_digest(gap)}
                    or gap["end"] != route["parts"][i]["points"][-1] or gap["start"] != route["parts"][i + 1]["points"][0]
                    or cue[4] != gap["detail"] or ("directions" in gap and cue[3:7] != gap["directions"])):
                raise ValueError(f"Changed platform step: {key}")
            rides += int(gap["reason"] == "event_lift")
        elif "movingExit" in record:
            _moving_exit(route, proof, row, gap, cue, record)
            rides += 1
        elif gap.get("mechanism", {}).get("kind") == "wheel":
            _check_wheel(route, proof, row, gap, cue)
            rides += 1
        else:
            if "升降机" not in cue[3]:
                raise ValueError(f"Invalid lift cue: {key}")
            validate_ride(receipt["map"], gap, record)
            rides += 1
    if not rides:
        raise ValueError(f"Missing lift ride: {key}")


def _surveyed_leap(route, row, original):
    """Check each ascent before admitting its separately measured return.
    逐段核验上跳动作，再按各自的返程复测记录核对向下跳跃。
    """
    key = route["id"]
    survey = row["surveyedLeap"]
    gaps = route["receipt"]["gaps"]
    links = original["links"]
    count = 2 if "stoneSurvey" in survey else 1
    if len(gaps) != count or len(links) != count or len(route["parts"]) != count + 1:
        raise ValueError(f"Unexpected leap count: {key}")
    if count == 2:
        # Recheck the second jump independently, without extending the first jump's permission.
        # 单独核验第二次跳跃，不能沿用第一次跳跃的许可。
        if (gaps[1]["reason"] != "stone_steps" or links[1]["kind"] != "stone_steps"
                or not links[1]["forward"] or links[1]["reverse"] or gaps[1].get("frameOffset")
                or gaps[1].get("surfaceCheck")):
            raise ValueError(f"Unverified second jump: {key}")
        _stone_survey(route, 1, gaps[1], survey["stoneSurvey"])
    gap = gaps[0]
    upper, lower = route["parts"][:2]
    link = links[0]
    t = gap["transition"]
    a, b = gap["end"], gap["start"]
    cues = [s for s in route["guide"]["steps"] if s[-1] == "衔接"]
    if (not original["canDepart"] or not all(p["reverse"] for p in original["parts"])
            or any(route["receipt"].get(k) for k in ("crossMap", "locks", "walls", "portcullis"))
            or not link["forward"] or not link["reverse"] or link["kind"] != "native_transfer"
            or t["flags"] != [20, 20] or t["edge"] == t["opposite"] or t["fromFace"] == t["toFace"]
            or route["sources"][t["map"] + ".json.gz"] != t["digest"]
            or upper["faces"][-1][1] != t["fromFace"]
            or lower["faces"][0] != [upper["faces"][-1][0], t["toFace"]]
            or a != upper["points"][-1] or b != lower["points"][0] or not 0 < b[1] - a[1] <= 1.2
            or any(k in gap for k in ("mechanism", "frameOffset", "forwardOnly", "stones", "ladder"))
            or gap.get("surfaceCheck") is not True or survey["action"] != content_digest(gap)
            or not re.fullmatch("[a-f0-9]{64}", survey["source"])
            or row["guide"] != route["guide"] or row["guide"]["length"] != walk_meters(route["parts"])
            or len(cues) != count or cues[0][:2] != [0, len(upper["points"]) - 1]
            or cues[0][3:7] != gap["directions"] or cues[0][4] != gap["detail"]):
        raise ValueError(f"Changed leap: {key}")
    # Each survey checks three arcs at the same horizontal coordinates, using different foot heights.
    # 两档测量都要在相同的水平位置，按三种脚底高度复核跳跃轨迹。
    for tier in ("l", "h"):
        data = survey[tier]
        if data["points"] != [a, b] or len(data["contact"]) != 2:
            raise ValueError(f"Changed leap landing: {key}")
        for support, point in zip(data["contact"], (a, b)):
            if (support["radius"] != 0.30 or support["clearance"] != 2 or support["minNormal"] < 0.78
                    or support["shoeRadius"] != 0.17 or support["headroom"] <= 0.30
                    or not support["primitives"] or support["center"][::2] != point[::2]
                    or support["shoe"][::2] != point[::2] or abs(support["center"][1] - point[1]) >= 0.22):
                raise ValueError(f"Unsupported leap: {key}")
        for name in ("trace", "floor", "shoe"):
            arc = data["sweeps"][name]
            low, high = arc["riseRange"]
            if (arc["horizontal"] != 0.30 or arc["height"] != 2 or arc["footAllowance"] != 0.15
                    or not arc["vertical"] or arc["slices"] < 160 or not 0 < low < high <= 1.20
                    or arc["coefficients"] != survey["coefficients"]):
                raise ValueError(f"Unverified leap clearance: {key}")
    if "returnLeaps" in row:
        # A second ledge needs its own reverse sweep before either segment enters the pack.
        # 连续两次跳跃必须分别通过反向碰撞复测，才能把整段返程写入分包。
        stamps = row["returnLeaps"]
        if (not isinstance(stamps, list) or len(stamps) != count
                or any(part.get("frame") for part in route["parts"])):
            raise ValueError(f"Missing ledge return: {key}")
        checked = []
        for action, prior, stamp in zip(gaps, links, stamps, strict=True):
            current = dict(action, returnLeap=stamp)
            if transfer(current, action["end"], action["start"]) != dict(prior, reverse=True):
                raise ValueError(f"Changed ledge return: {key}")
            checked.append(current)
        gaps[:] = checked
        return dict(original, links=[dict(source, reverse=True) for source in links])
    gap["forwardOnly"] = True
    return dict(original, links=[dict(link, reverse=False), *links[1:]])


# Bind the old approach and its replacement to the same route and rewards.
# 每份摘要都绑定原有走法、新站位、路线编号和沿线奖励。
_STEP_RETURNS = {
    "0303c84ac35578ce84d88e666d5731291cc171f6d2527da6fab40925d22412a5",
    "09e4fb61fd81f4f14d074ab5f2215c34d8e4a5b3b10876b1bef0651ef209f076",
    "0ad26be8b05a16c9a3301eb39fde4cca1432ee306f0c3e0a8001283ad3aafb66",
    "0b039b084142aef77886f63ca9c9fe84fc2ccad702c25509eeb6eb2b3f43f32c",
    "23c76864ac16c617f5590908cad57f1ebe0a97965aa987cb8452bfa73f104bc5",
    "29429b2f39ab0588d52d0bfb5428d9af6d4746426a0e9bccd6d61ab3a49169d3",
    "35ed351ed29f4da9395eee3d08ab8bba922091ce543ddc8d690cf956a9724798",
    "3788623b9f085cf8428c321aaf633f970aaf849e3e8e013668a05b1332d38a1d",
    "379d1e54da9bb63c7ba886398946dd9a9dc76539e3fb5bb338b1f496771312a5",
    "3d23cac16b9cc598b4d627c23d70df5cc0cca8f05ed7048c711e70dd67f47864",
    "3fd38122e75ee240eaaad061b82d7333212a455fb1b7dd3f1ed0d3bd133c9e36",
    "45c33a2bcafd5b0e34bcf692581dfa0a5c2e6d906bd0f21173c1de64cab477b3",
    "4eb43cdf2f9e06e16cdad613db8f8e954c6d0f8b94f6bee504e71ee9b265de25",
    "54c3a568d8d9b36af3ac6030f0231d1dfc2ad4120f4dd69d0033134f7c6ddba9",
    "5763dac1d883092a75c0d1b09fea61f361417de30b9ecef8bdd6bdb4ca9e8dd2",
    "630858b2a53c32e90ee64abecac698d1b4b1f3d505d0546c35cdb4c8bb166817",
    "6d0b4cb578600f00d25b17d366c019ef71d7852d19f824bdd84c2dc9289f15ca",
    "714f5f470d671ead38e54214c07d1ef50eb8a905103214ef56b1d6b11ee55844",
    "75ce16aca03919ad5abf83b0d2ee30ddadd131c2ee4e29bd47a933ceba175f6b",
    "775f02a3a7673fedbe3552aaa1e5e5ea587fa257f71cc4690451492bc6d46e9a",
    "882553548218808a3ae0e7cabcd5ebb81e8e9f145733a2d6f5aa9b74f49e259f",
    "93dd8a5359798d69b02a5b5f0fdbde0257a0f96a31cd59ad66c43bcdd096686a",
    "9474d929dcf657eae1a36ac30a65ac2c070a64bee05cc4a52771100b53ab0b4b",
    "9686ea63fd0c56cbf92a288e712142a4601775c79c292df8553c7e8ecf9918d6",
    "9cc88d23133432f38c99134e9e320881e90c1fd92537c4e19f30d2aa5ccb21e0",
    "a4f0d3434b5fcef2da79354c226a095db5dae3bb483bd3aa5c9700161f01810b",
    "a9fd16c3559a1967a44355232ce54a2cb4b6cc3354e2a1c1d3f6670932be20ae",
    "c5b790664a1d28c9ae3bbf43f0c19ef0f113ca2a5badc7b5932cb9836deb7a35",
    "ca8e17dc302963e76495bab03e2ac09b4394b6159112ead639e3ececea8e674a",
    "cc5500a1e6c707208141b783c8881abfcf74dbed2dbf7a2f0b68d2a208a6aea3",
    "cfcb6ebcdb072c71cb9fa9130a8627279ff406606a93d4dd39ed350fba13e8aa",
    "d60ea76fb7210f605a80eafc01d7b438d26d9ddd4cbe62224793e31b607a68cd",
    "df1a05b3573df1fd576a7ca2f7e3f54cfa2eb633f9fdefa793a134143fd9bbce",
    "e7a93c7fdd8827c675cb795339c3891d2493b69cc19da98f2e2df3c92eb8b284",
    "eca3702f15bd59ef1eef1842e19183a24d0e9cab0aaeb4faebef16d298c6aa76",
    "f0a90d0e168cbfce2d95d6e93761489e7b01f360ac3fa75b9f7725178c4722e5",
    "fc30ad0d453505ee971906590bf1dec2f3f1e674e7b1c4d5d376cf83d9d2e368",
}


def _return_step(route, row, original):
    """Switch to the surveyed two-way edge between the same two faces.
    在原有两块地形面之间改走已经测量的双向边。
    """
    key = route["id"]
    if content_digest([key, row]) not in _STEP_RETURNS:
        raise ValueError(f"Changed step survey: {key}")
    record = row["returnStep"]
    prior = _rebuild(route, dict(row, guide=record["guide"]), original)
    old, = route["receipt"]["gaps"]
    gap = record["gap"]
    before, after = old["transition"], gap["transition"]
    if (not prior["canDepart"] or not all(part["reverse"] for part in prior["parts"])
            or prior["links"][0]["reverse"] or before["flags"] != [20, 52] or after["flags"] != [20, 20]
            or any(before[k] != after[k] for k in ("map", "digest", "fromFace", "toFace"))
            or any(before[k] == after[k] for k in ("edge", "opposite"))):
        raise ValueError(f"Missing adjacent return: {key}")

    # The first pass can reuse the archived points. Copy them before moving either endpoint.
    # 初次复核可能会直接引用归档坐标，改动两端站位前先复制这两段路。
    route["parts"] = deepcopy(route["parts"])
    guide = route["guide"] = row["guide"]
    route["receipt"]["gaps"] = [gap]
    left, right = route["parts"]
    left["points"][-1] = left["trace"][-1] = gap["end"]
    right["points"][0] = right["trace"][0] = gap["start"]
    link = _measured_crossing(route, 0, gap, record["survey"], _projected_crossing)
    if (not link["reverse"] or guide["length"] != walk_meters(route["parts"])
            or guide["relief"] != walk_relief(route["parts"], [link])):
        raise ValueError(f"Changed return crossing: {key}")
    parts = deepcopy(prior["parts"])
    parts[0]["anchors"][-1], parts[1]["anchors"][0] = record["anchors"]
    return dict(prior, parts=parts, links=[link])


def _coast_return(route, proof, row):
    """Rejoin the old shoreline walk through the neighbouring pair of boundary edges.
    经相邻的一对地块边返回，再接上原来的海岸路线。
    """
    key = route["id"]
    survey = row["returnCoast"]
    if (content_digest(survey) != "a0e8286b70979b575f638cc56d2b00c713481ea413b8afc30538b90d7f80d071"
            or proof["links"][0]["reverse"] or route["guide"]["length"] != row["priorMeters"]
            or route["origin"] != "grace_gravesite_plain_cerulean_coast_cerulean_coast_west"):
        raise ValueError(f"Changed coast survey: {key}")

    # Both states must agree on the unmodified ends. Replace only the short approach to row 95.
    # 两端保留原路线，只替换第 95 处接缝附近的短段。
    a, b = route["parts"]
    old, = route["receipt"]["gaps"]
    gap, left, right = survey["gap"], survey["left"], survey["right"]
    seam = gap["boundary"]
    x, y = seam["left"]["file"], seam["right"]["file"]
    if (old["boundary"]["record"] != dict(seam["record"], row=67)
            or a["faces"][-4:] != [[x, i] for i in (1662, 1661, 10613, 6460)] or a["joins"]
            or b["faces"][0] != [y, 11789] or any(p.get("frame") for p in (a, b))
            or not all(_on_walkable_face(face, pair) for face, pair in
                       zip(survey["panels"], (left, right[:2], right[1:]), strict=True))):
        raise ValueError(f"Wrong coast approach: {key}")
    a["faces"][-3:] = [[x, 12639]]
    b["faces"][:0] = [[y, 10498], [y, 3262]]
    b["joins"] = [i + 2 for i in b["joins"]]
    a["trace"][-4:] = a["points"][-2:] = left
    b["trace"][:1] = b["points"][:1] = right
    route["receipt"]["gaps"] = [gap]
    west, east = survey["anchors"]
    first, last = proof["parts"]
    links = [transfer(gap, left[-1], right[0], reversible_seam=True)]
    guide = row["guide"]
    if (walk_meters(route["parts"]) != guide["length"]
            or walk_relief(route["parts"], links) != guide["relief"]
            or len(guide["steps"]) != len(route["guide"]["steps"])):
        raise ValueError(f"Changed coast guide: {key}")
    for old_step, step in zip(route["guide"]["steps"], guide["steps"], strict=True):
        part, index, level = old_step[:3]
        if step[:3] != [part, index + (2 if part and index else 0), level]:
            raise ValueError(f"Changed coast stop: {key}")
    return dict(proof, links=links, parts=[
        dict(first, anchors=first["anchors"][:-2] + west),
        dict(last, anchors=east + last["anchors"][1:]),
    ])


# Both bridge approaches use the same two native edges. Keep the approval tied to each complete route.
# 两条通往断桥的路共用同一对原生地形边。每条路线按各自的完整凭据验收。
_BRIDGE_RETURNS = {
    "walk-365d74ad19647c": "e7962bb3a19f9955b1a9f494544a0fb435b35aed2977516f2d8c345c1ef52edf",
    "walk-8a0cca8ab619b4": "eebbc706727bdca113b7f2a3e7060224a6e413dae75ed3445dab714b8152b1e3",
}


def _bridge_return(route, proof, row):
    key = route["id"]
    survey = row["returnSeam"]
    old, = route["receipt"]["gaps"]
    link, = proof["links"]
    edge = survey["boundary"]
    a, b = survey["end"], survey["start"]
    if (old["reason"] != "map_edge" or link["reverse"] or not link["forward"] or not proof["canDepart"]
            or edge["record"] != old["boundary"]["record"] or row["priorMeters"] != route["guide"]["length"]
            or dist(a, b) >= .1 or not all(dist(x, y) < .1 for x, y in
                zip(edge["left"]["interval"], edge["right"]["interval"], strict=True))):
        raise ValueError(f"Unmatched bridge edges: {key}")

    # The non-planar hexagon on the southern bank is split along the diagonal from vertex 3 to 5.
    # 南侧六边形不共面，沿第 3 号至第 5 号顶点的对角线分别核对进出两段。
    north, south = survey["panels"]
    left, right = route["parts"]
    first = right["trace"][1]
    pin = [u + (v - u) * survey["split"] for u, v in zip(b, first, strict=True)]
    if (not 0 < survey["split"] < 1 or not _on_walkable_face(north, [left["trace"][-2], a, *edge["left"]["interval"]])
            or not _on_walkable_face([south[3], south[5], south[0]], [b, pin, *edge["right"]["interval"]])
            or not _on_walkable_face(south[3:6], [pin, first])):
        raise ValueError(f"Unsupported bridge crossing: {key}")

    updated = []
    for side, index, point, part, evidence in zip(
            ("left", "right"), (-1, 0), (a, b), route["parts"], proof["parts"], strict=True):
        lip = edge[side]
        u, v = lip["interval"]
        if (lip != dict(old["boundary"][side], interval=[u, v]) or dist(u[::2], v[::2]) < .9
                or not evidence["reverse"] or part["faces"][index] != [lip["file"], lip["face"]]
                or lip["digest"] != route["sources"][lip["map"] + ".json.gz"]):
            raise ValueError(f"Changed bridge support: {key}")
        support = [[lip["digest"], lip["file"], lip["face"]]]
        anchors = list(evidence["anchors"])
        anchors[index] = content_digest([point, support])[:24]
        updated.append(dict(evidence, anchors=anchors))
        part["points"][index] = part["trace"][index] = point

    # Both tails cross the same portal before they split. Keep their original final supports.
    # 两段路线先经过同一处地面交界再分开，各自的终点仍落在原地形面上。
    fork = survey["fork"]
    tail, anchors = fork["tail"], fork["anchors"]
    if (tail["trace"][:4] != right["trace"][:4] or tail["faces"][:4] != right["faces"][:4]
            or tail["points"][0] != b or tail["points"][-1] != right["points"][-1]
            or tail["faces"][-1] != right["faces"][-1] or tail["joins"] or right["joins"]
            or len(tail["trace"]) != len(tail["faces"]) + 1 or len(anchors) != len(tail["points"])
            or anchors[8] != "c8c6cddb51e6cfae3b262ba5"
            or any(anchors[i] != updated[1]["anchors"][i] for i in (0, -1))):
        raise ValueError(f"Changed bridge fork: {key}")
    route["parts"][1] = tail
    updated[1] = dict(updated[1], anchors=anchors)
    gap = dict(old, boundary=edge, end=a, start=b, distance=round(dist(a, b), 2),
               height=round(b[1] - a[1], 2), horizontal=round(dist(a[::2], b[::2]), 2))
    links = [transfer(gap, a, b, reversible_seam=True)]
    if (content_digest([proof, old, row, updated, links]) != _BRIDGE_RETURNS.get(key)
            or walk_meters(route["parts"]) != row["guide"]["length"]
            or walk_relief(route["parts"], links) != row["guide"]["relief"]):
        raise ValueError(f"Bridge return changed: {key}")
    route["receipt"]["gaps"] = [gap]
    route.pop("terrain", None)
    return dict(proof, parts=updated, links=links)



def _align_seam(route, proof, row):
    """Move only the two stations at one surveyed tile boundary.
    只在已核准的同一条地形接缝上调整两侧站位。
    """
    key = route["id"]
    gap, = route["receipt"]["gaps"]
    link, = proof["links"]
    survey = row["alignedSeam"]
    fraction, inset = survey["fraction"], survey["inset"]
    boundary = gap.get("boundary") or gap.get("subedge")
    if (not boundary or gap["reason"] != "map_edge" or not link["forward"] or not proof["canDepart"]
            or not all(part["reverse"] for part in proof["parts"]) or "frameOffset" in gap
            or not (0 < fraction < 1 and 0 < inset < 1) or row["guide"] != route["guide"]):
        raise ValueError(f"Invalid seam survey: {key}")

    # The two edges need not coincide in height. Interpolate on each one separately.
    # 两条边的高度可能不同。先分别沿原边插值，再朝各自地面内的原站位收进少许。
    positions, updated = [], []
    for side, index, neighbor, part, evidence, face in zip(
            ("left", "right"), (-1, 0), (-2, 1), route["parts"], proof["parts"], survey["faces"], strict=True):
        edge = boundary[side]
        file, number = part["faces"][index]
        u, v = edge["interval"]
        point = part["points"][index]
        station = [round(((1 - fraction) * a + fraction * b) * (1 - inset) + inset * p, 4)
                   for a, b, p in zip(u, v, point, strict=True)]
        if (edge["file"] != file or edge["face"] != number or edge["digest"] != route["sources"]["m" + file[1:12] + ".json.gz"]
                or point != part["trace"][index] or dist(u, v) <= 0
                or not _on_walkable_face(face, [part["trace"][neighbor], station])):
            raise ValueError(f"Invalid seam support: {key}")
        anchors = list(evidence["anchors"])
        support = [[edge["digest"], file, number]]
        if anchors[index] != content_digest([point, support])[:24]:
            raise ValueError(f"Changed seam anchor: {key}")
        anchors[index] = content_digest([station, support])[:24]
        updated.append(dict(evidence, anchors=anchors))
        part["points"][index] = part["trace"][index] = station
        positions.append(station)

    a, b = positions
    gap.update(end=a, start=b, distance=round(dist(a, b), 2), height=round(b[1] - a[1], 2),
               horizontal=round(dist(a[::2], b[::2]), 2))
    # Retain the original one-way limit even when both stations are now close.
    # 即使两处新站位很近，也要保留原始的单向限制。
    revised = transfer(gap, a, b, reversible_seam=link["reverse"])
    proof = dict(proof, parts=updated, links=[revised])
    if not revised["reverse"]:
        _outbound_seam(route, proof)
    if (dist(a, b) >= .1 or walk_meters(route["parts"]) != row["guide"]["length"]
            or walk_relief(route["parts"], proof["links"]) != row["guide"]["relief"]
            or content_digest([route["parts"], gap, updated, revised]) != survey["verified"]):
        raise ValueError(f"Changed seam replay: {key}")
    route.pop("terrain", None)
    return proof


# Each digest identifies a full sequence of measured landings, including its origin.
# 每份摘要都对应从指定赐福出发的一整组实测落点。
_CAVE_SURVEYS = frozenset({
    "072528728b6cdd227320f65319df0b3f3f25ed0bcbb7f891f119e630e1f46553",
    "084076662b8a7138caa175eb4c58bbcdec4fb3ade3c0a872a1f07cc8c27f18d0",
    "0d185ff562561f677cdd8654026272968510e97c1968dfe22838a9883ec6172c",
    "12367e674e34da1a6e86e2fc3650420746b4ef2231bd6c30e530eab1f4ff85b4",
    "24222abeeefce64c1e5d16023374fedf3d31430de42a13bc881b414b47cc58f5",
    "2aff1e17d497c606afe6870afb8d70364dac330db7461d577bd04dfb0497d32f",
    "36fce449c5cdd329d1ee776e2ea61fe41dd73aa7161d361d4d13bad2f05f7684",
    "4026f8f8ca031cacbd9d29cc40d4f1de5877742c21cf9f644cfd8b3347412ec6",
    "570037ef7bfba3a9272a7173709b75bc350a51e01f6db4765b848446b59cd84e",
    "5f086078de6e0558049674c6f8a4f6f64c158ea3b049148e8595edddbcc71851",
    "7dad55aca182662029b480bf62a7d6913661ec10bfd62a1fac946d133e81f915",
    "8aae00a49d613689de0071798daf80d63fd2b4390255110ff7e9093de85c09d6",
    "90ed886d90f93c701413842c0cafeb326b5e46215b55b1c41a658f7176fa2440",
    "a269dc0a83867fb33c14e902262c758a7c07e40f648caba36417f943c1b6278f",
    "b4b6a3c2ff32bf0b6009e45230af8e0d4f31ca9ac205989e6010514dde848fc0",
    "c8a3650ab133cfff07b66d00f96d14b7c0778a7b26b3c340acb8064b562d1f77",
    "d938247a65eda46b9db1540d57f97ba8092d9bba7a68250cfb30d12ed2cac9ee",
    "e164a661bda5910ff5849f5cf778128809adb0d929e65f524b4a19939034942a",
    "e28b59f7a9c19c4010b022f145b261b14600b7bbd56754ab798be3b532e22b3a",
    "e618f39f821bee57d5ddafc31cda52dfdf0f1dbb43e6a2ad7787d398fdd75c25",
    "f1dfc5b07f0b5eaf61e458ed3986e442d99cb9e627441d966b1b939a5b4112fc",
    "f68c35ba35f633dd6a347352d29ec808fdc789618a97699fc655569a071d6164",
    "f8e891690d0dcea56155cf7075521d6f986c0d121ed4a0c17c4bb9cf2035ed58",
})


# River and cloister archives store instructions in separate fields. Bind the four displayed strings.
# 河岸和大回廊档案分栏记录指引，核验时须绑定玩家看到的四项文字。
_RIVER_SURVEYS = frozenset({
    "046be317808ed017a6463f42cbd389817dcf324031dd58598f11431373facfe3",
    "109c795dcdf67937ecb149460ae1f8e76f558bc371cd7457f93089e199c8461d",
    "23c23f0e8a08e179e94b111dbc12612406e1df9f37c44817952b87077c801ac7",
    "2509f2a0fa0df8046f0b88a9b614bb03ac7b59f080357109cf1b46befe762b66",
    "6489b433ab9fcb0db865a01ff50d1a1db3a70ac0d9322e5beb2c721847ab683b",
    "656c88f9b4180aa0571aee00fe63b322a517d1cb6ffdac4b26c0a2221ba2aa31",
    "7326ed7a331159db06d239523597851438ccdc73af8cd1e199b6d033144bc84c",
    "947510fa1e24155d3b1864525ed74ccc553e044726665460135f8f929650c033",
    "b9fe1ea484090339da69ba5aa713638bd09040c7d862a3b807e7f31f83e71ef0",
    "f51d0ef9b4850f73e10718db08f3cfbf72213e8a331f02d52c76101184f29a64",
})


_GROTTO = "grace_altus_plateau_main_perfumer_s_grotto"


def _grotto_guide(route, row):
    """Keep the short step in the instructions and round only its contribution to the walk.
    玩家在岩台上的挪步须保留在指引中，统计步行距离时才按米取整。
    """
    guide = deepcopy(route["guide"])
    parts = route["parts"]
    if (row["origin"] != route["origin"] or row["origin"] != _GROTTO
            or set(row) != {"priorMeters", "caveCrossings", "original", "origin", "sites", "guide"}
            or guide["length"] != row["priorMeters"] or guide["length"] != walk_meters(parts) + 1
            or [i for i, part in enumerate(parts) if walk_meters([part]) == 0] != [3]):
        raise ValueError(f"Changed grotto distance: {route['id']}")
    start, end = parts[3]["points"]
    cue, = [s for s in guide["steps"] if s[:2] == [3, 0]]
    if (round(100 * dist(start, end)) != 20 or cue[4] != "从新起点出发，沿亮线走约 1 米。"):
        raise ValueError(f"Changed grotto footing: {route['id']}")
    cue[4] = "在第一处岩台上向北挪约 20 厘米，站稳后再下到第二处岩台。"
    guide["length"] -= 1
    return guide


def _cave_crossings(route, row, original):
    """Verify complete chains of rock landings and projected native edges before restricting returns.
    先复核整段石阶和原生跨越的投影落点，再收紧返程权限。
    """
    key = route["id"]
    receipt, parts, guide = route["receipt"], route["parts"], route["guide"]
    links = original["links"]
    gaps = receipt["gaps"]
    survey = row["caveCrossings"]
    if route["origin"] == _GROTTO:
        guide = _grotto_guide(route, row)
        if guide["relief"] != walk_relief(parts, links):
            raise ValueError(f"Changed grotto elevation: {key}")
    cues = [s for s in guide["steps"] if s[-1] == "衔接"]
    if (not original["canDepart"] or not all(p["reverse"] for p in original["parts"])
            or any(receipt.get(k) for k in ("crossMap", "locks", "walls", "portcullis"))
            or {g["reason"] for g in gaps} != {"stone_steps", "native_transfer"}
            or guide != row["guide"] or guide["length"] != walk_meters(parts)
            or len(cues) != len(gaps) or len(links) != len(gaps) or len(survey["offsets"]) != len(gaps)):
        raise ValueError(f"Incomplete cave survey: {key}")
    legacy = "markersDigest" in survey
    if legacy and content_digest([cue[3:7] for cue in cues]) != survey["markersDigest"]:
        raise ValueError(f"Changed river instructions: {key}")
    ends = []
    for i, (gap, cue, link) in enumerate(zip(gaps, cues, links, strict=True)):
        left, right = parts[i:i + 2]
        a, b = gap["end"], gap["start"]
        adjacent = [left["faces"][-1], right["faces"][0]]
        ends.append(adjacent)
        offsets = survey["offsets"][i]
        if (a != left["points"][-1] or b != right["points"][0] or not link["forward"]
                or gap["reason"] != link["kind"] or cue[:2] != [i, len(left["points"]) - 1]
                or len(cue) != 8 or not all(cue[3:7])
                or (not legacy and cue[3:7] != gap.get("directions"))
                or (legacy and ("directions" in gap or cue[4] != gap.get("detail")
                                or cue[5] != gap.get("cue", cue[5])))
                or any(gap.get(k) for k in ("mechanism", "frameOffset", "requiresMount", "trigger", "forwardOnly"))
                or len(offsets) != 2 or any(type(n) is not int or n < 0 for n in offsets)):
            raise ValueError(f"Changed cave crossing: {key}")
        faces = [n + f for n, (_, f) in zip(offsets, adjacent, strict=True)]
        if gap["reason"] == "native_transfer":
            t = gap["transition"]
            tile = t["map"]
            if (gap.get("surfaceCheck") is not True or t["edge"] == t["opposite"]
                    or faces != [t["fromFace"], t["toFace"]] or t["fromFace"] == t["toFace"]
                    or t["flags"] != [20, 20 if link["reverse"] else 52]
                    or route["sources"][tile + ".json.gz"] != t["digest"]
                    or not -14 <= b[1] - a[1] <= 1.2 or not 0 < dist(a[::2], b[::2]) <= 4
                    or max(dist(a, t["depart"]), dist(b, t["arrival"])) > .06):
                raise ValueError(f"Unverified cave edge: {key}")
        else:
            s = gap["stones"]
            tile = s["map"]
            leap = legacy and s["kind"] == "leap" and len(s["legs"]) == 1 and gap.get("cue") == cue[5]
            if (link["reverse"] or not (leap or s["kind"] in {"climb", "drop", "threshold"})
                    or not s["legs"] or a != s["departure"] or b != s["legs"][-1]["point"]
                    or not re.fullmatch("[a-f0-9]{64}", s["digest"])
                    or [s["faces"][0], s["faces"][-1]] != faces
                    or len(s["faces"]) != len(s["legs"]) + 1 or any(x is not None for x in s["faces"][1:-1])):
                raise ValueError(f"Unverified cave landing: {key}")
            for leg in s["legs"]:
                p = leg["point"]
                if (not -14 <= p[1] - a[1] <= 1.2 or not 0 < dist(a[::2], p[::2]) <= 4
                        or abs(leg["distance"] - dist(a, p)) > .011
                        or abs(leg["rise"] - (p[1] - a[1])) > .011
                        or abs(leg["run"] - dist(a[::2], p[::2])) > .011):
                    raise ValueError(f"Changed cave step: {key}")
                a = p
        if any("m" + name[1:12] != tile for name, _ in adjacent):
            raise ValueError(f"Wrong cave tile: {key}")
    claim = {"origin": route["origin"], "terrain": route["sources"], "ends": ends,
             "actions": gaps, "survey": survey}
    approved = _RIVER_SURVEYS if legacy else _CAVE_SURVEYS
    if route["origin"] == _GROTTO:
        approved = {"ea3df1cd594ab69252b83399fc2b84a00dae1bc9a8dfa2a87b08ee0f30bfdf0a"}
    if content_digest(claim) not in approved:
        raise ValueError(f"Unknown cave survey: {key}")
    # Only the outward instructions have been replayed. Apply the restriction after every check succeeds.
    # 只核验了去程指引，全部检查通过后才能撤掉反向许可。
    for gap, link in zip(gaps, links, strict=True):
        if link["reverse"]:
            gap["forwardOnly"] = True
    return dict(original, links=[dict(link, reverse=False) for link in links])


def _return_links(route, row, original):
    """Bind each authorized return to its own action without changing the next one.
    各段返程逐一绑定到原动作，保留相邻动作的独立凭据。
    """
    key = route["id"]
    gaps = route["receipt"]["gaps"]
    climbs = any(g["reason"] == "ladder" for g in gaps)
    field = "returnClimbs" if climbs else "returnRides"
    if field not in row:
        raise ValueError(f"Mismatched return itinerary: {key}")
    kinds = [gap["reason"] for gap in gaps]
    if climbs and set(kinds) != {"ladder"} and kinds not in (
        ["ladder", "event_lift"], ["paired_lift", "ladder"], ["paired_lift", "ladder", "ladder"],
    ):
        raise ValueError(f"Unexpected ladder sequence: {key}")
    links = original["links"].copy()
    for i, (gap, source) in enumerate(zip(gaps, row[field], strict=True)):
        if gap["reason"] == "map_edge" and source is None:
            continue
        if gap["reason"] == "ladder":
            if not isinstance(source, list) or len(source) != 2:
                raise ValueError(f"Missing climb survey: {key}")
            gaps[i] = dict(gap, returnClimb=source)
        elif gap["reason"] in ("paired_lift", "event_lift"):
            gaps[i] = dict(gap, returnRide=[row["liftEvents"][i], source])
        else:
            raise ValueError(f"Unexpected return itinerary: {key}")
        links[i] = dict(links[i], reverse=True)
    return dict(original, links=links)


# Only the outside has a working handle. Check the opened state on the way out.
# 玩家只能从门外推开正门，离开时要核对这扇门的开启记录。
_OPENING_SIDE = "a060fef7b1198364c3714043fd7c1aa38077830dee8e5bd98e63c9adc1ca078a"


def _opening_side(route, row, proof):
    receipt, parts, key = route["receipt"], route["parts"], route["id"]
    if (set(row) - {"openedExit"} != {"original", "origin", "sites", "guide", "openingSide"}
            or len(parts) != 2 or len(proof["links"]) != 1 or len(proof["parts"]) != 2
            or not proof["canDepart"] or not all(p["reverse"] for p in proof["parts"])
            or any(receipt.get(k) for k in ("variant", "crossMap", "locks", "trigger", "walls", "portcullis"))
            or row["guide"] != route["guide"] or row["guide"]["length"] != walk_meters(parts)):
        raise ValueError(f"Unexpected doorway approach: {key}")
    gap, = receipt["gaps"]
    link, = proof["links"]
    outside, inside = parts
    door = gap["mechanism"]
    cue, = [step for step in row["guide"]["steps"] if step[-1] == "衔接"]
    faces = [outside["faces"][-1], inside["faces"][0]]
    anchors = [proof["parts"][0]["anchors"][-1], proof["parts"][1]["anchors"][0]]
    stamp = content_digest([route["origin"], route["sources"], faces, anchors, gap, proof["links"]])
    if (stamp != _OPENING_SIDE or door["kind"] != "opening_side" or link["reverse"]
            or receipt["map"] != door["map"] or receipt["endMap"] != door["map"]
            or outside["points"][-1] != gap["end"] or inside["points"][0] != gap["start"]
            or cue[:2] != [0, len(outside["points"]) - 1] or cue[4:6] != [gap["detail"], gap["cue"]]
            or row["openingSide"] != {"door": door["gate"]["entity"], "flag": door["flag"], "evidence": stamp}):
        raise ValueError(f"Changed doorway crossing: {key}")
    if "openedExit" not in row:
        return proof
    exit_stamp = row["openedExit"]
    if exit_stamp != {"door": door["gate"]["entity"], "opened": door["flag"],
                     "evidence": "b79025ebc5c4c4ce35b34510695e71535447e4abbd8eba980ecce3f4799bd546"}:
        raise ValueError(f"Changed exit latch: {key}")
    receipt["gaps"] = [dict(gap, returnThreshold=exit_stamp)]
    return dict(proof, links=[dict(link, reverse=True)])


# The cellar exists on two terrain sheets. Each has its own faces and event archive.
# 驿站街遗迹地下室有两份地形，各自核对地面和事件原件。
_BATTLE_PASSAGES = {
    "ca79827dcaf175745a1d5e7a14042068efe42e3b72d9d3db54eed445cbe51437",
    "e328de75a831cce7c712105576b4b9afbc0d42f4d334a9fefa8cb8f627afd5c6",
    "f517da5fe72264d0feb2f89da1329014974b33ab62e925cb888c161bda022e6b",
    "79209a3d0767aa82180dddfcae678b5157cb6e481a2a10ade1742f1637469292",
}


def _battle_passage(route, row, original):
    key = route["id"]
    parts, receipt = route["parts"], route["receipt"]
    gaps, survey = receipt["gaps"], row["battlePassage"]
    digest = content_digest([route["origin"], route["sources"], gaps, survey, original["links"]])
    if (set(row) != {"original", "origin", "sites", "guide", "battlePassage"}
            or digest not in _BATTLE_PASSAGES or row["guide"] != route["guide"]
            or not original["canDepart"] or not all(p["reverse"] for p in original["parts"])
            or receipt["map"] != receipt["endMap"] or receipt["variant"] != receipt["map"].endswith("_10")):
        raise ValueError(f"Changed battle passage: {key}")
    crossings = []
    for i, (gap, marks, stamp) in enumerate(zip(gaps, survey["marks"], survey["stamps"], strict=True)):
        first, second = original["parts"][i:i + 2]
        if (marks != [first["anchors"][-1], second["anchors"][0], parts[i]["faces"][-1], parts[i + 1]["faces"][0]]
                or gap["mechanism"]["map"] != receipt["map"]):
            raise ValueError(f"Displaced battle passage: {key}")
        label = "returnThreshold" if gap["reason"] == "switch_door" else "returnArena"
        crossings.append({**gap, label: stamp})
    receipt["gaps"] = crossings
    return dict(original, links=[dict(link, reverse=True) for link in original["links"]])


def _well_door(route, row, original):
    # A confirmed climb grants access to the shaft. The key gate guards only the next crossing.
    # 核准井梯只允许上下井，进入毒沼时单独核对铁门。
    key = route["id"]
    spans, receipt = route["parts"], route["receipt"]
    if (set(row) != {"original", "origin", "sites", "guide", "wellDoor"}
            or len(spans) != 3 or len(original["links"]) != 2 or not original["canDepart"]
            or not all(p["reverse"] and p["floor"] == "m20_00_00_00" for p in original["parts"])
            or receipt["map"] != "m20_00_00_00" or receipt["endMap"] != receipt["map"]
            or receipt["variant"] or row["guide"] != route["guide"]):
        raise ValueError(f"Changed well approach: {key}")
    survey = row["wellDoor"]
    climb, door = receipt["gaps"]
    above, shaft, bank = original["parts"]
    anchors = [above["anchors"][-1], shaft["anchors"][0], shaft["anchors"][-1], bank["anchors"][0]]
    faces = [spans[0]["faces"][-1], spans[1]["faces"][0], spans[1]["faces"][-1], spans[2]["faces"][0]]
    record, stamp = survey["climb"]
    evidence = content_digest([route["origin"], route["sources"], anchors, faces, [climb, door],
                               record, survey["threshold"], original["links"]])
    if (evidence != "e7f66de790f121570053530bb6bfc54e5c02281883caee88a70f4698283c6e5a"
            or evidence != survey["evidence"] or stamp != return_climb(receipt["map"], climb, record)):
        raise ValueError(f"Unverified well ladder or gate: {key}")
    receipt["gaps"] = [dict(climb, returnClimb=survey["climb"]), dict(door, returnThreshold=survey["threshold"])]
    return dict(original, links=[dict(link, reverse=True) for link in original["links"]])


def _rebuild(route, row, original):
    key = route["id"]
    surveys = ("battlePassage", "heroGate", "wellDoor", "openingSide", "passagePrefix", "branch", "stepDetour", "caveCrossings", "arenaExit", "liftEvents", "groundEvents", "surveyedLeap", "alignedSeam", "returnSeam",
               "landing", "ladder", "ladderEvents", "descent", "corridor", "measuredFloor", "arcade")
    returns = row.keys() & {"returnRides", "returnClimbs"}
    if returns and (len(returns) != 1 or not row.keys() & {"ladder", "ladderEvents", "liftEvents"}):
        raise ValueError(f"Missing return evidence: {key}")
    if "openedExit" in row and "openingSide" not in row:
        raise ValueError(f"Missing opening-side survey: {key}")
    if "returnCoast" in row and "alignedSeam" not in row:
        raise ValueError(f"Missing original coast seam: {key}")
    if "returnArena" in row and "arenaExit" not in row:
        raise ValueError(f"Missing arena survey: {key}")
    if "returnThreshold" in row and "groundEvents" not in row:
        raise ValueError(f"Missing doorway survey: {key}")
    if "returnLeaps" in row and "surveyedLeap" not in row:
        raise ValueError(f"Missing ledge survey: {key}")
    if sum(name in row for name in surveys) > 1:
        raise ValueError(f"Conflicting pickup surveys: {key}")
    if "arcade" in row:
        return rebuild_arcade(route, row, original)
    if "measuredFloor" in row:
        return rebuild_floor(route, row, original)
    if "corridor" in row:
        return _corridor(route, row, original)
    parts = route["parts"]
    gaps = route["receipt"]["gaps"]
    if (route.get("returnParts") or route.get("retrace") or route["receipt"].get("approachOnly")
            or not gaps or len(gaps) + 1 != len(parts)):
        raise ValueError(f"Unexpected pickup structure: {key}")
    if "battlePassage" in row:
        return _battle_passage(route, row, original)
    if "heroGate" in row:
        return _lever_action(route, original, gate_record=row)
    if "wellDoor" in row:
        return _well_door(route, row, original)
    if "openingSide" in row:
        return _opening_side(route, row, original)
    if "passagePrefix" in row:
        return _passage_prefix(route, row, original)
    if "branch" in row:
        return rebuild_branch(route, row, original)
    if "stepDetour" in row:
        return rebuild_detour(route, row, original, _projected_crossing, _stone_survey)
    if "caveCrossings" in row:
        return _cave_crossings(route, row, original)
    if "returnSeam" in row:
        return _bridge_return(route, original, row)
    if "alignedSeam" in row:
        if "returnCoast" in row:
            prior = _align_seam(route, original, dict(row, guide=route["guide"]))
            return _coast_return(route, prior, row)
        return _align_seam(route, original, row)
    if "arenaExit" in row:
        gap, = gaps
        link, = original["links"]
        cue, = [step for step in route["guide"]["steps"] if step[-1] == "衔接"]
        receipt = route["receipt"]
        if (not original["canDepart"] or not all(p["reverse"] for p in original["parts"])
                or any(receipt.get(k) for k in ("crossMap", "walls", "locks", "portcullis"))
                or link["kind"] != "encounter_gate" or link["reverse"]
                or gap["mechanism"]["map"] != receipt["map"] or exit_record(gap) != row["arenaExit"]
                or parts[0]["points"][-1] != gap["end"] or parts[1]["points"][0] != gap["start"]
                or cue[:2] != [0, len(parts[0]["points"]) - 1] or cue[4:6] != [gap["detail"], gap["cue"]]
                or row["guide"] != route["guide"] or row["guide"]["length"] != walk_meters(parts)):
            raise ValueError(f"Changed arena exit: {key}")
        if "returnArena" in row:
            # The existing victory flag guards both directions at this exact threshold.
            # 原有的胜利条件在门槛两侧都生效，返程只能穿过同一道门。
            stamp = row["returnArena"]
            if (any(stamp[field] != row["arenaExit"][field] for field in ("flag", "gate"))
                    or any(part.get("frame") for part in parts) or receipt.get("approachOnly")):
                raise ValueError(f"Changed arena threshold: {key}")
            crossing = dict(gap, returnArena=stamp)
            permit = transfer(crossing, crossing["end"], crossing["start"])
            if not permit["reverse"] or permit != dict(link, reverse=True):
                raise ValueError(f"Changed arena return: {key}")
            gaps[0] = crossing
            return dict(original, links=[permit])
        return original
    if "liftEvents" in row:
        if "stairDescent" in row:
            original = _stair_descent(route, original, row)
            row = {k: v for k, v in row.items() if k not in {"priorMeters", "stairDescent"}}
        elif "liftLanding" in row:
            if not returns:
                raise ValueError(f"Missing lift return: {key}")
            original = _lift_stop(route, row, original)
        _check_lifts(route, original, row)
        if row.get("platformSequence") == _HERO_RIDE:
            return _lever_action(route, original)
        return _return_links(route, row, original) if returns else original
    if "surveyedLeap" in row:
        return _surveyed_leap(route, row, original)
    if "groundEvents" in row:
        if (row["guide"] != route["guide"] or row["guide"]["length"] != walk_meters(parts)
                or row["groundEvents"] != _ground_events(route, original, row["groundEvents"])):
            raise ValueError(f"Changed ground evidence: {key}")
        if "returnThreshold" in row:
            # A doorway survey cannot authorize any other gap in the route.
            # 门洞的复测只覆盖门槛本身，不适用于同一路线上其他落差。
            if (len(gaps) != 1 or gaps[0].get("stones", {}).get("kind") != "threshold"
                    or any(part.get("frame") for part in parts)):
                raise ValueError(f"Unexpected doorway: {key}")
            crossing = dict(gaps[0], returnThreshold=row["returnThreshold"])
            link = transfer(crossing, crossing["end"], crossing["start"])
            if original["links"] != [dict(link, reverse=False)] or not link["reverse"]:
                raise ValueError(f"Changed doorway return: {key}")
            gaps[0] = crossing
            return dict(original, links=[link])
        return original
    if "descent" in row:
        return _native_descent(route, row, original)
    if "ladderEvents" in row:
        # Native ladders keep both their original geometry and the signed direction of each climb.
        # 原有梯子沿用原始轨迹，逐段核对登记事件和攀爬方向。
        events = [_ladder_event(gap, key) for gap in gaps]
        if (events != row["ladderEvents"] or row["guide"] != route["guide"]
                or not original["canDepart"]):
            raise ValueError(f"Inconsistent ladder survey: {key}")
        return _return_links(route, row, original) if returns else original
    if "ladder" in row:
        prior = _ladder_descent(route, row["ladder"])
        if not returns:
            return prior
        gap, = route["receipt"]["gaps"]
        if (returns != {"returnClimbs"} or route["receipt"].get("trigger")
                or len(row["returnClimbs"]) != 1 or len(row["returnClimbs"][0]) != 2
                or row["returnClimbs"][0][1] not in _DESCENT_RETURNS or prior["links"][0]["reverse"]
                or any(p.get("frame") for p in route["parts"])):
            raise ValueError(f"Unverified ladder descent: {key}")
        route["receipt"]["gaps"] = [gap]
        return _return_links(route, row, prior)
    proof = original
    if revision := row.get("landing"):
        points, updated = revision["points"], revision["gaps"]
        if (len(points) != len(parts) or len(updated) != len(gaps)
                or points[0][0] != parts[0]["points"][0] or points[-1][-1] != parts[-1]["points"][-1]):
            raise ValueError(f"Pickup endpoints changed: {key}")
        for i, (old, fresh) in enumerate(zip(gaps, updated, strict=True)):
            if old["reason"] != fresh["reason"] or old.get("transition") != fresh.get("transition"):
                raise ValueError(f"Transfer changed: {key}")
            if old["reason"] == "map_edge" and (
                _boundary(old) != _boundary(fresh)
                or fresh["end"] != points[i][-1] or fresh["start"] != points[i + 1][0]
            ):
                raise ValueError(f"Pickup boundary changed: {key}")
        # Keep the same mesh faces. The survey only replaces the approach and landing coordinates.
        # 保留原来的地形面，只调整接近和离开衔接处时的站位。
        for part, line in zip(parts, points, strict=True):
            trace, prior = part["trace"], part["points"]
            if len(line) < 2 or len(trace) < 2 or (trace[0], trace[-1]) != (prior[0], prior[-1]):
                raise ValueError(f"Inconsistent ground trace: {key}")
            trace[0], trace[-1] = line[0], line[-1]
            part["points"] = line
        # A previous terrain drawing describes the old landing and is never a projection input.
        # 旧地形示意图对应原站位，重建后不再保留。
        route.pop("terrain", None)
        route["receipt"]["gaps"] = updated
        proof = revision["proof"]
    return proof


def register_pickups(records, catalog, featured, *, stationary=None):
    """Reconcile every reviewed route with all rewards sharing the same stance.
    一条路线可能通往同一站位上的多种奖励，登记时逐个核对。
    """
    stationary = {} if stationary is None else stationary
    if records.keys() & stationary.keys():
        raise ValueError("Conflicting pickup reviews")
    exits = {key: row for key, row in records.items()
             if any("movingExit" in event for event in row.get("liftEvents", ()))}
    if exits and content_digest(exits) != "40faecf5176f73008227da0aa93ebfc629a2b03533096aeb55bc57d0407ef53c":
        raise ValueError("Changed moving platform roster")
    galleries = {key: row for key, row in records.items() if "arcade" in row}
    if galleries and content_digest(galleries) != "c6c573ada190135f978252eababad5e3f3bcbaf2256510b59b1eabd9c6b00838":
        raise ValueError("Changed Sellia Gateway pickups")
    measured = {key: row for key, row in records.items() if "measuredFloor" in row}
    if measured and content_digest(measured) != "36429091e3995713779016dcf282d81a3e8150ce9a1909bfe745cbbd7afb2a41":
        raise ValueError("Changed measured pickup roster")
    sequences = {key: platform_approach(key, row) for key, row in records.items() if "platformSequence" in row}
    cabins = {key: row for key, row in sequences.items() if "returnRides" in row}
    if cabins:
        if content_digest(cabins) != "2ba3da80ce88e39537641c500baecebb7bfc75f5f171a53c6851d378ed6805d7":
            raise ValueError("Changed upper cabin returns")
        sequences.update({key: _cabin_departure(row) for key, row in cabins.items()})
    rosters = {
        26: "fc21b2a77430ad219c3140d4be19e6907e4f8d6964de545425f72ddf240b6f86",
        85: "6cfe3990fdc98cd28625b7e21c5e14f18df35e5256f571595aaed11966c38869",
        111: "e72bb90f68e300eec56a9f34a5a4094c8503da333271a0edf2016a6d6bb09b5e",
        9: "af7df71d2520af064b403424820467cf028a3ee450da769429a04ff4213a4f43",
        120: "007045adb9442fef8856e407da28cecaa3dceb4ff88e0c099462139ee049002b",
        41: "b4ee6fdc37e16c358827dbd00d0f54cbe5ac563f7624bb1bfe2bca8c2ae2fb1a",
        161: "f403e470adc2ca367c4777f14082d0aa6994ed89da245be670589e509bdc7565",
        11: "9705a4f201522d49dbcbefaf64d566fbe466eb6f82214fdb9a555c9068a4ef96",
        172: "cfc3b03732699c3851ac560568d1375e48a9329aa66f12b9844c12b09bc70e7b",
    }
    if sequences and content_digest(sequences) != rosters.get(len(sequences)):
        raise ValueError("Changed platform sequence roster")
    stops = {key: row for key, row in records.items() if "liftLanding" in row}
    if stops and content_digest(stops) != "db3fffa720021aaaaba7f230edbdeb5e5c5b725b1b5055d2c2ca22aeb34f792f":
        raise ValueError("Changed lift stop survey")
    battles = {key: row for key, row in records.items() if "battlePassage" in row}
    if battles and content_digest(battles) != "606f9338b47de23d87a3382a1842e20dc5c32a5474d73118a93cc42cdc9432d2":
        raise ValueError("Changed battle passage roster")
    wells = {key: row for key, row in records.items() if "wellDoor" in row}
    if wells and content_digest(wells) != "6fff6a7dd0f98cbd29d81cf15add669439ff8bb1292516aba66a5eca9d79654d":
        raise ValueError("Changed well survey")
    side_paths = {key: row for key, row in records.items() if "heroGate" in row}
    if side_paths and content_digest(side_paths) != "1febbd1ac86a8ad249d15b5beb2c0075bbb1c4e9e5e29828bbac9901e4603766":
        raise ValueError("Changed hero gate pickup roster")
    grotto = {key: row for key, row in records.items()
              if "caveCrossings" in row and row["origin"] == _GROTTO}
    if grotto and content_digest(grotto) != "7d7209c9100a33b706abea14cb9bfdbc57d080268e44233ffd45e409ac8c3aca":
        raise ValueError("Changed grotto pickup roster")
    openings = {key: row for key, row in records.items() if "openingSide" in row}
    if openings and content_digest(openings) not in {
        "fe237fd5e95064654d832fe18c5923727d105ab2b597e1d4876e9241d9e84779",
        "4cd181d724f1ef997446a36fef1052822f5c0fee2d918aea82a32e763c37280a",
    }:
        raise ValueError("Changed pickup roster through opening side")
    shared = {key: row for key, row in records.items() if "passagePrefix" in row}
    if shared and content_digest(shared) != "69dd4bc64f83d05d92cefd74f8ecfd969f94b4939fb3344b194224d52849859d":
        raise ValueError("Changed pickup roster on shared passages")
    walks = {key: row for key, row in records.items()
             if any("sceneWalk" in entry for entry in row.get("groundEvents", ()))}
    stairs = {key: walks.pop(key) for key in list(walks)
              if any(event["action"] == _FIRST_STAIR for event in walks[key]["groundEvents"])}
    if stairs and content_digest(stairs) != "2018a846c57737e58c25a067ac6b8bb5dd2154e8189250afe964610b2712273d":
        raise ValueError("Changed Belurat stair descent")
    if walks and content_digest(walks) not in {
        "ca1e9f289abb490cbc7ab1ef06e12764c986ee22774a0c0908db5b53553ec5e7",
        "37b13abe2e48df8251c5b4c92a0cc2915fdad46fafd280dce95d5b1c1e2cacb4",
    }:
        raise ValueError("Changed measured stone walks")
    snow = {key: row for key, row in records.items() if "snowLeap" in row.get("stepDetour", {})}
    if snow and content_digest(snow) != "6a6bcd7a4dc1a52aa34fceea74ccafddbf0e489e47ab302fbd48f0ffe72be3a8":
        raise ValueError("Changed snowfield detour roster")
    seams = {key: row for key, row in records.items() if "boundary" in row.get("stepDetour", {})}
    if seams and content_digest(seams) != "7ad6090a232b8000e4c8825dad8addd179bea8eb25da8bb48770d8b56557f053":
        raise ValueError("Changed seam detour roster")
    sluices = {key: row for key, row in records.items() if "sluice" in row.get("stepDetour", {})}
    if sluices and content_digest(sluices) != "d8468dbbc3d27b0941f72fbca3ea7292426dd6e6dd1dff10a32c43fd2db9e705":
        raise ValueError("Changed Starfall sluice roster")
    drops = {key: row for key, row in records.items() if "oneWayDrop" in row.get("stepDetour", {})}
    expected_drops = ("a68845f3d28749a06c266caa532f1991f5c3e80642c53d0ef02229256868c945" if seams else
                      "60a8e59009650e0a8c07910361c01c4c9fd9381669281a5473436e2df763b5bd")
    if drops and content_digest(drops) != expected_drops:
        raise ValueError("Changed one-way drop roster")
    ramparts = {}
    stormhill = {}
    for key, row in records.items():
        if "pairedSteps" in row.get("stepDetour", {}):
            paths = stormhill if row.get("origin") == "grace_limgrave_stormhill_warmasters_shack" else ramparts
            paths[key] = row
    if stormhill and content_digest(stormhill) != "9465b06d9a21aec4759281dc344f624142cef7e91d0f98581f9f31ff02036ed4":
        raise ValueError("Changed Stormhill pickup roster")
    if ramparts and content_digest(ramparts) != "96e3d7e99c0af08211b12041009aac7c32684e8b0aa7236b23f16a2d2546fcf7":
        raise ValueError("Changed Rampartside Path pickup roster")
    selected = defaultdict(dict)
    for source in catalog["sources"]:
        for site in source["sites"]:
            access = site["access"]
            key = access["routeId"]
            if key not in records and key not in stationary:
                continue
            corridor = "corridor" in records.get(key, {})
            if site["siteId"] in selected[key] or access["level"] != ("walk" if corridor else "recorded"):
                raise ValueError(f"Ambiguous pickup: {key}")
            if (corridor or key in grotto or records.get(key, {}).keys() & {"branch", "stepDetour", "returnSeam", "returnCoast", "liftLanding", "stairDescent", "measuredFloor", "arcade"}) and access["meters"] != records[key]["priorMeters"]:
                raise ValueError(f"Pickup distance changed: {key}")
            selected[key][site["siteId"]] = (source["sourceId"], access)

    bookmarks = defaultdict(dict)
    for name, entry in featured["guides"].items():
        bookmarks[entry["routeId"]][name] = entry
    for key, row in (records | stationary).items():
        sites = selected[key]
        bindings = {site: source for site, (source, _) in sites.items()}
        if not sites or bindings != row["sites"] or not key.startswith("walk-"):
            raise ValueError(f"Pickup binding changed: {key}")
        # Only a corridor replacement may keep a bookmark, with its original site and return.
        # 只有同层改道可保留旧书签，且取物地点和返程方式必须与原登记一致。
        fixed = bookmarks.get(key, {})
        if "corridor" in row:
            if (content_digest(fixed) != row["corridor"]["bookmarks"]
                    or any("return" in entry or entry["origin"] != row["origin"]
                           or bindings.get(entry["siteId"]) != entry["sourceId"] for entry in fixed.values())):
                raise ValueError(f"Featured pickup binding changed: {key}")
        elif fixed:
            raise ValueError(f"Featured pickup binding changed: {key}")
        for _, access in sites.values():
            if "groundApproach" in row or "moatBranch" in row:
                if (access["origin"] != row["priorOrigin"] or access["meters"] != row["priorMeters"]
                        or "survey" not in row):
                    raise ValueError(f"Pickup departure changed: {key}")
                access["origin"] = row["origin"]
            if access["origin"] != row["origin"]:
                raise ValueError(f"Pickup origin changed: {key}")
            if key in stationary:
                # Correct the displayed cost without authorizing a walking connection.
                # 仅更正目录里程，保留原来的地点登记等级。
                if access["meters"] != row["meters"] + len(row["stops"]):
                    raise ValueError(f"Pickup distance changed: {key}")
                access["meters"] = row["meters"]
            else:
                access.update(level="walk", meters=row["guide"]["length"])


def project_departure(projected, route, arrival, proof):
    """Use a reviewed arrival on the same face as the pickup's first footstep.
    取物路线与来路在同一块地面相接时，沿用核准的落脚点。
    """
    incoming = arrival["trace"]
    landing, start = incoming["parts"][-1], route["parts"][0]
    end, origin = landing["points"][-1], start["points"][0]
    if (arrival["destination"] != route["origin"]
            or incoming["receipt"]["endMap"] != route["receipt"]["map"]
            or incoming["receipt"]["end"] != route["receipt"]["start"]
            or landing["faces"][-1] != start["faces"][0]
            or landing["trace"][-1] != end or len(start["points"]) < 2
            or start["trace"][:2] != start["points"][:2]
            or proof["parts"][0]["anchors"][0] is not None
            or not 0 < dist(end, origin) <= 0.30 or abs(end[1] - origin[1]) > 0.10):
        raise ValueError(f"Unverified pickup departure: {route['id']}")

    # Keep the source trace intact for proof verification and later surveys.
    # 原始轨迹留给凭据校验和后续复测，玩家地图单独使用对齐后的起点。
    first = projected["parts"][0]
    aligned = {**first, "points": [end, *first["points"][1:]]}
    if walk_meters([aligned]) != walk_meters([first]):
        raise ValueError(f"Departure changes pickup distance: {route['id']}")
    projected["parts"][0] = aligned


def project_stops(route, stamp, row):
    """Replace only the landing cue. Its second anchor starts the next action.
    只修订落脚提示，保留第二个标记上的下一步动作。
    """
    key, parts, guide = route["id"], route["parts"], route["guide"]
    if (set(row) != {"original", "origin", "sites", "meters", "stops"}
            or row["original"] != stamp or row["origin"] != route["origin"]):
        raise ValueError(f"Stationary pickup source changed: {key}")
    # Even a short step can round to zero. Compare the exact unrounded points.
    # 走出一小步的里程取整后也可能是零，因此必须核对原始坐标。
    stops = row["stops"]
    fixed = {str(i) for i, part in enumerate(parts)
             if len(part["points"]) == 2 and part["points"][0] == part["points"][1]}
    if (not fixed or not isinstance(stops, dict) or stops.keys() != fixed
            or type(row["meters"]) is not int or row["meters"] != walk_meters(parts)
            or guide["length"] != row["meters"] + len(fixed)):
        raise ValueError(f"Stationary pickup distance changed: {key}")
    steps = guide["steps"].copy()
    for span, words in stops.items():
        indices = [i for i, step in enumerate(steps) if step[0] == int(span)]
        if (len(indices) != 2 or indices[1] != indices[0] + 1
                or [steps[i][1] for i in indices] != [0, 1] or len(steps[indices[0]]) != 7):
            raise ValueError(f"Stationary pickup anchors changed: {key}")
        if words is not None:
            if (not isinstance(words, list) or len(words) != 4
                    or not all(isinstance(s, str) and s.strip() for s in words)):
                raise ValueError(f"Invalid landing cue: {key}")
            steps[indices[0]] = steps[indices[0]][:3] + words
    route["guide"] = {**guide, "length": row["meters"], "steps": steps}


def apply_pickup(route, stamp, proofs, row):
    """Validate the archived bytes before changing any point or junction.
    先核对归档原件，再更新受审路线的站位和岔口。
    """
    key = route["id"]
    check_connection(proofs[key], stamp, route)
    prior = row.get("priorOrigin", row["origin"])
    if stamp != row["original"] or route["origin"] != prior:
        raise ValueError(f"Pickup source changed: {key}")

    if "groundApproach" in row:
        proof = rebuild_approach(route, row, proofs[key])
    elif "moatBranch" in row:
        proof = rebuild_moat(route, row, proofs[key])
    else:
        rebuild = _return_step if "returnStep" in row else _rebuild
        proof = rebuild(route, row, proofs[key])
    guide = row["guide"]
    steps = guide["steps"]
    if (not steps or len(guide["labels"]) != len(steps)
            or [step[0] for step in steps if step[-1] == "衔接"] != list(range(len(proof["links"])))):
        raise ValueError(f"Missing pickup guidance: {key}")
    route["guide"] = guide
    # Both proofs travel through the ordinary writer. Only reviewed ground transitions may be used.
    # 原有和重建的接续凭据都交给分包程序复验。步行只接入已经核实的地面衔接。
    for gap, link in zip(route["receipt"].get("gaps", ()), proof["links"], strict=True):
        kind = gap["reason"]
        if "moatBranch" in row:
            allowed = kind == "map_edge" and link["reverse"] and "subedge" in gap and gap["frameRow"] == 219
        elif "measuredFloor" in row:
            allowed = kind == "stone_steps" and not link["reverse"] and not proof["canDepart"]
        elif "arenaExit" in row:
            allowed = kind == "encounter_gate" and link["reverse"] == ("returnArena" in row)
        elif "battlePassage" in row:
            allowed = kind in {"encounter_gate", "switch_door"} and link["reverse"]
        elif "heroGate" in row:
            allowed = kind in {"stone_steps", "switch_door"} and not link["reverse"]
        elif "wellDoor" in row:
            allowed = kind in {"ladder", "switch_door"} and link["reverse"]
        elif "openingSide" in row:
            allowed = kind == "switch_door" and link["reverse"] == ("openedExit" in row)
        elif "passagePrefix" in row:
            allowed = kind in {"native_transfer", "stone_steps"}
        elif "branch" in row:
            allowed = kind in {"native_transfer", "stone_steps", "ladder", "switch_door"} and not link["reverse"]
        elif "stepDetour" in row:
            allowed = ((kind == "map_edge" and row["stepDetour"].get("boundary") is True and link["reverse"])
                       or (kind == "ladder" and "sluice" in row["stepDetour"] and not link["reverse"])
                       or (kind == "stone_steps" and link["reverse"] == ("returnLeap" in gap or "returnSlope" in gap))
                       or (kind == "native_transfer" and gap["transition"]["flags"] == [20, 20 if link["reverse"] else 52]))
        elif "caveCrossings" in row:
            allowed = kind in {"native_transfer", "stone_steps"} and not link["reverse"]
        elif "liftEvents" in row:
            allowed = (kind in {"paired_lift", "event_lift", "ladder", "map_edge"}
                       or (kind == "switch_door" and row.get("platformSequence") == _HERO_RIDE and not link["reverse"])
                       or (kind in {"stone_steps", "native_transfer"} and "platformSequence" in row and not link["reverse"]))
        elif "groundEvents" in row:
            allowed = kind in {"native_transfer", "stone_steps", "ladder"} or (
                kind == "map_edge" and (not link["reverse"] or
                    [event["kind"] for event in row["groundEvents"]] == ["map_edge", "native_transfer"]))
        elif "returnLeaps" in row:
            allowed = kind in {"native_transfer", "stone_steps"} and link["reverse"] and "returnLeap" in gap
        elif kind == "stone_steps" and "surveyedLeap" in row:
            allowed = "stoneSurvey" in row["surveyedLeap"] and not link["reverse"]
        elif kind == "ladder":
            allowed = (("ladder" in row or "ladderEvents" in row)
                       and link["reverse"] == ("returnClimb" in gap)
                       and guide["length"] == walk_meters(route["parts"]))
        elif "returnStep" in row:
            allowed = kind == "native_transfer" and link["reverse"] and gap["transition"]["flags"] == [20, 20]
        elif kind == "map_edge":
            allowed = (link["reverse"] or "alignedSeam" in row) and dist(gap["end"], gap["start"]) < .10
        else:
            allowed = kind == "native_transfer" and gap.get("forwardOnly") is True and not link["reverse"]
        if not allowed or not link["forward"]:
            raise ValueError(f"Invalid pickup transfer: {key}")
    reviewed = {**proof, "digest": content_digest(route)}
    check_connection(reviewed, reviewed["digest"], route)
    proofs[key] = reviewed
