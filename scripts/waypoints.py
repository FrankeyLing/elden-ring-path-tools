"""Bind directions and surveyed crossings to the published map.
把沿途指引和实测换段路线绑定到发布地图。
"""

from math import dist, isfinite
from pathlib import Path

from scripts.connection_proofs import check_connection, crossing_floor, transfer, walk_meters
from scripts.map_calibration import area_grid_calibration, route_frame
from scripts.snapshot_reader import content_digest, read_manifest, within


# Only the approval digest belongs in the tools package. The source edge list stays private.
# 工具包只登记核验文件的摘要，原始连接清单留在私有资料仓。
REVIEW_DIGEST = "cbe29d56534a4f076399ac0853302c43f5b52294eead6144cdd9e0896249d830"
WALK_TAGS = {
    "walk", "cross_checked", "backtrack", "branch", "one_way", "vertical", "hazard", "optional",
    "surface", "underground", "lakebed", "rooftop", "legacy", "legacy_entrance", "entrance",
    "bridge", "junction", "landmark", "vertical_region", "boss_approach",
}


def direction_endpoint(key, graces, placements, measured, requirements):
    if key not in graces:
        return False
    if graces[key][3]:
        return True
    # Registration runs before projection. A narrative alone cannot introduce a new map pin.
    # 文字走法先于地点投影登记。新地点必须另有经过核验的实测路段。
    place = placements.get(key)
    return bool(place and place.get("point") and key in measured and requirements
                and place.get("epoch") == "royal_capital_pre_maliketh" and not place.get("requiresFlag"))


def reviewed_waypoints(folder: Path, pointer: dict, graph: dict, registries: dict) -> tuple[dict, list, dict | None, list]:
    review = read_manifest(within(folder, "waypoint-review.json"))
    if (review.get("schema") != "waypoint-review@2" or review.get("snapshotId") != pointer["snapshotId"]
            or review.get("rulesVersion") != pointer["rulesVersion"]
            or review.get("graph") != pointer["files"]["data/v1/graph-v1.json"]["sha256"]
            or content_digest(review) != REVIEW_DIGEST):
        raise ValueError("Waypoint review does not match the approved generation")

    names = review["nodes"]
    graces = registries["player-guide"]["graces"]
    search = registries["player-search"]
    source_ids = {row["id"] for row in graph["sourceEvidence"]}
    nodes = {row["id"]: row for row in graph["nodes"]}
    edges = {row["id"]: row for row in graph["edges"]}
    if len(edges) != len(graph["edges"]) or len(nodes) != len(graph["nodes"]):
        raise ValueError("Duplicate waypoint evidence identifier")
    indexed = {(a, b) for a, b, requires in search["edges"] if requires == []}

    def verified(row):
        citations = set(row["sourceEvidence"])
        return row["verificationState"] == "online_cross_checked" and len(citations) >= 2 and citations <= source_ids

    def layer(key):
        node = nodes[key]
        if not verified(node) or node.get("isCatalog"):
            raise ValueError(f"Unverified waypoint: {key}")
        if node["kind"] == "grace":
            position = graces[key][3]
            if not position or position[0] not in {"M00", "M01", "M10"} or key in names:
                raise ValueError(f"Missing or shadowed grace: {key}")
            return position[0]
        # Unannotated landmarks are limited to a single surface.
        # 只有地名的参考段限于同一地表。
        if (node["kind"] not in {"entrance", "landmark"} or node["layer"] != "surface"
                or key not in names or key not in search["labels"] or key in graces):
            raise ValueError(f"Unknown waypoint landmark: {key}")
        return "M10" if node["worldEpoch"] == "shadow_realm" else "M00"

    pairs = set()
    for key in review["edges"]:
        edge = edges[key]
        a, b = edge["from"], edge["to"]
        tags = set(edge["tags"])
        if (not verified(edge) or edge["requires"] != [] or edge["direction"] not in {"forward", "backtrack"}
                or not {"walk", "cross_checked"} <= tags <= WALK_TAGS
                or (a, b) not in indexed or a == b or layer(a) != layer(b)):
            raise ValueError(f"Unsupported waypoint passage: {key}")
        pairs.add((a, b))
    if (not pairs or len(pairs) != len(review["edges"])
            or {key for pair in pairs for key in pair if key not in graces} != names.keys()):
        raise ValueError("Inconsistent waypoint inventory")
    # Directions without measured geometry belong in the itinerary, never in the distance table.
    # 没有实测轨迹的指引可以进入行程，但不计入距离表。
    directions = []
    seen = set()
    extra = review["landmarks"]
    placements = review.get("placements", {}).get("placements", {})
    measured = {k for row in review["traces"] for k in (row["trace"]["origin"], row["destination"])}
    if names.keys() & extra.keys() or extra.keys() & graces.keys():
        raise ValueError("Duplicate landmark")
    for row in review["directions"]:
        a, b = row["from"], row["to"]
        if (a == b or (a, b) in seen or not isinstance(row["directions"], str) or not row["directions"].strip()
                or not isinstance(row["sources"], list) or len(set(row["sources"])) < 2
                or not isinstance(row["requires"], list) or not all(isinstance(s, str) and s.strip() for s in row["requires"])
                or any(k not in names and k not in extra and not direction_endpoint(
                    k, graces, placements, measured, row["requires"]) for k in (a, b))):
            raise ValueError(f"Invalid directions: {a} to {b}")
        seen.add((a, b))
        entry = [a, b, row["directions"], row["requires"]]
        if "trails" in row:
            entry.append(row["trails"])
        directions.append(entry)
    book = {"nodes": {**names, **extra}, "edges": sorted(pairs), "directions": directions}
    return book, review["traces"], review.get("placements"), review.get("approaches", [])


def check_landing(graces, frames, pos, tile, grace):
    frame = route_frame(frames, tile)
    x, y = frame["point"]
    panel, u, v = graces[grace][3]
    if panel != frame["layer"] or dist((u, v), (x + pos[0], y - pos[2])) > .3:
        raise ValueError(f"Incorrect landing at {grace}")


def check_grid_approach(record, frames):
    """Check the tile boundary of a reviewed, continuous outdoor path.
    核对已经实测的连续户外路径经过的地块边界。
    """
    trace, proof = record["trace"], record["proof"]
    part, = trace["parts"]
    receipt = trace["receipt"]
    first, last = receipt["map"], receipt["endMap"]
    start, end = area_grid_calibration(first), area_grid_calibration(last)
    if (not start or not end or first[-2:] != last[-2:] or start["master"] != end["master"]
            or abs(start["gridX"] - end["gridX"]) + abs(start["gridZ"] - end["gridZ"]) != 1
            or route_frame(frames, first) != route_frame(frames, last)
            or receipt.get("crossMap") or set(record["sources"]) != {first + ".json.gz", last + ".json.gz"}):
        raise ValueError(f"Incompatible outdoor tiles: {trace['id']}")

    # The reviewed face sequence fixes both sides of the seam. A shared projection alone is insufficient.
    # 用已复核的地面序列定位接缝两侧，两个地块投影相同也必须核对接缝。
    faces, samples = part.get("faces", []), part.get("trace", [])
    joins = part.get("joins", [])
    if (len(joins) != 1 or type(joins[0]) is not int or not 0 <= joins[0] < len(faces) - 1
            or receipt.get("joins") != 1 or receipt.get("count") != len(faces)
            or len(samples) != len(faces) + 1 or not proof.get("canDepart")):
        raise ValueError(f"Incomplete outdoor seam: {trace['id']}")
    for index, (name, _) in enumerate(faces):
        tile = first if index <= joins[0] else last
        if not name.startswith("n" + tile[1:] + "_"):
            raise ValueError(f"Wrong tile at face {index}: {trace['id']}")
    points = part["points"]
    remaining = iter(samples)
    if (samples[0] != points[0] or samples[-1] != points[-1]
            or any(point not in remaining for point in points)):
        raise ValueError(f"Unmeasured outdoor path: {trace['id']}")
    check_connection(proof, proof["digest"], trace)


def register_approaches(records, registries, proofs, frames):
    """Keep short surveys out of the grace graph and pickup index.
    独立实测的局部路段仅供文字指引引用，不登记成赐福间路线或取物地点。
    """
    book = registries["grace-walks"]
    if not records:
        return {}
    used = {stop["routeId"] for _, _, _, _, *extra in book["waypoints"]["directions"]
            for trails in extra for stop in trails.values()}
    routes = {}
    for record in records:
        trace, proof = record["trace"], record["proof"]
        key, parts = trace["id"], trace["parts"]
        receipt = trace["receipt"]
        if (key not in used or key in proofs or key in book["routes"] or not key.startswith("walk-")
                or trace["version"] != book["snapshotId"] or not record["sources"]
                or len(parts) != 1 or receipt["gaps"]
                or proof["routeId"] != key or proof["digest"] != content_digest(trace)):
            raise ValueError(f"Invalid or unused approach: {key}")
        points = parts[0]["points"]
        if (len(points) < 2 or not all(len(p) == 3 and all(map(isfinite, p)) for p in points)
                or receipt["end"] != points[-1] or trace["guide"]["length"] != walk_meters(parts)):
            raise ValueError(f"Incorrect approach geometry: {key}")
        if receipt["map"] != receipt["endMap"]:
            check_grid_approach(record, frames)
        check_landing(registries["player-guide"]["graces"], frames, points[0], receipt["map"], trace["origin"])
        routes[key], proofs[key] = trace, proof
    return routes


def register_crossings(records, registries, proofs, frames):
    """Feed measured paths back through the ordinary trace and proof writers.
    把跨场景路线送回现有的轨迹和接续证据写入流程。
    """
    book = registries["grace-walks"]
    graces = registries["player-guide"]["graces"]
    routes = {}
    for record in records:
        trace = record["trace"]
        key, start, end = trace["id"], trace["origin"], record["destination"]
        parts, guide, receipt = trace["parts"], trace["guide"], trace["receipt"]
        gaps = receipt["gaps"]
        if (key in proofs or key in book["routes"] or not key.startswith("grace-")
                or start == end or end in book["pairs"].get(start, {})
                or trace["version"] != book["snapshotId"] or receipt.get("approachOnly")
                or len(parts) != len(gaps) + 1 or not record["sources"]):
            raise ValueError(f"Invalid or duplicate crossing: {key}")
        first, last = parts[0]["points"][0], parts[-1]["points"][-1]
        for pos, tile, grace in [(first, receipt["map"], start), (last, receipt["endMap"], end)]:
            check_landing(graces, frames, pos, tile, grace)
        steps = guide["steps"]
        links = [transfer(gap, parts[i]["points"][-1], parts[i + 1]["points"][0])
                 for i, gap in enumerate(gaps)]
        if (len(steps) != len(guide["labels"]) or steps[0][:2] != [0, 0]
                or steps[-1][:2] != [len(parts) - 1, len(parts[-1]["points"]) - 1]
                or [s[0] for s in steps if s[-1] == "衔接"] != list(range(len(gaps)))
                or not all(link["forward"] for link in links)
                or not all(len(p) == 3 and all(map(isfinite, p)) for part in parts for p in part["points"])):
            raise ValueError(f"Missing guidance or landing: {key}")
        # Preserve both anchors of a landing between actions, even when the player stands still.
        # 连续动作之间要保留落脚与出发两个标记，原地站稳的距离按零计算。
        if guide["length"] != walk_meters(parts):
            raise ValueError(f"Crossing distance differs from measured spans: {key}")
        proofs[key] = {"routeId": key, "digest": content_digest(trace), "canDepart": False, "links": links,
                       "parts": [{"floor": crossing_floor(trace, i), "reverse": False,
                                  "anchors": [None] * len(part["points"])} for i, part in enumerate(parts)]}
        # A multiplayer warning belongs to this direction only. It never opens a passage.
        # 联机提示只随登记方向显示，不会改变通行条件。
        if "notice" in record:
            notice = record["notice"]
            if not isinstance(notice, str) or not notice.strip() or notice.strip() != notice or key in book["notices"]:
                raise ValueError(f"Invalid crossing notice: {key}")
            book["notices"][key] = notice
        book["routes"][key] = [start, end, guide["length"], guide["relief"]]
        book["pairs"].setdefault(start, {})[end] = key
        routes[key] = trace
    return routes


def bind_trails(book, starts, proofs, graces):
    """Verify each referenced span and remove private provenance.
    核对每段引用的轨迹，发布前移除私有来源摘要。
    """
    for a, b, _, _, *extra in book["waypoints"]["directions"]:
        if not extra:
            continue
        trails, = extra
        if (not isinstance(trails, dict) or not trails or not trails.keys() <= {"before", "after"}
                or a not in graces or b not in graces or not graces[a][3] or not graces[b][3]
                or graces[a][3][0] != graces[b][3][0]):
            raise ValueError(f"Invalid trail endpoints: {a} to {b}")
        for side, trail in trails.items():
            if not isinstance(trail, dict) or trail.keys() != {"routeId", "part", "point", "anchor", "landmark", "source"}:
                raise ValueError(f"Invalid trail fields: {a} to {b}")
            key, part, point = trail["routeId"], trail["part"], trail["point"]
            reverse = side == "after"
            proof = proofs.get(key)
            if (not proof or proof["digest"] != trail["source"] or proof["routeId"] != key
                    or not key.startswith("walk-") or starts.get(key) != (b if reverse else a)
                    or not isinstance(trail["landmark"], str) or not trail["landmark"].strip()
                    or type(part) is not int or not 0 <= part < len(proof["parts"])
                    or type(point) is not int or not 0 < point < len(proof["parts"][part]["anchors"])
                    or not trail["anchor"] or proof["parts"][part]["anchors"][point] != trail["anchor"]):
                raise ValueError(f"Unverified trail: {key}")
            parts, links = proof["parts"][:part + 1], proof["links"][:part]
            if reverse and (not proof["canDepart"] or not all(p["reverse"] for p in parts)):
                raise ValueError(f"One-way trail: {key}")
            if not all(link["reverse" if reverse else "forward"] for link in links):
                raise ValueError(f"One-way transfer: {key}")
            # A registered fragment never supplies its own gate, world or travel permission.
            # 局部实线不能绕开门槛、世界状态和传送限制。
            rules = book["restrictions"]
            if any(key in rules.get(group, {}) for group in ("terrain", "gates", "thresholds")):
                raise ValueError(f"Restricted trail: {key}")
            trails[side] = {k: v for k, v in trail.items() if k != "source"}


def check_waypoint_conflicts(book: dict):
    # A reference must never stand in for a closed passage, including the reverse of a gated walk.
    # 地点提示不能替代未开放的通路，反向经过封印或地形变化处也须检查。
    restrictions = book["restrictions"]
    pairs = {(a, b) for a, b in book["waypoints"]["edges"]}
    pairs.update((a, b) for a, b, *_ in book["waypoints"]["directions"])
    for key, (a, b, *_) in book["routes"].items():
        constrained = key in book["crater"] or key in restrictions["gates"] or key in restrictions["returns"]
        if (a, b) in pairs or (constrained and (b, a) in pairs):
            raise ValueError(f"Waypoint overlaps a registered walk: {key}")
