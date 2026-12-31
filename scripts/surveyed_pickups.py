"""Admit reviewed pickup walks without changing the frozen acquisition catalog.
在保留原始取物目录的前提下，登记已经复核的步行路线。
"""

from collections import defaultdict
from itertools import pairwise
from math import dist
import re

from evidence.lifts import validate_ride
from scripts.connection_proofs import check_connection, transfer, walk_meters
from scripts.snapshot_reader import content_digest


def _check_stance(old, new, retained, key, *, landing):
    """Check the ground up to the ladder and return the change in face count.
    核对梯子旁的地面，返回地形面数量的变化。
    """
    trace, points = new["trace"], new["points"]
    cursor = iter(trace)
    if (len(points) < 2 or len(trace) != len(new["faces"]) + 1
            or trace[0] != points[0] or trace[-1] != points[-1]
            or not all(point in cursor for point in points)):
        raise ValueError(f"Inconsistent ladder trace: {key}")

    before, after = len(old["faces"]), len(new["faces"])
    delta = after - before
    span = slice(-retained, None) if landing else slice(retained)
    if (retained < 1 or retained > min(before, after) or max(before, after) - retained > 3
            or old["faces"][span] != new["faces"][span] or old["trace"][span] != trace[span]
            or new["joins"] != [j + (delta if landing else 0) for j in old["joins"]]):
        raise ValueError(f"Changed ground beyond ladder: {key}")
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
            or len(faces) != 2 or not _on_walkable_face(faces[0], [a, start])
            or not _on_walkable_face(faces[1], [end, b])):
        raise ValueError(f"Unverified drop approaches: {key}")
    return [{"kind": "native_transfer", "reverse": False, "action": content_digest(gap),
             "faceBase": offset, "faces": faces}]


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


def _surveyed_stances(route, index, gap, event):
    """Bind the two projected stances to the recorded short step and its cue.
    核对短跨步两侧的投影站位、原始衔接和对应指引。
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
            or not 0.1 < dist(t["depart"], t["arrival"]) <= 2.5
            or len(cues) != 1 or cues[0][1] != len(upper["points"]) - 1 or cues[0][4] != gap["detail"]
            or abs(gap["distance"] - dist(a, b)) >= 0.01
            or abs(gap["height"] - (b[1] - a[1])) >= 0.01
            or abs(gap["horizontal"] - dist(a[::2], b[::2])) >= 0.01
            or len(faces) != 2 or not _projected_stance(faces[0], a) or not _projected_stance(faces[1], b)):
        raise ValueError(f"Unverified projected step: {route['id']}")
    return {"faces": faces, "faceBase": offset}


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
    if (surveyed and len(gaps) == 1 and gaps[0]["reason"] == "native_transfer"
            and not proof["links"][0]["reverse"]):
        return _surveyed_drop(route, proof["links"][0], surveyed)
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
            if dist(a, b) > 2.5 or dist(a, t["depart"]) > 0.65 or dist(b, t["arrival"]) > 0.65:
                if gap.get("surfaceCheck"):
                    raise ValueError(f"Unverified projected approach: {key}")
                if len(gaps) != 1 or len(surveyed) != 1 or not surveyed[0].get("faces"):
                    raise ValueError(f"Unverified two-way step: {key}")
                _approach(route, gap, surveyed[0]["faces"])
                event["faces"] = surveyed[0]["faces"]
        elif kind == "ladder" and not link["reverse"]:
            _ladder_event(gap, key)
        elif kind == "stone_steps" and not link["reverse"]:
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


def _check_lifts(route, proof, row):
    """Keep the original proof and only use its signed direction, even for a callable lift.
    即使两层都能召回平台，取物轨迹也只沿原凭据核准的方向通行。
    """
    key = route["id"]
    receipt = route["receipt"]
    steps = [s for s in route["guide"]["steps"] if s[-1] == "衔接"]
    if (row["guide"] != route["guide"] or row["guide"]["length"] != walk_meters(route["parts"])
            or not proof["canDepart"] or not all(p["reverse"] for p in proof["parts"])
            or any(receipt.get(k) for k in ("crossMap", "locks", "walls", "portcullis"))):
        raise ValueError(f"Unverified lift walk: {key}")
    for i, (gap, link, cue, record) in enumerate(zip(
            receipt["gaps"], proof["links"], steps, row["liftEvents"], strict=True)):
        if (link["kind"] != gap["reason"] or not link["forward"] or link["reverse"]
                or cue[:2] != [i, len(route["parts"][i]["points"]) - 1] or "升降机" not in cue[3]):
            raise ValueError(f"Invalid lift direction: {key}")
        validate_ride(receipt["map"], gap, record)


def _rebuild(route, row, original):
    key = route["id"]
    surveys = ("liftEvents", "groundEvents", "landing", "ladder", "ladderEvents", "descent", "corridor")
    if sum(name in row for name in surveys) > 1:
        raise ValueError(f"Conflicting pickup surveys: {key}")
    if "corridor" in row:
        return _corridor(route, row, original)
    parts = route["parts"]
    gaps = route["receipt"]["gaps"]
    if (route.get("returnParts") or route.get("retrace") or route["receipt"].get("approachOnly")
            or not gaps or len(gaps) + 1 != len(parts)):
        raise ValueError(f"Unexpected pickup structure: {key}")
    if "liftEvents" in row:
        _check_lifts(route, original, row)
        return original
    if "groundEvents" in row:
        if (row["guide"] != route["guide"] or row["guide"]["length"] != walk_meters(parts)
                or row["groundEvents"] != _ground_events(route, original, row["groundEvents"])):
            raise ValueError(f"Changed ground evidence: {key}")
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
        return original
    if "ladder" in row:
        return _ladder_descent(route, row["ladder"])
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
            if corridor and access["meters"] != records[key]["priorMeters"]:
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
    if stamp != row["original"] or route["origin"] != row["origin"]:
        raise ValueError(f"Pickup source changed: {key}")

    proof = _rebuild(route, row, proofs[key])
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
        if "liftEvents" in row:
            allowed = kind in {"paired_lift", "event_lift"} and not link["reverse"]
        elif "groundEvents" in row:
            allowed = kind in {"native_transfer", "stone_steps", "ladder"} or (kind == "map_edge" and not link["reverse"])
        elif kind == "ladder":
            allowed = (("ladder" in row or "ladderEvents" in row) and not link["reverse"]
                       and guide["length"] == walk_meters(route["parts"]))
        elif kind == "map_edge":
            allowed = link["reverse"] and dist(gap["end"], gap["start"]) < .10
        else:
            allowed = kind == "native_transfer" and gap.get("forwardOnly") is True and not link["reverse"]
        if not allowed or not link["forward"]:
            raise ValueError(f"Invalid pickup transfer: {key}")
    reviewed = {**proof, "digest": content_digest(route)}
    check_connection(reviewed, reviewed["digest"], route)
    proofs[key] = reviewed
