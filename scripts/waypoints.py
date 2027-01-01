"""Bind directions and surveyed crossings to the published map.
把沿途指引和实测换段路线绑定到发布地图。
"""

from dataclasses import dataclass, field
from math import dist, isfinite
from pathlib import Path

from scripts.connection_proofs import check_connection, crossing_floor, transfer, walk_meters, walk_relief
from scripts.map_calibration import area_grid_calibration, grid_world, route_frame
from scripts.snapshot_reader import content_digest, read_manifest, within


# Only the approval digest belongs in the tools package. The source edge list stays private.
# 工具包只登记核验文件的摘要，原始连接清单留在私有资料仓。
REVIEW_DIGEST = "a9fe0db8c4ce2f0775d81891bdcaf565dd24984ff32d7df9b82591ef31c448fb"
WALK_TAGS = {
    "walk", "cross_checked", "backtrack", "branch", "one_way", "vertical", "hazard", "optional",
    "surface", "underground", "lakebed", "rooftop", "legacy", "legacy_entrance", "entrance",
    "bridge", "junction", "landmark", "vertical_region", "boss_approach",
}


def _terminal_activation(place, row, key, graces):
    # A post-battle terminal keeps its mandatory warning, including after a reversal.
    # 战后才能启用的赐福须与激活事件一致，往返指引都须保留击杀条件。
    flag = place["requiresFlag"]
    args = row["terminal"].get("activation")
    if flag is None:
        return "activation" not in row["terminal"]
    if not (graces and key in graces and type(flag) is int and flag > 0
            and isinstance(args, list) and len(args) == 7 and all(type(n) is int for n in args)):
        return False
    entity = place["entity"]
    return (args == [0, 9005810, flag, entity - 1950, entity - 1000, entity, 1084227584]
            and row.get("requires") == [f"已击败{graces[key][0]}，战场入口的雾墙已解除。"])


def terminal_grace(row, placements, *, graces=None):
    # One authenticated trail reaches a marker beside an independently mapped grace.
    # 轨迹止于赐福旁的标记。赐福本身须有独立的定位记录。
    end = row["terminal"]
    trails = row.get("trails", {})
    if trails.keys() == {"before"}:
        key = row["to"]
    elif trails.keys() == {"after"}:
        key = row["from"]
    else:
        raise ValueError("Terminal gap requires one approach")
    place = placements.get(key)
    pos, tile = end["position"], end["map"]
    fit = area_grid_calibration(tile)
    if (not place or place["epoch"] is not None or not _terminal_activation(place, row, key, graces)
            or not end["entity"] or end["entity"] != place["entity"] or not fit or not tile.endswith("_00")
            or len(pos) != 3 or not all(map(isfinite, pos))
            or max(abs(u - v) for u, v in zip(pos[::2], grid_world(fit["gridX"], fit["gridZ"], 0, 0))) > 128):
        raise ValueError(f"Unverified terminal location: {key}")
    check_position(place["point"], route_frame({}, tile), pos, key)
    return key


def direction_endpoint(key, graces, placements, measured, requirements, *, terminal=None):
    if key not in graces:
        return False
    if graces[key][3] or key == terminal:
        return True
    # Registration runs before projection. A narrative alone cannot introduce a new map pin.
    # 文字走法先于地点投影登记。新地点必须另有经过核验的实测路段。
    place = placements.get(key)
    return bool(place and place.get("point") and key in measured and requirements
                and place.get("epoch") == "royal_capital_pre_maliketh" and not place.get("requiresFlag"))


@dataclass
class WaypointReview:
    crossings: list = field(default_factory=list)
    placements: dict | None = None
    approaches: list = field(default_factory=list)
    pickups: dict = field(default_factory=dict)


def _switches(book, rules):
    # One mechanism can change several directions. Keep its source evidence out of the public graph.
    # 一个机关可能改变多条通路。公开路网只含判定所需的字段。
    directions = {(a, b) for a, b, _, requirements, *_ in book["directions"] if len(requirements) == 1}
    pickups, switches, used = {}, [], set()
    for rule in rules:
        flag, claim = rule["flag"], rule["claim"]
        if (not flag.startswith("flag:") or not flag[5:].isdigit() or not claim or claim in pickups
                or any(row["flag"] == flag for row in switches) or not rule["before"] or not rule["after"]):
            raise ValueError("Invalid waypoint switch")
        for pair in rule["before"] + rule["after"]:
            key = tuple(pair)
            if key in used or key not in directions:
                raise ValueError("Ambiguous or missing switch direction")
            used.add(key)
        switches.append({key: rule[key] for key in ("flag", "claim", "before", "after")})
        pickups[claim] = rule["pickup"]
    if switches:
        book["switches"] = switches
    return pickups


def reviewed_waypoints(folder: Path, pointer: dict, graph: dict, registries: dict) -> tuple[dict, WaypointReview]:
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
    # Projected graces can share a pin across two incompatible versions of the city.
    # 同一图钉附近的两座王城对应不同世界状态。按审核过的地面记录区分赐福。
    def capital(tile):
        return {key for row in review["traces"] for key, field in (
            (row["trace"]["origin"], "map"), (row["destination"], "endMap"))
                if row["trace"]["receipt"].get(field) == tile}
    royal, ash = capital("m11_00_00_00"), capital("m11_05_00_00")
    ash_directions = []
    measured = {k for row in review["traces"] for k in (row["trace"]["origin"], row["destination"])}
    if names.keys() & extra.keys() or extra.keys() & graces.keys():
        raise ValueError("Duplicate landmark")
    for row in review["directions"]:
        a, b = row["from"], row["to"]
        terminal = terminal_grace(row, placements, graces=graces) if "terminal" in row else None
        after = ash.intersection((a, b))
        if after:
            if (royal.intersection((a, b)) or not row.get("requires")
                    or row["requires"] != ["已击败“黑剑”玛利喀斯，王城已化灰。",
                                           "请在单人模式下确认城墙入口的封印和雾墙已解除。"]):
                raise ValueError("Incompatible capital states")
            for key in after:
                place = placements.get(key, {})
                if key not in graces or key not in measured or (not graces[key][3] and (
                        not place.get("point") or place.get("map") != "m11_05_00_00"
                        or place.get("epoch") != "ashen_capital_post_maliketh" or place.get("requiresFlag"))):
                    raise ValueError("Unverified ash endpoint")
        if (a == b or (a, b) in seen or not isinstance(row["directions"], str) or not row["directions"].strip()
                or not isinstance(row["sources"], list) or len(set(row["sources"])) < 2
                or not isinstance(row["requires"], list) or not all(isinstance(s, str) and s.strip() for s in row["requires"])
                or any(k not in after and k not in names and k not in extra and not direction_endpoint(
                    k, graces, placements, measured, row["requires"], terminal=terminal) for k in (a, b))):
            raise ValueError(f"Invalid directions: {a} to {b}")
        seen.add((a, b))
        entry = [a, b, row["directions"], row["requires"]]
        if "trails" in row:
            entry.append(row["trails"])
        (ash_directions if after else directions).append(entry)
    book = {"nodes": {**names, **extra}, "edges": sorted(pairs), "directions": directions}
    if ash_directions:
        # The ashen bridge has local pickups but no street connection. The final arena has its own map.
        # 灰城神授桥的取物路线不与市区相连。最终战场使用独立地图。
        bridge = "grace_leyndell_royal_capital_leyndell_ashen_capital_divine_bridge"
        if bridge not in graces or not graces[bridge][3]:
            raise ValueError("Missing ashen bridge")
        ash.add(bridge)
        ash.update(key for key, place in placements.items() if place.get("epoch") == "ashen_capital_post_maliketh")
        if not royal or royal & ash or not ash <= graces.keys():
            raise ValueError("Invalid capital placements")
        book["ash"] = {"before": sorted(royal), "after": sorted(ash), "directions": ash_directions}
    pickups = _switches(book, review.get("switches", []))
    return book, WaypointReview(review["traces"], review.get("placements"), review.get("approaches", []), pickups)


def check_landing(graces, frames, pos, tile, grace):
    check_position(graces[grace][3], route_frame(frames, tile), pos, grace)


def check_position(point, frame, pos, grace):
    x, y = frame["point"]
    panel, u, v = point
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
    faces, samples = part.get("faces", []), part.get("trace", [])
    joins = part.get("joins", [])
    if (not joins or any(type(index) is not int for index in joins)
            or receipt.get("joins") != len(joins) or receipt.get("count") != len(faces)
            or len(samples) != len(faces) + 1 or not proof.get("canDepart")):
        raise ValueError(f"Incomplete outdoor seam: {trace['id']}")

    # Derive every tile change from the faces, including returns to an earlier tile.
    # 按地面序列重建每一处地块边界，折返进入同一地块也须逐次核对。
    tiles, seams = [], []
    for index, (name, _) in enumerate(faces):
        if not name.startswith("n") or name[12:13] != "_":
            raise ValueError(f"Wrong tile at face {index}: {trace['id']}")
        tile = "m" + name[1:12]
        if not tiles or tile != tiles[-1]:
            if tiles:
                seams.append(index - 1)
            tiles.append(tile)
    if seams != joins:
        raise ValueError(f"Incomplete outdoor seam: {trace['id']}")
    if (tiles[0] != first or tiles[-1] != last or receipt.get("crossMap")
            or set(record["sources"]) != {tile + ".json.gz" for tile in tiles}):
        raise ValueError(f"Incompatible outdoor tiles: {trace['id']}")
    grids = [area_grid_calibration(tile) for tile in tiles]
    if (not all(grids) or any(first[-2:] != tile[-2:] or route_frame(frames, first) != route_frame(frames, tile)
                             for tile in tiles[1:])):
        raise ValueError(f"Incompatible outdoor tiles: {trace['id']}")
    for left, right in zip(grids, grids[1:]):
        delta = abs(left["gridX"] - right["gridX"]) + abs(left["gridZ"] - right["gridZ"])
        if left["master"] != right["master"] or delta != 1:
            raise ValueError(f"Incompatible outdoor tiles: {trace['id']}")
    points = part["points"]
    remaining = iter(samples)
    if (samples[0] != points[0] or samples[-1] != points[-1]
            or any(point not in remaining for point in points)):
        raise ValueError(f"Unmeasured outdoor path: {trace['id']}")
    check_connection(proof, proof["digest"], trace)


def check_entrance(record, frames):
    """Accept a single reversible threshold with a measured edge on each side.
    只接纳两侧共边经实测且可往返的单个出入口。
    """
    trace, proof = record["trace"], record["proof"]
    key, receipt = trace["id"], trace["receipt"]
    left, right = trace["parts"]
    gap, = receipt["gaps"]
    first, last = receipt["map"], receipt["endMap"]
    tiles = [first, last]
    if (receipt.get("crossMap") is not True or receipt.get("partMaps") != tiles or receipt.get("variant")
            or area_grid_calibration(first) or not area_grid_calibration(last) or last[-2:] != "00"
            or gap.get("frameSource") != "WorldMapLegacyConvParam.json" or type(gap.get("frameRow")) is not int
            or set(record["sources"]) != {tile + ".json.gz" for tile in tiles}
            or gap.get("reason") != "map_edge" or not gap.get("subedge") or gap.get("distance") != 0
            or not all(gap.get(k) for k in ("frameOffset", "frameSource", "frameDigest", "frameCells"))
            or any(k in gap for k in ("mechanism", "transition", "forwardOnly"))
            or receipt["count"] != sum(len(p["faces"]) for p in (left, right))):
        raise ValueError(f"Invalid entrance: {key}")
    cells = gap["frameCells"]
    for prefix, tile in zip(("src", "dst"), tiles):
        actual = [cells.get(prefix + field) for field in ("AreaNo", "GridXNo", "GridZNo")]
        if actual != [int(n) for n in tile[1:].split("_")[:3]]:
            raise ValueError(f"Wrong entrance conversion: {key}")
    x, z = grid_world(cells["dstGridXNo"], cells["dstGridZNo"], cells["dstPosX"], cells["dstPosZ"])
    shift = [x - cells["srcPosX"], cells["dstPosY"] - cells["srcPosY"], z - cells["srcPosZ"]]
    if not dist(shift, gap["frameOffset"]) < .0001:
        raise ValueError(f"Wrong entrance offset: {key}")
    check_connection(proof, proof["digest"], trace)
    if not (proof["canDepart"] and proof["links"][0]["reverse"]
            and all(p["reverse"] for p in proof["parts"])):
        raise ValueError(f"One-way entrance: {key}")

    # Check the measured lip in both local frames and on the player map.
    # 按两套局部坐标和玩家地图投影分别核对门槛。
    pins = []
    for tile, part, index, side in ((first, left, -1, "left"), (last, right, 0, "right")):
        ref = gap["subedge"][side]
        samples = part["trace"]
        if (part["points"] != samples or len(samples) != len(part["faces"]) + 1
                or any(not f.startswith("n" + tile[1:] + "_") for f, _ in part["faces"])
                or part["faces"][index] != [ref["file"], ref["face"]]
                or record["sources"][tile + ".json.gz"] != ref["digest"]):
            raise ValueError(f"Wrong entrance ground: {key}")
        a, b = ref["interval"]
        if not dist(samples[index], [(x + y) / 2 for x, y in zip(a, b, strict=True)]) < .0001:
            raise ValueError(f"Wrong entrance position: {key}")
        frame = route_frame(frames, tile)
        x, _, z = samples[index]
        pins.append((frame["layer"], [frame["point"][0] + x, frame["point"][1] - z]))
    mapped = [x + d for x, d in zip(gap["end"], gap["frameOffset"], strict=True)]
    if (not dist(mapped, gap["start"]) < .0001 or pins[0][0] != pins[1][0]
            or not dist(pins[0][1], pins[1][1]) <= .3):
        raise ValueError(f"Misaligned entrance: {key}")


def _check_descent_approach(record, pickups):
    """Reuse a reviewed descent. Only the walk on the landing can change.
    复用已核准的单向下落，只允许改动落地后的步行段。
    """
    route, proof = record["trace"], record["proof"]
    key, parts, receipt = route["id"], route["parts"], route["receipt"]
    descent = (pickups or {}).get(record["descent"], {}).get("descent", {})
    ref = descent.get("reference")
    if (not ref or len(parts) != 2 or receipt.get("crossMap") or receipt.get("approachOnly")
            or route["origin"] != ref["origin"] or parts[0] != ref["upper"]
            or receipt["gaps"] != [ref["gap"]] or ref["gap"]["reason"] != "native_transfer"
            or ref["gap"].get("forwardOnly") is not True):
        raise ValueError(f"Unverified approach descent: {key}")

    upper, lower = parts
    fork = ref["forks"][descent["fork"]]
    retained = len(fork["faces"])
    transition = ref["gap"]["transition"]
    tile = transition["map"]
    tiles = {"m" + name[1:12] + ".json.gz" for name, _ in upper["faces"]}
    samples, faces = lower["trace"], lower["faces"]
    remaining = iter(samples)
    if (receipt["map"] != "m" + upper["faces"][0][0][1:12] or receipt["endMap"] != tile
            or record["sources"].keys() != tiles or lower["joins"] or len(samples) != len(faces) + 1
            or len(faces) <= retained or faces[retained] != fork["face"]
            or faces[:retained] != fork["faces"] or samples[:retained + 1] != fork["trace"]
            or receipt["count"] != len(upper["faces"]) + len(faces)
            or receipt["joins"] != len(upper["joins"])
            or any(not name.startswith("n" + tile[1:] + "_") for name, _ in faces)
            or record["sources"].get(tile + ".json.gz") != transition["digest"]
            or samples[0] != lower["points"][0] or samples[-1] != lower["points"][-1]
            or any(p not in remaining for p in lower["points"])):
        raise ValueError(f"Invalid descent landing: {key}")
    check_connection(proof, proof["digest"], route)
    if (proof["parts"][0]["anchors"] != ref["anchors"] or proof["links"][0]["reverse"]
            or not proof["canDepart"] or not proof["parts"][1]["anchors"][-1]):
        raise ValueError(f"Invalid descent permission: {key}")


def bind_capital_pickups(registries, catalog):
    """Bind a pickup to its destination even when the departure grace survives the transition.
    共用赐福可通向不同阶段的王城。按物品落点所在的场景登记跨区路线。
    """
    ash = registries["grace-walks"].get("waypoints", {}).get("ash")
    if not ash:
        return
    locations = registries["player-sources"]["sites"]
    arrivals = set()
    for source in catalog["sources"]:
        for site in source["sites"]:
            access = site["access"]
            if locations.get(site["siteId"], {}).get("map") != "m11_05_00_00" or access["origin"] in ash["after"]:
                continue
            if access["origin"] in ash["before"] or not access.get("routeId"):
                raise ValueError(f"Incompatible ash pickup: {site['siteId']}")
            arrivals.add(access["routeId"])
    ash["arrivals"] = sorted(arrivals)


def _instructions(waypoints):
    yield from waypoints["directions"]
    yield from waypoints.get("ash", {}).get("directions", [])


STOP_FIELDS = {"routeId", "part", "point", "anchor", "landmark", "source"}


def _check_stop(trail, proof, origin, start):
    """Match the surveyed stop to the exact direction, track and anchor.
    核对起点、轨迹和路标所指的实测位置。
    """
    key, part, point = trail["routeId"], trail["part"], trail["point"]
    if (origin != start or not proof or not key.startswith("walk-")
            or proof["digest"] != trail["source"] or proof["routeId"] != key
            or not isinstance(trail["landmark"], str) or not trail["landmark"].strip()
            or type(part) is not int or not 0 <= part < len(proof["parts"])
            or type(point) is not int or not 0 < point < len(proof["parts"][part]["anchors"])
            or not trail["anchor"] or proof["parts"][part]["anchors"][point] != trail["anchor"]):
        raise ValueError(f"Unverified trail: {key}")


def _check_waygate(record, graces):
    # The track ends at the interaction spot. The warp must never become a walking edge.
    # 实线止于传送门的互动站位，跨门传送不能计入步行路网。
    entry, trace = record["entrance"], record["trace"]
    gate, stance, stop = entry["gate"], entry["stance"], entry["trail"]
    src, dst = gate["source"], gate["target"]
    event = gate["proof"]
    _check_stop(stop, record["proof"], trace["origin"], entry["start"])
    if stop.keys() != STOP_FIELDS or "descent" in record or trace["receipt"].get("crossMap"):
        raise ValueError(f"Unexpected waygate transfer: {trace['id']}")
    if (gate["kind"] != "waygate" or gate["scope"] != "mapOnly" or gate["direction"] != "sourceToTarget"
            or src["grace"] != entry["start"] or src["grace"] == dst["grace"] or dst["grace"] not in graces
            or not entry["condition"].strip() or event["map"] != src["map"] or src["map"] != trace["receipt"]["map"]
            or event["args"][1:5] != [90005605, src["actor"], 3874, dst["actor"]]
            or stance["actor"] != src["actor"] or stance["button"] != 9140
            or stance["foot"] != trace["receipt"]["end"] or len(trace["parts"]) != 1 or trace["receipt"]["gaps"]
            or stop["part"] != 0 or stop["point"] != len(trace["parts"][0]["points"]) - 1):
        raise ValueError(f"Invalid waygate approach: {trace['id']}")


def _check_preview(record, book):
    # The lower bank can be approached from the west even when the climb is impossible.
    # 西侧能走到断桥下层。预览止于落脚点，不授予攀回上层的路权。
    trace, proof = record["trace"], record["proof"]
    target, stop = record["preview"]["to"], record["preview"]["trail"]
    origin = trace["origin"]
    crossing = book["pairs"].get(target, {}).get(origin)
    if not crossing or book["routes"][crossing][0] != target:
        raise ValueError(f"Missing incoming crossing: {trace['id']}")
    _check_stop(stop, proof, origin, book["routes"][crossing][1])
    if (stop.keys() != STOP_FIELDS or stop["routeId"] != trace["id"]
            or not any(a == origin and b == target for a, b in book["waypoints"]["edges"])
            or any(a == origin and b == target for a, b, *_ in _instructions(book["waypoints"]))
            or target in book["pairs"].get(origin, {})
            or "descent" in record or trace["receipt"].get("crossMap")
            or len(trace["parts"]) != 1 or stop["part"] != 0
            or stop["point"] != len(trace["parts"][0]["points"]) - 1):
        raise ValueError(f"Invalid gap preview: {trace['id']}")


# The signed crossing ends at the ladder prompt. The ladder and both doors remain outside the trace.
# 实测跨越止于井沿的下梯提示，梯子和两道门均在这段轨迹之外。
_DESCENTS = {
    "walk-e3a0e83036018c": "f9b0e7f53ce80fbb122d36ca4a48981c999cd6ef403198da55dbc41617731b78",
}


def register_approaches(records, registries, proofs, frames, *, pickups=None):
    """Keep short surveys out of the grace graph and pickup index.
    独立实测的局部路段只供沿途指引和特殊入口使用，不登记成赐福间路线或取物地点。
    """
    book = registries["grace-walks"]
    if not records:
        return {}
    used = {ref["routeId"] for _, _, _, _, *extra in _instructions(book["waypoints"])
            for trails in extra for stop in trails.values()
            for ref in (stop, stop.get("prefix")) if isinstance(ref, dict)}
    routes = {}
    for record in records:
        trace, proof = record["trace"], record["proof"]
        key, parts = trace["id"], trace["parts"]
        receipt = trace["receipt"]
        entrance = "entrance" in record
        preview = "preview" in record
        if entrance and (key in used or preview):
            raise ValueError(f"Waygate cannot supply a walking direction: {key}")
        if preview and key in used:
            raise ValueError(f"Preview cannot supply a walking direction: {key}")
        if (not (entrance or preview or key in used) or key in proofs or key in book["routes"] or not key.startswith("walk-")
                or trace["version"] != book["snapshotId"] or not record["sources"]
                or not parts
                or proof["routeId"] != key or proof["digest"] != content_digest(trace)):
            raise ValueError(f"Invalid or unused approach: {key}")
        points = parts[0]["points"]
        if (any(len(part["points"]) < 2 or not all(len(p) == 3 and all(map(isfinite, p))
                for p in part["points"]) for part in parts)
                or receipt["end"] != parts[-1]["points"][-1] or trace["guide"]["length"] != walk_meters(parts)):
            raise ValueError(f"Incorrect approach geometry: {key}")
        if preview:
            _check_preview(record, book)
        if entrance:
            _check_waygate(record, registries["player-guide"]["graces"])
        if "jump" in record or key in _DESCENTS:
            from scripts.surveyed_pickups import _stone_survey

            if content_digest(record) != _DESCENTS.get(key):
                raise ValueError(f"Unverified approach crossing: {key}")
            _stone_survey(dict(trace, sources=record["sources"]), 0, receipt["gaps"][0], record["jump"])
            check_connection(proof, proof["digest"], trace)
        elif "descent" in record:
            _check_descent_approach(record, pickups)
        elif receipt.get("crossMap"):
            check_entrance(record, frames)
        elif len(parts) != 1 or receipt["gaps"]:
            raise ValueError(f"Unverified approach transfer: {key}")
        elif receipt["map"] != receipt["endMap"] or (
                len(record["sources"]) > 1 and area_grid_calibration(receipt["map"])):
            check_grid_approach(record, frames)
        check_landing(registries["player-guide"]["graces"], frames, points[0], receipt["map"], trace["origin"])
        routes[key], proofs[key] = trace, proof
    return routes


# A one-way crossing can receive a pickup only on the signed downhill span.
# 取物路线只能在通过核验的下坡路段接入单向通道。
_PICKUP_OUTLETS = {
    "grace-52dde6705aef97": "8fd3c01d4bbcd112b9fffd74fcde8e2fcd9d999857e0f32faae37d9f91b2dd48",
    "grace-6849066c297629": "3a90afad4d615f75886e318232a5c0131852336bdf0bf41e82bd36cd1a0f5daf",
    "grace-494730aab532fa": "c8ebb55a372d510fcf6d2674e467dd8e249c02adade579f974f4f4984bba6dce",
    "grace-68fe3e44c9ad4f": "6d244936cb77e85b624e7ca01361b7c201e425954128b772bbf877f80a7c8317",
    "grace-a05bf539342577": "2fa9ba01637f3c212bade4feca2cbd56e38eb0858c01c0ffec31152ff1164602",
    "grace-bf0fcc058bf38e": "38bb4519d22f5d581af1d882cc99f6b1deef0346c83c9bf8512da4c36c394ff2",
    "grace-9c80130937db58": "a2e765b65e4c3c7d4b0a1bf8cfcf15ee0c2b66c990b2d3509f1cc254229f5295",
    "grace-2dec7740edfc10": "5f0d9db3ec9651c6b7feb58cfc7d1edb7337cad806433266e4a3a09a34b56884",
    "grace-31c2820694c092": "849b83349210682b232adac5683af94cb19ee6a736f144c2d29f496edec33cdc",
    "grace-3dd26440e1a362": "2ed61bb2f60c5d970119076f64840c58a6cec17035881027a9915cbd94289d96",
    "grace-3fcfa9d8593b75": "131fccab626455d091200db89491d888b5754f36bd00b3fe0035ffdd5ac245db",
    "grace-42bd89eb900728": "01710089381d793cffd829413bebead7d8a23e57e2cbba986c066f3a24739da0",
    "grace-5b98d2d871902d": "2eb70e6b433d2f6ba25781ce9af82c423a6cd3037ebf2ebd36a4f9e3455f1a82",
    "grace-606ceafffe5b70": "66c66d7c8c91965373c45c68892c1ff20a49254440beb12bd0767c69b5458e07",
    "grace-6dd0de1bf8eae1": "fa23253d129681c28e3ac061ee3158aec7cfdc434c3dc618139eb33563fbd828",
    "grace-73ac17329dcb8c": "82ebf315322e2e6c6c994e823a1d7d55ef2e0a49de742db500ef8ee26b938bbe",
    "grace-87c3b75f7a4fa5": "5952ba10a8d0abf07d25cb73ef48f4265dd5fea06ad3b0875d1448b7cd307c25",
    "grace-88fc42c297429f": "d7c8baed4adf2466c7de7f688c9d9f371d45b294b7adef8f34c0126c2a28051d",
    "grace-8d486782b5cedb": "fc2d8036ed49fe85159b05d33596a9eaae24b1d2ad4fd0351b7317df8aa172fe",
    "grace-8de5e8035dcc01": "d83bbbbf6099923df2af7cd0771c0b251fcd4b0763523b3124383b5a295d0d07",
    "grace-92692f4071affc": "8bf0df6cd37a0d27ae8cf76104d2c5ef3dce74aafaee045ef71496b460af0061",
    "grace-e1230084145947": "fe920addeba8c26c7eb20cb5458e06e318a3af69ebd3b491e033c5ab28bd21b3",
    "grace-f03fca504db062": "5cd32e813ae259c1c8cda55b4c96dbb1c352a0d77db2e78f7969d97cd6993a95",
    "grace-9383645e57b2ff": "18d165528ee5082a50f9135eea03ee61ddf52df3cc2b2c16349ee97d6fec6ccc",
}


def _bind_outlet(record, proof):
    key = proof["routeId"]
    expected = _PICKUP_OUTLETS.get(key)
    if expected is None and "outlet" not in record:
        return
    outlet = record.get("outlet")
    # Bind every selected span and its entry conditions to the original walk.
    # 将所有可转向路段及通行条件一起绑定到原路线。旧版的单段记录不含门槛。
    evidence = [record["trace"], record["destination"], outlet]
    flags = record.get("requires") or []
    if isinstance(outlet, list):
        evidence.append(flags)
    elif flags:
        raise ValueError(f"Unverified pickup outlet: {key}")
    if not outlet or content_digest(evidence) != expected:
        raise ValueError(f"Unverified pickup outlet: {key}")
    for span in outlet if isinstance(outlet, list) else [outlet]:
        proof["parts"][span["part"]]["anchors"] = span["anchors"].copy()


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
        # A second walk must identify the exact direction it supplements.
        # 新增同向步道时须指明原路线，避免覆盖原路线的通行条件。
        original = book["pairs"].get(start, {}).get(end)
        if ("alternativeOf" in record) != (original is not None) or record.get("alternativeOf") != original:
            raise ValueError(f"Invalid or duplicate crossing: {key}")
        if (key in proofs or key in book["routes"] or not key.startswith("grace-")
                or start == end or key == original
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
        if type(guide["relief"]) is not int or guide["relief"] != walk_relief(parts, links):
            raise ValueError(f"Crossing relief differs from the full height range: {key}")
        proofs[key] = {"routeId": key, "digest": content_digest(trace), "canDepart": False, "links": links,
                       "parts": [{"floor": crossing_floor(trace, i), "reverse": False,
                                  "anchors": [None] * len(part["points"])} for i, part in enumerate(parts)]}
        _bind_outlet(record, proofs[key])
        # A multiplayer warning belongs to this direction only. It never opens a passage.
        # 联机提示只随登记方向显示，不会改变通行条件。
        if "notice" in record:
            notice = record["notice"]
            if not isinstance(notice, str) or not notice.strip() or notice.strip() != notice or key in book["notices"]:
                raise ValueError(f"Invalid crossing notice: {key}")
            book["notices"][key] = notice
        book["routes"][key] = [start, end, guide["length"], guide["relief"]]
        if original is None:
            book["pairs"].setdefault(start, {})[end] = key
        else:
            book.setdefault("alternatives", {})[key] = original
        routes[key] = trace
    return routes


def _check_trail_access(rules, trail, start, end, requires):
    """Match a restricted approach to its audited passage, including the direction of the seal.
    对有通行条件的支路，逐项核对已审定的过门指引和雾墙的受限方向。
    """
    key = trail["routeId"]
    gates = rules.get("gates", {})
    steps = rules.get("thresholds", {})
    if key in rules.get("terrain", {}):
        raise ValueError(f"Restricted trail: {key}")
    if key not in gates and key not in steps:
        return

    # Both written directions require victory. The stairs stop one step before the exit check.
    # 往返指引均要求先赢得战斗。楼梯一侧的实线停在雾门外，未穿过离场时受限的那一步。
    battle = "flag:20010800"
    stairs = "grace_enir_ilim_divine_gate_front_staircase"
    arena = "grace_enir_ilim_gate_of_divinity"
    if ({start, end} == {stairs, arena} and requires == ["已击败「约定之王」拉塔恩，战场入口的雾墙已消失。"]
            and trail.get("join") is True and trail["part"] == 0):
        if (key == "walk-095c4b69aaea97" and trail["point"] == 3 and key not in gates
                and steps.get(key) == [[battle, 4, 3]]):
            return
        if (key == "walk-dee24d2f0a8b3e" and trail["point"] == 1 and gates.get(key) == [battle]
                and steps.get(key) == [[battle, a, b] for i in range(5) for a, b in ((i, i+1), (i+1, i))]):
            return
    raise ValueError(f"Restricted trail: {key}")


def _join_prefix(trail, proof, starts, proofs, origin, rules, *, reverse):
    """Keep the original fork on its surveyed floor, before any climb or lift.
    取物岔口只能落在原有实测地面上，沿途的梯子和升降机都必须保留。
    """
    prefix = trail["prefix"]
    if not isinstance(prefix, dict) or prefix.keys() != STOP_FIELDS:
        raise ValueError("Invalid join prefix")
    key, parts = prefix["routeId"], proof["parts"]
    original = proofs.get(key)
    _check_stop(prefix, original, starts.get(key), origin)
    count = prefix["point"] + 1
    links = proof["links"]
    if reverse:
        if (not proof["canDepart"] or original["parts"] != parts[:1] or count != len(parts[0]["anchors"])
                or any(link["kind"] not in {"ladder", "paired_lift"} or link.get("offsetY") is not None
                       or link["forward"] is not True or link["reverse"] is not True
                       or link["meters"] != 0 or abs(link["rise"]) <= 2 for link in links)):
            raise ValueError(f"Unsafe join prefix: {key}")
    else:
        # The final takeoff lies beyond the last shared fork. Neither the landing nor the roof is a junction.
        # 起跳点在最后一处共用岔口之后。屋顶和井沿均不能作为岔口。
        if (trail["routeId"] not in _DESCENTS or proof["canDepart"] or len(links) != 1
                or links[0]["kind"] != "stone_steps" or links[0]["forward"] is not True or links[0]["reverse"]
                or links[0]["rise"] >= 0 or links[0]["meters"] != 0 or links[0].get("offsetY") is not None
                or prefix["part"] != 0 or trail["part"] != 1 or trail["point"] != 1
                or len(parts[0]["anchors"]) != count + 1 or len(original["parts"]) != 1
                or original["parts"][0]["floor"] != parts[0]["floor"] or not original["parts"][0]["reverse"]
                or original["parts"][0]["anchors"][:count] != parts[0]["anchors"][:count]):
            raise ValueError(f"Unsafe descent prefix: {key}")
    if (not original["canDepart"] or original["links"] or not parts[0].get("floor")
            or any(p["floor"] != parts[0]["floor"] or p["reverse"] is not True for p in parts)
            or len(links) != len(parts) - 1 or not links
            or any(k in rules.get(group, ()) for k in (key, trail["routeId"])
                   for group in ("gates", "thresholds", "terrain", "oneWay", "returnVia", "returns"))):
        raise ValueError(f"Unsafe join prefix: {key}")
    return {k: v for k, v in prefix.items() if k != "source"}


def bind_trails(book, starts, proofs, graces):
    """Verify each referenced span and remove private provenance.
    核对每段引用的轨迹，发布前移除私有来源摘要。
    """
    for a, b, _, requires, *extra in _instructions(book["waypoints"]):
        if not extra:
            continue
        trails, = extra
        if (not isinstance(trails, dict) or not trails or not trails.keys() <= {"before", "after"}
                or a not in graces or b not in graces or not graces[a][3] or not graces[b][3]
                or graces[a][3][0] != graces[b][3][0]):
            raise ValueError(f"Invalid trail endpoints: {a} to {b}")
        # A single through instruction replaces the spur at one end of the crossing.
        # 过境指引只替换一端的岔路，避免同一行程出现两套走法。
        through = False
        for side, trail in trails.items():
            if isinstance(trail, dict) and "throughText" in trail:
                text = trail["throughText"]
                if (through or not isinstance(text, str) or not text.strip()
                        or len(text) > 2048 or any(ord(ch) < 32 for ch in text)):
                    raise ValueError(f"Invalid through directions: {a} to {b}")
                through = True
            if not isinstance(trail, dict) or trail.keys() - {"throughText", "join", "prefix"} != STOP_FIELDS:
                raise ValueError(f"Invalid trail fields: {a} to {b}")
            key, part = trail["routeId"], trail["part"]
            reverse = side == "after"
            proof = proofs.get(key)
            _check_stop(trail, proof, starts.get(key), b if reverse else a)
            parts, links = proof["parts"][:part + 1], proof["links"][:part]
            extended = "prefix" in trail
            if extended and (not part or trail.get("join") is not True):
                raise ValueError(f"Invalid join prefix: {key}")
            # Joining replaces a grace with a reviewed landmark. A through spur disappears instead.
            # 只有审定过的地标才能替代赐福。过境时会撤去的岔路不能用作交接点。
            if "join" in trail and (trail["join"] is not True or "throughText" in trail
                                    or (not extended and (len(proof["parts"]) != 1 or not proof["canDepart"]))
                                    or not parts[0]["reverse"] or key in book["restrictions"].get("oneWay", [])):
                raise ValueError(f"Invalid pickup join: {key}")
            if reverse and (not proof["canDepart"] or not all(p["reverse"] for p in parts)):
                raise ValueError(f"One-way trail: {key}")
            if not all(link["reverse" if reverse else "forward"] for link in links):
                raise ValueError(f"One-way transfer: {key}")
            _check_trail_access(book["restrictions"], trail, a, b, requires)
            public = {k: v for k, v in trail.items() if k != "source"}
            if extended:
                public["prefix"] = _join_prefix(trail, proof, starts, proofs, b if reverse else a,
                                                book["restrictions"], reverse=reverse)
            trails[side] = public


def _mounted_return(book, key, start, end):
    # This bearing crosses the same multiplayer barrier, then climbs the wing on Torrent.
    # 返程也要穿过联机雾墙，随后须骑灵马跃上龙翼。核对整条指引及两端，禁止用裸边代替。
    references = book["waypoints"]
    rules = book["restrictions"]
    if (key != "grace-8995290d8aae1c" or book["pairs"].get(start, {}).get(end) != key
            or start in book["pairs"].get(end, {}) or any((p, q) == (end, start) for p, q in references["edges"])
            or rules["gates"].get(key) != ["session:solo-play"]
            or key in book["crater"] or key in rules["returns"]):
        return False
    rows = [row for row in _instructions(references) if row[:2] == [end, start]]
    # Pin the direction, two mandatory checks, unmounted trail endpoints and the riding instructions.
    # 只接受核定方向、两项前提、步行段的端点及骑乘走法全部吻合的记录。
    return len(rows) == 1 and content_digest(rows[0]) == "7ce9594abbaf421f440cef5dee21b8c3dbb10db1f9bdeec06fbb2710108c8984"


def check_waypoint_conflicts(book: dict):
    # A reference must never stand in for a closed passage, including the reverse of a gated walk.
    # 地点提示不能替代未开放的通路，反向经过封印或地形变化处也须检查。
    restrictions = book["restrictions"]
    pairs = {(a, b) for a, b in book["waypoints"]["edges"]}
    pairs.update((a, b) for a, b, *_ in _instructions(book["waypoints"]))
    for key, (a, b, *_) in book["routes"].items():
        constrained = key in book["crater"] or key in restrictions["gates"] or key in restrictions["returns"]
        if key == "grace-8995290d8aae1c":
            if (a, b) in pairs or not _mounted_return(book, key, a, b):
                raise ValueError(f"Invalid mounted return: {key}")
        elif (a, b) in pairs or (constrained and (b, a) in pairs):
            raise ValueError(f"Waypoint overlaps a registered walk: {key}")
