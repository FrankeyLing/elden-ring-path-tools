"""Select the fields the player and old bookmarks read from a reviewed edition.
从已核验的资料中选出玩家程序和旧书签实际读取的字段。
"""

from math import isfinite

from player_delivery import registered_routes
from scripts.approach import equipment
from scripts.map_calibration import route_frame


def _pick(row, *fields):
    return {name: row[name] for name in fields if name in row}


def player_starts(registries, catalog, starts, proofs):
    if not catalog.get("evidence") or not catalog.get("sources"):
        raise ValueError("A player build requires the reviewed catalog")
    selected = {}

    def include(key, origin, *, variant=False):
        if variant and key in proofs:
            raise ValueError(f"Unexpected junction proof for detour: {key}")
        if starts.get(key) != origin or not origin or (not variant and key not in proofs):
            raise ValueError(f"Missing proof or changed route origin: {key}")
        selected[key] = origin

    for source in catalog["sources"]:
        for site in source["sites"]:
            access = site["access"]
            if access["routeId"]:
                include(access["routeId"], access["origin"])
            elif access["level"] != "here":
                raise ValueError(f"Missing route: {site['siteId']}")
    # A crater detour inherits its departure, never the original path's junctions.
    # 陨石坑改道沿用原来的出发赐福，但地形已变，不能沿用原路的岔口。
    grace = registries["grace-walks"]
    for key, origin in registered_routes("grace-walks", grace, strict=True):
        include(key, origin, variant=key not in grace["routes"])
    return selected


# After the boss fight a reload replaces ceiling spawns with distinct ground actors.
# 击败首领并重新载入后，地面上的角色会替换原先悬在洞顶的角色。
_GROUND_ACTORS = frozenset(f"c5590_{i}" for i in range(9021, 9035))


def _site_requirement(place):
    if (place.get("map") == "m61_54_39_00" and place.get("role") == "destination"
            and place.get("part") in _GROUND_ACTORS):
        return "这只腐烂肉块在“古龙”瑟涅桑克斯被击败后才会出现在地面。如果刚结束战斗，请在赐福休息后再来。"
    return None


def player_registries(registries, catalog, featured):
    guide = registries["player-guide"]
    version = {key: guide[key] for key in ("snapshotId", "rulesVersion")}
    original = registries["player-sources"]
    accepted = {source["sourceId"]: source for source in catalog["sources"]}
    sites = {}
    sources = {}
    notices = registries["walk-index"]["notices"]
    selected = {}
    requirements = {}
    for key, source in accepted.items():
        old = original["sources"][key]
        # Preserve the old cardinality so a retired site cannot turn a guess into a unique claim.
        # 保留旧地点编号，避免撤回地点后把含糊的旧记录误判为唯一领取。
        sources[key] = {"sites": old["sites"],
                        "rewards": [{"item": row["item"]} for row in old["rewards"] if row["item"] in source["items"]]}
        for site in source["sites"]:
            name = site["siteId"]
            place = original["sites"][name]
            sites[name] = {"panel": place["panel"]}
            if condition := _site_requirement(place):
                requirements[name] = condition
            # Notices belong to the chosen route, never to every reward in its source.
            # 出发提醒只跟随选定路线，同组其他领取点不能沿用。
            route = site["access"]["routeId"]
            if route in notices:
                text = notices[route]
                if not isinstance(text, str) or not text.strip():
                    raise ValueError(f"Invalid departure notice: {route}")
                selected[route] = text
    aliases = {}
    for item, rows in original["sameAction"].items():
        kept = {key: name for key, name in rows.items() if name in accepted and item in accepted[name]["items"]}
        if kept:
            aliases[item] = kept

    def bookmarks(rows):
        return {key: _pick(row, "endpoint", "entity", "node", "origin", "relation")
                for key, row in rows.items() if key in featured["guides"]}

    return {
        "player-guide": {**version, **_pick(guide, "assets", "denied", "graces", "travelPolicy"),
                         "guides": bookmarks(guide["guides"]), "notices": selected,
                         "siteRequirements": requirements,
                         "equipment": equipment(catalog, registries["walk-index"])},
        "player-trails": {**version, "items": bookmarks(registries["player-trails"]["items"])},
        "player-sources": {**version, "sources": sources, "sites": sites, "sameAction": aliases},
        "grace-walks": registries["grace-walks"],
    }


def _recall(lift):
    # The lever belongs to the tower frame. Only the lower landing can call this upward ride.
    # 拉杆坐标属于塔内坐标系。上行路线只能从下层召回轿厢。
    levers = lift["levers"]
    points = [lever["point"] for lever in levers]
    if (lift.get("ascend") is not True or len(points) != 2 or
            any(len(p) != 3 or not all(type(v) in (int, float) and isfinite(v) for v in p) for p in points)):
        raise ValueError("Invalid tower lift")
    lower, upper = sorted(points, key=lambda p: p[1])
    if upper[1] == lower[1] or abs(lower[1] - lift["platform"]["point"][1]) > 1:
        raise ValueError("Unresolved lift landing")
    return lower


def _gap(gap):
    data = _pick(gap, "reason", "detail")
    if gap.get("mechanism"):
        mechanism = gap["mechanism"]
        data["mechanism"] = _pick(mechanism, "kind", "flag", "stoneswordKeys")
        if mechanism["kind"] == "towerLift":
            data["mechanism"]["recall"] = _recall(mechanism)
    return data


def player_trace(route, frames=None):
    receipt = route["receipt"]
    guide = route["guide"]
    if receipt.get("approachOnly") or not guide.get("steps"):
        raise ValueError(f"Incomplete player walk: {route['id']}")
    result = {**_pick(route, "schema", "version", "id", "origin"),
              "parts": [{"points": part["points"]} for part in route["parts"]],
              "guide": _pick(guide, "steps", "labels", "levels", "length", "relief"),
              "receipt": {**_pick(receipt, "start", "end", "crossMap"),
                          "gaps": [_gap(gap) for gap in receipt.get("gaps", [])]}}
    if receipt.get("crossMap"):
        for part, tile in zip(result["parts"], receipt["partMaps"], strict=True):
            part["frame"] = route_frame(frames or {}, tile)
    if receipt.get("bridgeStop"):
        result["receipt"]["bridgeStop"] = _pick(receipt["bridgeStop"], "grace")
    if route.get("returnParts"):
        result["returnParts"] = [{"points": part["points"]} for part in route["returnParts"]]
    if route.get("retrace"):
        result["retrace"] = _pick(route["retrace"], "steps", "labels", "length")
    return result
