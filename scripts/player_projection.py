"""Select the fields the player and old bookmarks read from a reviewed edition.
从已核验的资料中选出玩家程序和旧书签实际读取的字段。
"""

from hashlib import sha256
from math import dist, isclose, isfinite

from player_delivery import registered_routes
from scripts.approach import equipment
from scripts.map_calibration import route_frame


def _pick(row, *fields):
    return {name: row[name] for name in fields if name in row}


def _display(sheet, point):
    dx, dy = sheet[3:]
    x, y = point
    return [x + dx, y + dy]


def _place(row, assets, layer, original, corrected):
    # Reproject the original pixel once, including pins already aligned in the frozen catalog.
    # 统一从原图像素换算位置，避免把冻结目录里已对齐的图钉再次平移。
    before, after = assets[layer]["original"], assets[layer]["adjusted"]
    previous = row["position"]
    if original is None:
        if previous is not None:
            raise ValueError("Grace already positioned")
    elif (not previous or previous["layer"] != layer
            or previous["point"] not in (_display(before, original), _display(after, original))):
        raise ValueError("Unrecognized catalog position")
    x, y = _display(after, corrected)
    if not (0 <= x < after[1] and 0 <= y < after[2]):
        raise ValueError("Placement outside the approved sheet")
    row["position"] = {"layer": layer, "point": [x, y]}


def _valid_endpoint(place, crossing, side):
    flags = crossing.get("requires", ())
    if place["requiresFlag"] and f"flag:{place['requiresFlag']}" not in flags:
        return False
    if place["epoch"] is None:
        return True
    # Both ramparts share a pin. Bind the entire walk to the right side of the change.
    # 两座东墙共用图钉。按化灰前后的场景逐段核对整条路线。
    trace = crossing["trace"]
    receipt = trace.get("receipt", {})
    tiles = receipt.get("partMaps")
    if (not isinstance(tiles, list) or not tiles or len(tiles) != len(trace.get("parts", ()))
            or tiles[0] != receipt.get("map") or tiles[-1] != receipt.get("endMap")
            or place.get("map") != receipt.get(side)):
        return False
    if place["epoch"] == "ashen_capital_post_maliketh":
        return "flag:13000800" in flags and all(tile == "m11_05_00_00" for tile in tiles)
    return (place["epoch"] == "royal_capital_pre_maliketh" and "flag:1045520500" in flags
            and place["map"] == "m11_00_00_00" and "m11_05_00_00" not in tiles)


def _apply_grace_names(rows, graces, names):
    # Update the catalog and travel labels together, only against the reviewed source spelling.
    # 目录和行程须沿用同一地名。只有原文与核准记录一致时才能改名。
    fields = ("name", "area", "en")
    for key, change in names.items():
        row, values = rows[key], graces[key]
        prior = change["prior"]
        if values[:3] != prior or [row[field] for field in fields] != prior:
            raise ValueError(f"Stale grace name: {key}")
        terms = change["aliases"]
        current = [change[field] for field in fields]
        if (not isinstance(terms, list)
                or not all(isinstance(s, str) and s.strip() for s in [*current, *terms])):
            raise ValueError(f"Invalid grace name: {key}")
        values[:3] = current
        row.update(zip(fields, current))
        row["aliases"] = list(dict.fromkeys([*row["aliases"], *terms]))


def _place_graces(guide, entries, plan, crossings):
    rows = {g["id"]: g for g in entries}
    graces = guide["graces"]
    new, corrections, aliases = plan["placements"], plan["corrections"], plan["aliases"]
    names = plan.get("names", {})
    updates = new | corrections
    if (len(rows) != len(entries) or rows.keys() != graces.keys()
            or new.keys() & corrections.keys() or aliases.keys() & updates.keys()
            or not (updates.keys() | aliases.keys() | names.keys()) <= rows.keys()
            or len({item["entity"] for item in updates.values()}) != len(updates)):
        raise ValueError("Ambiguous grace identity")
    travel = guide["travelPolicy"]
    unavailable = set(travel["noArrival"]) & set(travel["noDeparture"])
    if not (new.keys() | aliases.keys()) <= unavailable:
        raise ValueError("Unexpected fast travel permission")
    # Every approach and departure must enforce the same unlock as the new grace.
    # 新赐福的每条进出路线都必须保留这处赐福的解锁条件。
    endpoints = set()
    for crossing in crossings:
        for key, side in ((crossing["trace"]["origin"], "map"), (crossing["destination"], "endMap")):
            endpoints.add(key)
            if key in new and not _valid_endpoint(new[key], crossing, side):
                raise ValueError(f"Unverified grace or conditional endpoint: {key}")
    for key, values in graces.items():
        row, original = rows[key], values[3]
        if key in new:
            item, note = new[key], row["note"]
            if original is not None or note["layer"] != item["point"][0] or not note.get("landmark"):
                raise ValueError(f"Unverified grace or conditional endpoint: {key}")
            row["note"] = {"kind": "mapped", "layer": note["layer"], "landmark": note["landmark"]}
        if key in corrections:
            item = corrections[key]
            if not original or original != item["prior"] or original[0] != item["point"][0]:
                raise ValueError(f"Incorrect grace correction: {key}")
        if key in updates:
            values[3] = updates[key]["point"].copy()
        if values[3]:
            layer, x, y = values[3]
            _place(row, plan["assets"], layer, original[1:] if original else None, [x, y])

    _apply_grace_names(rows, graces, names)

    # A legacy link points to the registered grace without acquiring a pin or a walking edge.
    # 旧链接指向已定位的赐福，旧编号不会增加图钉或步行路线。
    for key, target in aliases.items():
        row = rows[key]
        if ((target not in new and target not in names) or not graces[target][3]
                or key in endpoints or graces[key][3] or row["position"]
                or row["note"]["kind"] != "catalog" or row["name"] != rows[target]["name"]
                or row["note"]["layer"] != rows[target]["position"]["layer"]):
            raise ValueError(f"Invalid grace alias: {key}")
        note = {"kind": "catalog", "layer": row["note"]["layer"], "seeAlso": target}
        if row["area"] != rows[target]["area"]:
            note["seeAlsoArea"] = rows[target]["area"]
        row["note"] = note


def project_placements(registries, catalog, plan, images, crossings):
    """Apply reviewed map registrations to the in-memory player edition.
    将已核准的底图与地点位置写入内存中的玩家版本。
    """
    guide = registries["player-guide"]
    assets = plan["assets"]
    if (plan["schema"] != "grace-placements@1" or assets.keys() != guide["assets"].keys()
            or plan["snapshotId"] != guide["snapshotId"] or plan["rulesVersion"] != guide["rulesVersion"]):
        raise ValueError("Mismatched grace placement review")
    for layer, receipt in assets.items():
        before, after = receipt["original"], receipt["adjusted"]
        if (guide["assets"][layer] not in (before, after) or before[:3] != after[:3]
                or sha256(images[before[0]]).hexdigest() != receipt["imageDigest"]):
            raise ValueError(f"Unrecognized map image or crop: {layer}")
        guide["assets"][layer] = after.copy()
    _place_graces(guide, catalog["graces"], plan, crossings)
    sites = registries["player-sources"]["sites"]
    for source in catalog["sources"]:
        for site in source["sites"]:
            original = sites[site["siteId"]]
            pixel = original.get("caravanPixel", original.get("patrolPixel", original["pixel"]))
            _place(site, assets, original["panel"], pixel, pixel)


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
        # Retain ambiguity without exporting identifiers that are absent from the catalog.
        # 只登记旧记录是否有歧义，不对外发送已经排除的地点编号。
        approved = {site["siteId"] for site in source["sites"]}
        kept = [name for name in old["sites"] if name in approved]
        sources[key] = {"sites": kept,
                        "rewards": [{"item": row["item"]} for row in old["rewards"] if row["item"] in source["items"]]}
        if len(kept) != len(old["sites"]):
            sources[key]["incomplete"] = True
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
    # Both levers use tower coordinates. The platform is modeled at the bottom even on descent.
    # 两根拉杆都用塔内坐标。下行时，平台模型的原点也在底层。
    levers = lift["levers"]
    points = [lever["point"] for lever in levers]
    if (type(lift.get("ascend")) is not bool or len(points) != 2 or
            any(len(p) != 3 or not all(type(v) in (int, float) and isfinite(v) for v in p) for p in points)):
        raise ValueError("Invalid tower lift")
    lower, upper = sorted(points, key=lambda p: p[1])
    if upper[1] == lower[1] or abs(lower[1] - lift["platform"]["point"][1]) > 1:
        raise ValueError("Unresolved lift landing")
    return lower if lift["ascend"] else upper


def _gap(gap):
    data = _pick(gap, "reason", "detail")
    if gap.get("mechanism"):
        mechanism = gap["mechanism"]
        data["mechanism"] = _pick(mechanism, "kind", "flag", "stoneswordKeys")
        if mechanism["kind"] == "towerLift":
            data["mechanism"]["recall"] = _recall(mechanism)
            if not mechanism["ascend"]:
                data["mechanism"]["ascend"] = False
    return data


# In m30_07_00_00, initialization calls 26 and 27 share one flag. Only the statue spends a key.
# 威达姆地下墓地的第 26、27 号初始化指令共用标记。只有雕像会消耗一把钥匙。
_WYNDHAM_INPUTS = {
    "scene": "6b0911af4a83b0da0033189e6ae172fa738574f4784208016ceb4398da20a93b",
    "events": "2bb4ce1602386096611920c2b407cac09e08d39b75ab5681e2cf5666ea2f9fa6",
    "common": "f4f98def2012450ede4e7235fb312fea6d4cfd0e324d59905e3d379ab48ea799",
}
_WYNDHAM_FLAG = 30070570
_WYNDHAM_PAIR = (
    ("wyndhamStatue", "statue", 30071570, 90005620),
    ("wyndhamSeal", "seal", 30071573, 90005621),
)


def _player_gaps(receipt):
    gaps = receipt.get("gaps", [])
    projected = [_gap(gap) for gap in gaps]
    pair = []
    for index, gap in enumerate(gaps):
        actor = gap.get("mechanism")
        if not actor:
            continue
        if actor.get("flag") == _WYNDHAM_FLAG or any(
            actor["kind"] == kind or actor.get("entity") == entity for kind, _, entity, _ in _WYNDHAM_PAIR
        ):
            pair.append(index)
    if not pair:
        return projected
    if (len(pair) != 2 or pair[1] != pair[0] + 1 or receipt.get("map") != "m30_07_00_00"
            or receipt.get("endMap") != "m30_07_00_00" or receipt.get("crossMap")):
        raise ValueError("Invalid Wyndham statue and fog pairing")
    for index, (kind, stage, entity, event) in zip(pair, _WYNDHAM_PAIR, strict=True):
        gap = gaps[index]
        actor = gap["mechanism"]
        expected = {**_WYNDHAM_INPUTS, "kind": kind, "stage": stage, "entity": entity}
        if stage == "statue":
            expected["stoneswordKeys"] = 1
        elif "stoneswordKeys" in actor:
            raise ValueError("Unexpected key cost at Wyndham fog")
        if "event" in actor:
            expected["event"] = event
        if "flag" in actor:
            expected["flag"] = _WYNDHAM_FLAG
        if gap.get("reason") != "switch_door" or any(
            actor.get(k) != v or type(actor[k]) is not type(v) for k, v in expected.items()
        ):
            raise ValueError(f"Unverified Wyndham seal: {kind}")
        projected[index]["mechanism"]["flag"] = _WYNDHAM_FLAG
    return projected


# Keep only measured landing positions in the player package. A gap alone has no shape.
# 玩家包只保留核对过的落脚点。两段地面之间的空隙本身没有路线。
def _footholds(stones, before, after):
    legs = stones.get('legs')
    start = before['points'][-1]
    if not isinstance(legs, list) or not legs or start != stones.get('departure'):
        raise ValueError("Invalid foothold origin")
    points = []
    for leg in legs:
        end = leg.get('point')
        if (not isinstance(end, list) or len(end) != 3 or end == start
                or not all(type(v) in (int, float) and isfinite(v) for v in end)):
            raise ValueError("Invalid foothold position")
        # Each measurement is rounded independently to the nearest centimetre.
        # 复核记录分别把每一步的距离和高差四舍五入到厘米。
        values = (dist(start, end), dist(start[::2], end[::2]), end[1] - start[1])
        for key, value in zip(('distance', 'run', 'rise'), values, strict=True):
            n = leg.get(key)
            if type(n) not in (int, float) or not isclose(value, n, rel_tol=0, abs_tol=.00501):
                raise ValueError(f"Invalid foothold {key}")
        points.append(end)
        start = end
    # A survey may extend onto the next span. Remove only an exact, ordered overlap.
    # 测量有时延伸到下一段地面。只有重叠部分的顺序和坐标完全相同，才能合并。
    ground = after["points"]
    for overlap in range(min(len(points), len(ground)), 0, -1):
        if points[-overlap:] == ground[:overlap]:
            return points[:len(points) - overlap + 1]
    raise ValueError("Invalid final landing")


def player_trace(route, frames=None):
    receipt = route["receipt"]
    guide = route["guide"]
    if receipt.get("approachOnly") or not guide.get("steps"):
        raise ValueError(f"Incomplete player walk: {route['id']}")
    result = {**_pick(route, "schema", "version", "id", "origin"),
              "parts": [{"points": part["points"]} for part in route["parts"]],
              "guide": _pick(guide, "steps", "labels", "levels", "length", "relief"),
              "receipt": {**_pick(receipt, "start", "end", "crossMap"),
                          "gaps": _player_gaps(receipt)}}
    if receipt.get("crossMap"):
        for part, tile in zip(result["parts"], receipt["partMaps"], strict=True):
            part["frame"] = route_frame(frames or {}, tile)
    for index, gap in enumerate(receipt.get("gaps", [])):
        # Offsets separate local frames. Retain the transfer, never interpolate between maps.
        # 坐标偏移表示两端属于不同场景。保留换段说明，不在两个场景之间连线。
        if "stones" not in gap or any(gap.get("frameOffset", ())):
            continue
        if gap.get("reason") != "stone_steps" or index + 1 >= len(result["parts"]):
            raise ValueError("Unexpected foothold sequence")
        before, after = result["parts"][index:index + 2]
        if before.get("frame") != after.get("frame"):
            continue
        result["receipt"]["gaps"][index]["footholds"] = _footholds(gap["stones"], before, after)
    if receipt.get("bridgeStop"):
        result["receipt"]["bridgeStop"] = _pick(receipt["bridgeStop"], "grace")
    if route.get("returnParts"):
        result["returnParts"] = [{"points": part["points"]} for part in route["returnParts"]]
    if route.get("retrace"):
        result["retrace"] = _pick(route["retrace"], "steps", "labels", "length")
    return result
