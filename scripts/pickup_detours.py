"""Check every approach and landing after the crossing point changes.
逐段核对改道后的地面轨迹、跨步和单向落点。
"""
from itertools import pairwise
from math import dist

from scripts.connection_proofs import space, transfer, walk_meters, walk_relief
from scripts.pickup_approvals import (
    ADJOINING_CROSSINGS as _ADJOINING_CROSSINGS,
    LEDGE_JUMPS as _LEDGE_JUMPS,
    LOW_CROSSINGS as _LOW_CROSSINGS,
    PAIRED_JUMPS as _PAIRED_JUMPS,
    RETURN_BYPASSES as _RETURN_BYPASSES,
    SURVEYED_DESCENTS as _SURVEYED_DESCENTS,
)
from scripts.snapshot_reader import content_digest


def _ledge_jump(route, prior, steps, detour, row, check_stone):
    key = route["id"]
    seal = content_digest([key, row["original"], row["guide"], detour])
    paired = seal in _PAIRED_JUMPS
    descent = seal in _SURVEYED_DESCENTS
    if ((not paired and not descent and seal not in _LEDGE_JUMPS) or len(prior) != 1 or len(steps) != 1
            or detour.get("adjoining") != {} or len(detour["surveys"]) != 1
            or prior[0]["transition"]["flags"] != [20, 20 if paired or descent else 52]
            or ("returnLeap" in steps[0]) != paired):
        raise ValueError(f"Unreviewed ledge approach: {key}")
    old = prior[0]["transition"]
    gap = steps[0]
    stone = gap["stones"]
    if (gap["reason"] != "stone_steps" or gap.get("landmarks") or stone["kind"] != "leap"
            or stone["map"] != old["map"] or route["sources"].get(old["map"] + ".json.gz") != old["digest"]
            or len(stone["legs"]) != 1 or (not paired and stone["legs"][0]["rise"] >= 0)):
        raise ValueError(f"Wrong ledge or direction: {key}")
    # The signed stone survey binds the contact meshes and both ends of the jump.
    # 岩台测量凭据绑定碰撞面、起跳点和落点。
    check_stone(route, 0, gap, detour["surveys"][0])
    a, b = route["parts"]
    link = transfer(gap, a["points"][-1], b["points"][0])
    if paired and not (0 < link["rise"] <= 1 and 2.5 < dist(gap["end"][::2], gap["start"][::2]) <= 3):
        raise ValueError(f"Invalid uphill approach: {key}")
    if not link["forward"] or link["reverse"] != paired:
        raise ValueError(f"Invalid ledge return: {key}")
    return [link], descent


def _return_bypass(route, row, prior, steps):
    key = route["id"]
    if key not in _RETURN_BYPASSES or content_digest([key, row]) != _RETURN_BYPASSES[key]:
        return False
    old, = prior
    new, = steps
    if "returnSlope" in new:
        # The alternate route follows the cave. The cliff is still a one-way drop.
        # 绕行走洞底缓坡，原来的断崖仍然只能向下跳。
        edge, stones = old["transition"], new["stones"]
        if (edge["flags"] != [20, 52] or (edge["edge"], edge["opposite"]) != (57649, 57320)
                or stones["kind"] != "seam" or stones["map"] != edge["map"]
                or route["sources"].get(edge["map"] + ".json.gz") != edge["digest"]
                or row["stepDetour"]["adjoining"]):
            raise ValueError(f"Invalid cave bypass: {key}")
        return True
    a, b = old["transition"], new["transition"]
    if (a["flags"] != [20, 52] or b["flags"] != [20, 20]
            or (a["map"], a["digest"]) != (b["map"], b["digest"])
            or route["sources"].get(b["map"] + ".json.gz") != b["digest"]
            or (a["edge"], a["opposite"]) != (23072, 22252)
            or (b["edge"], b["opposite"]) != (21852, 21855)
            or (b["fromFace"], b["toFace"]) != (3986, 5632) or row["stepDetour"]["adjoining"]):
        raise ValueError(f"Invalid return bypass: {key}")
    return True


def _verified_sources(route, row, prior, steps):
    """Allow neighbouring outdoor tiles only for paths signed with their complete ground evidence.
    仅允许已登记完整地形凭据的路线经过相邻室外地块。
    """
    detour = row["stepDetour"]
    seal = content_digest([route["id"], row["original"], row["guide"], detour])
    tiles = {g["transition"]["map"] for g in prior + steps}
    sources = route["sources"]
    if "adjoining" not in detour:
        if len(tiles) != 1 or seal not in _LOW_CROSSINGS:
            raise ValueError(f"Unregistered low crossing: {route['id']}")
        return sources

    extra = detour["adjoining"]
    if seal not in _ADJOINING_CROSSINGS or extra.keys() & sources.keys():
        raise ValueError(f"Unregistered neighbouring tile: {route['id']}")
    # Every new tile is on the same outdoor grid. A dungeon path may only use its original scene.
    # 新地块必须属于同一室外网格。地下城路径只能使用原场景。
    if len(tiles) > 1 or extra:
        origin = prior[0]["transition"]["map"]
        if (origin[:3] not in ("m60", "m61") or any(
                name[:3] != origin[:3] or name[9:12] != origin[9:12]
                for name in tiles | extra.keys())):
            raise ValueError(f"Crossing leaves its map: {route['id']}")
    # An added source must occur along a real seam, next to its original tile.
    # 新增地块必须在步行轨迹中与相邻的原地块交接。
    for tile in extra:
        def connected(left, right):
            start, end = left[0], right[0]
            return (start[1:9] == tile[1:9] and any(end[1:9] == key[1:9] for key in sources)
                    and max(abs(int(start[i:i + 2]) - int(end[i:i + 2])) for i in (4, 7)) == 1)
        if not any(connected(a, b) or connected(b, a)
                   for part in detour["parts"] for a, b in pairwise(part["faces"])):
            raise ValueError(f"Unverified neighbouring seam: {route['id']}")
    known = sources | extra
    if any(known.get(g["transition"]["map"] + ".json.gz") != g["transition"]["digest"] for g in prior + steps):
        raise ValueError(f"Changed detour mesh: {route['id']}")
    return known


def _measured_crossing(route, index, gap, survey, check_stances):
    """Check a projected drop or a short two-way step on its registered faces.
    在登记的地形面上复验单向下落或双向短跨步。
    """
    t = gap["transition"]
    a, b = gap["end"], gap["start"]
    start, end = t["depart"], t["arrival"]
    left, right = route["parts"][index:index + 2]
    link = transfer(gap, left["points"][-1], right["points"][0])
    if (gap["reason"] != "native_transfer" or not link["forward"] or gap.get("landmarks")
            or gap.get("surfaceCheck") is not True or t["edge"] == t["opposite"]
            or any(k in gap for k in ("mechanism", "frameOffset", "forwardOnly", "ladder", "stones"))
            or max(dist(a, start), dist(b, end)) > .06):
        raise ValueError(f"Unverified crossing: {route['id']}")
    if link["reverse"]:
        if (t["flags"] != [20, 20] or abs(a[1] - b[1]) > 1 or abs(start[1] - end[1]) > 1
                or dist(a, b) > 2.5 or not 0.1 < dist(start, end) <= 2.5):
            raise ValueError(f"Unverified short step: {route['id']}")
    else:
        if (t["flags"] != [20, 52] or "单向" not in gap["detail"]
                or any(not .4 <= x[1] - y[1] <= 4.5 or dist(x[::2], y[::2]) > 2
                       for x, y in ((a, b), (start, end)))):
            raise ValueError(f"Unverified low drop: {route['id']}")
    check_stances(route, index, gap, survey)
    return link


def rebuild_detour(route, row, original, check_stances, check_stone):
    """Rebuild a path through lower ledges without opening an original one-way return.
    经较低的岩沿重建步行路径，保留原有单向限制。
    """
    key, detour = route["id"], row["stepDetour"]
    receipt = route["receipt"]
    prior = receipt["gaps"]
    steps, parts = detour["steps"], detour["parts"]
    jump = any(g["reason"] == "stone_steps" for g in steps)
    if (not original["canDepart"] or not all(link["forward"] for link in original["links"])
            or not all(p["reverse"] for p in original["parts"]) or not prior or not steps
            or len(steps) + 1 != len(parts) or len(parts) != len(detour["anchors"])
            or any(g["reason"] != "native_transfer" for g in (prior if jump else prior + steps))
            or any(receipt.get(k) for k in ("trigger", "walls", "locks", "portcullis", "crossMap", "approachOnly"))
            or route["guide"]["length"] != row["priorMeters"] or route.get("fieldVerified")
            or route.get("returnParts") or route.get("retrace")):
        raise ValueError(f"Unregistered low crossing: {key}")

    bypass = _return_bypass(route, row, prior, steps)
    sources = route["sources"] if jump or bypass else _verified_sources(route, row, prior, steps)
    floors = []
    for part, anchors in zip(parts, detour["anchors"], strict=True):
        points, faces, trace = part["points"], part["faces"], part["trace"]
        cursor = iter(trace)
        joins = [j for j, (a, b) in enumerate(pairwise(faces)) if a[0] != b[0]]
        if (part.keys() != route["parts"][0].keys() or len(points) < 2 or not faces
                or len(trace) != len(faces) + 1 or len(anchors) != len(points) or joins != part["joins"]
                or points[0] != trace[0] or points[-1] != trace[-1] or not all(p in cursor for p in points)):
            raise ValueError(f"Broken approach to low crossing: {key}")
        floors.append({"anchors": anchors, "floor": space(faces[0][0]), "reverse": True})
    for end in (0, -1):
        if (any(parts[end][name][end] != route["parts"][end][name][end] for name in ("faces", "points"))
                or floors[end]["anchors"][end] != original["parts"][end]["anchors"][end]):
            raise ValueError(f"Changed detour endpoint: {key}")

    amended = dict(receipt, gaps=steps, count=sum(len(p["faces"]) for p in parts),
                   joins=sum(len(p["joins"]) for p in parts))
    revised = dict(route, receipt=amended, guide=row["guide"], parts=parts, sources=sources)
    narrowed = False
    if jump and bypass:
        gap, = steps
        survey, = detour["surveys"]
        check_stone(revised, 0, gap, survey)
        links = [transfer(gap, parts[0]["points"][-1], parts[1]["points"][0])]
    elif jump:
        links, narrowed = _ledge_jump(revised, prior, steps, detour, row, check_stone)
    else:
        links = [_measured_crossing(revised, i, gap, survey, check_stances)
                 for i, (gap, survey) in enumerate(zip(steps, detour["surveys"], strict=True))]
    was_reversible = all(link["reverse"] for link in original["links"])
    if ((narrowed and not was_reversible) or (bypass and was_reversible)
            or all(link["reverse"] for link in links) != (bypass or (was_reversible and not narrowed))
            or row["guide"]["length"] != walk_meters(parts) or row["guide"]["relief"] != walk_relief(parts, links)):
        raise ValueError(f"Invalid low crossing length or direction: {key}")

    route.update(receipt=amended, parts=parts, sources=sources)
    route.pop("terrain", None)
    route.pop("contours", None)
    return dict(original, parts=floors, links=links)
