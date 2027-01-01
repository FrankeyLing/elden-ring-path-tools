"""Project verified terrain and seal conditions before removing the navigation meshes.
在移除导航面之前，提取已核验的地形和封印条件。
"""

from itertools import pairwise
from math import cos, dist, isfinite, radians, sin
from pathlib import Path
from typing import NamedTuple

from scripts.pickup_arcade import arcade_meshes
from scripts.pickup_branches import bind_passages, index_outlets
from scripts.pickup_ground import bind_ground
from scripts.pickup_moat import bind_moat
from scripts.snapshot_reader import DIGEST, content_digest, read_manifest
from scripts.surveyed_pickups import belurat_stair, bind_descents
from scripts.waypoints import _PICKUP_OUTLETS


class _Seal(NamedTuple):
    flag: int
    center: tuple[float, float, float]
    rotation: tuple[float, float, float]

    locked_from: int = 0
    opposite: str | None = None

    def requirements(self, side):
        flag = f"flag:{self.flag}"
        if not self.locked_from:
            return flag, flag
        # The key can open a door from the hall. From inside it must already be open.
        # 走廊一侧可以用钥匙开门，从房内返回时门必须已经打开。
        return (flag, self.opposite) if side == self.locked_from else (self.opposite, flag)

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

    def crossings(self, points):
        for i, ((x, y, z), (u, v, w)) in enumerate(pairwise(self.local_points(points))):
            if (z <= 0) == (w <= 0):
                continue
            fraction = z / (z - w)
            if abs(x + (u - x) * fraction) < 2 and -1 < y + (v - y) * fraction < 4:
                yield i, 1 if z > 0 else -1


# Pin the normalized private input, without including scene measurements in the tool.
# 公开工具只登记私有输入规范化后的摘要，场景测量值留在资料仓。
REVIEW_DIGEST = "1e32b57abb224340167d163a94ba70f60da47f230b1fbc4ba97ba7040db22800"


def _vector(values):
    if (not isinstance(values, list) or len(values) != 3
            or not all(type(v) in (float, int) and isfinite(v) for v in values)):
        raise ValueError("Invalid seal coordinates or rotation")
    return tuple(values)


class WalkReview(NamedTuple):
    seals: dict[str, tuple[_Seal, ...]]
    impact: dict[str, tuple[str, str]]
    impact_prefix: str
    return_floors: dict[str, str]
    digest: str
    pickups: dict
    stationary: dict
    encounters: dict
    departures: dict[str, str]
    shared_paths: dict | None = None

    @classmethod
    def read(cls, path: Path, snapshot: str):
        data = read_manifest(path)
        if data.get("schema") != "walk-review@2" or data.get("snapshotId") != snapshot:
            raise ValueError("Walk review does not match the snapshot")
        if content_digest(data) != REVIEW_DIGEST:
            raise ValueError("Walk review changed since approval")
        seals = {}
        for mesh, rows in data["seals"].items():
            for row in rows:
                side = row.get("lockedFrom")
                if "lockedFrom" in row and (type(side) is not int or side not in (-1, 1)):
                    raise ValueError("Invalid locked side of door")
                if "opposite" in row:
                    other = row["opposite"]
                    if (not side or not isinstance(other, str) or not other
                            or other.strip() != other or other == f"flag:{row['flag']}"):
                        raise ValueError("Invalid opposite door condition")
            seals[mesh] = tuple(_Seal(row["flag"], _vector(row["center"]), _vector(row["rotation"]),
                                      row.get("lockedFrom", 0), row.get("opposite")) for row in rows)
        impact = {row["mesh"]: (row["map"], state) for state, row in data["impact"].items()}
        returns = data["returns"]
        floors = returns.get("floors")
        if (not seals or not all(seals.values()) or len(impact) != 2 or set(data["impact"]) != {"intact", "crater"}
                or not isinstance(floors, dict) or not DIGEST.fullmatch(returns["digest"])
                or any(not key.startswith("grace-") or not isinstance(floor, str) or not floor.strip()
                       for key, floor in floors.items())):
            raise ValueError("Incomplete walk review")
        prefixes = {mid.rpartition("_")[0] for mid, _ in impact.values()}
        if len(prefixes) != 1 or "" in prefixes:
            raise ValueError("Impact variants must share a map")
        pickups, stationary = data.get("pickups", {}), data.get("stationary", {})
        if not isinstance(pickups, dict) or not isinstance(stationary, dict):
            raise ValueError("Invalid pickup reviews")
        pickups = bind_descents(pickups, data.get("descents", {}))
        pickups = bind_ground(pickups, data.get("pickupGround"))
        pickups = bind_moat(pickups, data.get("pickupMoat"))
        pickups = bind_passages(pickups)
        encounters = data.get("encounters", {})
        if not isinstance(encounters, dict) or any(not k.startswith("walk-") for k in encounters):
            raise ValueError("Invalid encounter routes")
        departures = data.get("departures", {})
        if not isinstance(departures, dict) or not all(
                k.startswith("walk-") and isinstance(v, str) and v.startswith("grace-")
                for k, v in departures.items()):
            raise ValueError("Invalid pickup departures")
        return cls(seals, impact, prefixes.pop() + "_", floors, returns["digest"],
                   pickups, stationary, encounters, departures, data.get("sharedPaths"))


def _encounter_steps(route, record):
    # An arena occupies a stretch of the bridge. Apply its flag only on the reviewed edges,
    # in either direction. A route that ends by entering the fight has its own receipt.
    # 战场占据一段桥面。只有沿任一方向经过核准区间才检查战斗条件，前往战场的路线另有凭据。
    if not isinstance(record, dict) or record.get("digest") != content_digest(route):
        raise ValueError(f"Encounter route changed: {route['id']}")
    spans = record.get("spans")
    if not isinstance(spans, list) or not spans:
        raise ValueError("Missing encounter spans")
    points = [part["points"] for part in route["parts"]]
    for span in spans:
        if not isinstance(span, list) or len(span) != 4 or any(type(x) is not int for x in span):
            raise ValueError("Invalid encounter span")
        flag, part, first, last = span
        if flag <= 0 or not 0 <= part < len(points) or not 0 <= first < last < len(points[part]):
            raise ValueError("Encounter outside track")
        offset = sum(map(len, points[:part]))
        for a in range(offset + first, offset + last):
            yield [f"flag:{flag}", a, a + 1]
            yield [f"flag:{flag}", a + 1, a]


def _collect_conditions(route, restrictions, review, required=()):
    # Several maps share coordinates. A seal only applies to a matching navigation mesh.
    # 多个世界会复用坐标，所以每个门洞都必须绑定到对应的导航面。
    key = route["id"]
    flags = set(required)
    # Old pickup and grace walks carry the same gate receipt as newly surveyed crossings.
    # 原有取物路线、赐福路线和新增通道共用同一份铁闸凭据。
    for gate in route.get("receipt", {}).get("portcullis", ()):
        if (gate.get("entity"), gate.get("lever")) != (10001500, 10001501):
            raise ValueError(f"Unknown portcullis: {key}")
        flags.add("stormveil:portcullis-open")
    terrain = set()
    thresholds = []
    # The intact stair matters only on descent. Walking between pickups below it needs no confirmation.
    # 只有从完整楼梯落下时才需要确认。下层取物点之间的步行不会经过楼梯。
    if belurat_stair(route) and key in review.pickups:
        gate = "belurat:first-stairs-intact"
        end = len(route["parts"][0]["points"])
        flags.add(gate)
        thresholds.append([gate, end - 1, end])
    # Attach the victory flag to the gap itself. A branch before the gate stays accessible.
    # 战斗条件只绑定跨过雾门的那一步，在门前转弯的路线可以直接走。
    battle = review.pickups.get(key, {}).get("battlePassage")
    if battle:
        # Victory enables the action on the battlefield side. Return trips cross an already open door.
        # 战胜首领后可以从战场侧推门。返程必须核实这扇门已经打开。
        end = 0
        gaps = route["receipt"]["gaps"]
        for i, (gap, stamp) in enumerate(zip(gaps, battle["stamps"], strict=True)):
            end += len(route["parts"][i]["points"])
            label = "returnThreshold" if "opened" in stamp else "returnArena"
            if gap.get(label) != stamp:
                raise ValueError(f"Missing battle threshold: {key}")
            gate = f"flag:{stamp['victory']}"
            flags.add(gate)
            thresholds.extend(([gate, end - 1, end], [gate, end, end - 1]))
            if "opened" in stamp:
                thresholds.append([f"flag:{stamp['opened']}", end, end - 1])
    exit_stamp = review.pickups.get(key, {}).get("openedExit")
    if exit_stamp:
        # The door can be pushed from outside. A return inside the nave need not cross it.
        # 玩家可以从门外推门。教堂内的行程只在朝外跨过正门时检查开门记录。
        gap, = route["receipt"]["gaps"]
        if (gap.get("returnThreshold") != exit_stamp or exit_stamp["opened"] != 2051458560
                or gap.get("mechanism", {}).get("flag") != exit_stamp["opened"]):
            raise ValueError(f"Unbound cathedral exit: {key}")
        end = len(route["parts"][0]["points"])
        thresholds.append([f"flag:{exit_stamp['opened']}", end, end - 1])
    well = review.pickups.get(key, {}).get("wellDoor")
    if well:
        # A trip between two swamp sites can stay on the same side of the locked door.
        # 在毒沼内两处取物点之间移动时，路线可以全程留在门内。
        entry = well["threshold"]
        if (entry["flag"] != 20008562 or route["receipt"]["gaps"][1].get("returnThreshold") != entry):
            raise ValueError(f"Unbound well threshold: {key}")
        gate = f"flag:{entry['flag']}"
        end = sum(len(p["points"]) for p in route["parts"][:2])
        flags.add(gate)
        thresholds.extend(([gate, end - 1, end], [gate, end, end - 1]))
    arena = review.pickups.get(key, {}).get("arenaExit")
    if arena:
        gate = f"flag:{arena['flag']}"
        end = len(route["parts"][0]["points"])
        flags.add(gate)
        thresholds.extend(([gate, end - 1, end], [gate, end, end - 1]))
    offset = 0
    for part in route["parts"]:
        # A surveyed landing has no navigation face. Keep its point indices without inventing a gate.
        # 实测落脚面没有导航面编号。保留沿途点序，避免把别处的门禁套到这里。
        if "surface" in part:
            if (not offset or part.keys() != {"points", "surface"}
                    or not review.pickups.get(key, {}).get("measuredFloor")
                    or part["surface"] != route["receipt"]["interaction"]["support"]["survey"]):
                raise ValueError(f"Unbound measured surface: {key}")
            offset += len(part["points"])
            continue
        meshes = arcade_meshes(route) if "arcade" in part else {face[0] for face in part["faces"]}
        for mesh in meshes & review.seals.keys():
            for seal in review.seals[mesh]:
                for index, side in seal.crossings(part["points"]):
                    forward, backward = seal.requirements(side)
                    if forward:
                        flags.add(forward)
                    if not seal.locked_from:
                        break
                    # Use the same flat point order as the player. Turning before a door avoids it.
                    # 沿用客户端各段依次展开的点序。门前转弯时就不会误算过门。
                    if key in review.return_floors:
                        raise ValueError(f"One-sided door needs a separate return: {key}")
                    if key.startswith("walk-"):
                        a = offset + index
                        if forward:
                            thresholds.append([forward, a, a + 1])
                        if backward:
                            thresholds.append([backward, a + 1, a])
        offset += len(part["points"])
        terrain.update(meshes & review.impact.keys())
    # An arena exit can sit between two traces. Only check the recorded threshold on the same mesh.
    # 战场出口可能正好处于两段轨迹之间。只核对同一地面上有过门记录的门槛。
    for i, gap in enumerate(route.get("receipt", {}).get("gaps", ())):
        if gap.get("reason") != "encounter_gate":
            continue
        before, after = route["parts"][i:i + 2]
        mesh = before["faces"][-1][0]
        if mesh != after["faces"][0][0]:
            continue
        for seal in review.seals.get(mesh, ()):
            if seal.locked_from or not any(seal.crossings((before["points"][-1], after["points"][0]))):
                continue
            action = gap.get("mechanism") or {}
            gate, control = action.get("gate", {}), action.get("control", {})
            if (control.get("call") != 9005811 or not gate.get("entity")
                    or control.get("args", [])[:2] != [seal.flag, gate["entity"]]
                    or _vector(gate.get("point")) != seal.center):
                raise ValueError(f"Conflicting arena exit: {key}")
            flags.add(f"flag:{seal.flag}")
    if key in review.encounters:
        # A surveyed fight may cover a one-sided fog gate. Keep each directed requirement once.
        # 战场范围可能覆盖单向雾门。同一通行条件在每个方向上只登记一次。
        for step in _encounter_steps(route, review.encounters[key]):
            flags.add(step[0])
            if step not in thresholds:
                thresholds.append(step)
    if thresholds:
        restrictions.setdefault("thresholds", {})[key] = sorted(thresholds)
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


def _return_anchors(proof, *, leaving):
    """Visit the reversible suffix from the pickup, or prefix from the grace.
    从取物点倒查可折返的末段，或从赐福查找可以原路返回的前段。
    """
    if not proof["canDepart"]:
        return
    spans = []
    for i, part in enumerate(proof["parts"]):
        for j, anchor in enumerate(part["anchors"]):
            reverse = part["reverse"] if j else i > 0 and proof["links"][i - 1]["reverse"]
            spans.append(((part["floor"], anchor) if anchor else None, reverse))
    # The first point identifies the origin. Even a visible overlap there is not a branch.
    # 第一处步点代表出发赐福，不能据此在两条路线之间转向。
    if leaving:
        for steps, (pin, reverse) in enumerate(reversed(spans[1:])):
            if pin:
                yield pin, steps
            if not reverse:
                return
    else:
        for steps, (pin, reverse) in enumerate(spans[1:], 1):
            if not reverse:
                return
            if pin:
                yield pin, steps


def _outlet_index(book, proofs):
    """Keep only the signed junctions of registered one-way crossings.
    仅索引已登记单向通道上的有效交接点。
    """
    by_origin = {}
    for key in _PICKUP_OUTLETS.keys() & book["routes"].keys():
        origin = book["routes"][key][0]
        stops = by_origin.setdefault(origin, {})
        for part in proofs[key]["parts"]:
            for anchor in part["anchors"]:
                if anchor:
                    stops.setdefault((part["floor"], anchor), set()).add(key)
    return by_origin


def _shared_outlets(tails, direct, routes, conditions):
    """Reach a signed outlet by following one other pickup's reversible tail.
    沿另一条取物路线可折返的末段接入已核验的出口。
    """
    # Both turns must follow the last one-way step. Keep existing returns and use
    # at most one helper. The player rechecks each stop and direction.
    # 两处交接点都须在最后一次单向动作之后。只借用一条支路，保留原返程。
    # 玩家选点后，规划器会重新核对每个交接点和通行方向。
    def unrestricted(key):
        return not any(conditions.get(group, {}).get(key) for group in ("gates", "terrain", "thresholds"))

    available = {key for key in direct if unrestricted(key) and all(map(unrestricted, routes[key]))}
    choices = {}
    for group in tails.values():
        witness = min(((steps, key) for key, steps in group if key in available), default=None)
        if witness is None:
            continue
        offset, helper = witness
        for key, steps in group:
            if key not in routes and unrestricted(key):
                score = steps + offset, helper
                choices[key] = min(score, choices.get(key, score))
    return {key: [helper] for key, (_, helper) in choices.items()}


def _return_via(catalog, proofs, one_way, conditions, *, outlets=None):
    """Index candidate detours without granting permission to traverse them.
    索引只标明可供核对的绕行路线。玩家选点后才逐步核验通行许可。
    """
    groups = {}
    for source in catalog["sources"]:
        for site in source["sites"]:
            access = site["access"]
            if access["level"] == "walk":
                scope = access["origin"], site["position"]["layer"]
                groups.setdefault(scope, set()).add(access["routeId"])

    result = {}
    for (origin, _), walks in groups.items():
        tails = {}
        for key in walks & one_way:
            for pin, steps in _return_anchors(proofs[key], leaving=True):
                tails.setdefault(pin, []).append((key, steps))
        if not tails:
            continue
        candidates = {}
        for helper in walks:
            terrain = conditions["terrain"].get(helper)
            gates = tuple(conditions["gates"].get(helper, ()))
            doors = tuple(tuple(step) for step in conditions.get("thresholds", {}).get(helper, ()))
            for pin, steps in _return_anchors(proofs[helper], leaving=False):
                for key, offset in tails.get(pin, ()):
                    if key == helper or (terrain and conditions["terrain"].get(key, terrain) != terrain):
                        continue
                    # Retain one short witness per access policy. The planner measures the actual spans.
                    # 每组通行条件只保留一条步点较少的证据路线，实际里程由规划器按路段复算。
                    choices = candidates.setdefault(key, {})
                    policy = terrain, gates, doors
                    score = steps + offset, helper
                    choices[policy] = min(score, choices.get(policy, score))
        for key, choices in candidates.items():
            result[key] = sorted({helper for _, helper in choices.values()})
        # A one-way crossing does not need a reversible prefix. The pickup must reach
        # the exact junction without undoing any drop. The player checks the active edge.
        # 单向通道从交接点往前走。取物后须能走回交接点且不逆跳，播放器会核对出口是否开放。
        direct = set()
        for pin, helpers in (outlets or {}).get(origin, {}).items():
            for key, _ in tails.get(pin, ()):
                result[key] = sorted(helpers.union(result.get(key, ())))
                direct.add(key)
        if direct:
            result.update(_shared_outlets(tails, direct, result, conditions))
    return result


def _shared_threshold(origin, record, walks, limited, rules, proofs):
    # Only a two-way gate shared by these exact walks can use this group.
    # 只有同一道门两侧都能通行且凭据相同的路线才能共用这组索引。
    gate = record.get("gate")
    keys = sorted(limited.intersection(walks))
    if (set(record) != {"scope", "gate", "paths", "evidence"} or not isinstance(gate, str)
            or not gate or not keys or not proofs or not set(keys).issubset(proofs)):
        raise ValueError(f"Missing threshold evidence: {origin}")
    approved = []
    for key in keys:
        proof = proofs[key]
        marks = rules.get("thresholds", {}).get(key)
        if (proof["routeId"] != key or not proof["canDepart"] or not isinstance(marks, list) or len(marks) != 2
                or rules["gates"].get(key) != [gate] or key in rules["terrain"]
                or key in rules.get("returns", {}) or key in rules.get("returnVia", {})
                or not all(p["reverse"] for p in proof["parts"])
                or not all(link["forward"] and link["reverse"] for link in proof["links"])):
            raise ValueError(f"Different pickup gate: {key}")
        doors = [i for i, link in enumerate(proof["links"]) if link["kind"] == "switch_door"]
        if len(doors) != 1 or len(proof["parts"]) != len(proof["links"]) + 1:
            raise ValueError(f"Ambiguous pickup gate: {key}")
        point = sum(len(p["anchors"]) for p in proof["parts"][:doors[0] + 1])
        if marks != [[gate, point - 1, point], [gate, point, point - 1]]:
            raise ValueError(f"One-sided pickup gate: {key}")
        approved.append([key, proof, marks])
    return keys, [approved, record["paths"]]


def _path_groups(groups):
    """Review a grace's approach and each independent floor separately.
    分别审核从赐福出发的路线和每片独立地面上的步道。
    """
    if not isinstance(groups, dict):
        raise ValueError("Invalid shared pickup groups")
    slots = {}
    for origin, records in groups.items():
        if not isinstance(records, list):
            records = [records]
        if not records:
            raise ValueError(f"Empty shared pickup group: {origin}")
        for record in records:
            if not isinstance(record, dict):
                raise ValueError(f"Invalid shared pickup group: {origin}")
            landing = record.get("landing") if record.get("scope") == "landing" else None
            if record.get("scope") == "landing" and (not isinstance(landing, str) or not landing):
                raise ValueError(f"Invalid landing roster: {origin}")
            if (origin, landing) in slots:
                raise ValueError(f"Duplicate shared pickup group: {origin}")
            slots[origin, landing] = record
    return slots


def _append_paths(result, origin, keys, rows):
    # Rebase local indices only after validation. No helper may reference another scene.
    # 每组单独验收后再按前组长度调整编号，避免岔路索引指向其他场景。
    entry = result.setdefault(origin, {"keys": [], "paths": []})
    if set(keys).intersection(entry["keys"]):
        raise ValueError(f"Overlapping shared pickup groups: {origin}")
    offset = len(entry["keys"])
    entry["keys"].extend(keys)
    entry["paths"].extend([[offset + n for n in refs] for refs in rows])


_APPROACH_MECHANISMS = {"ladder", "event_lift", "paired_lift", "switch_door", "spirit_spring"}
_APPROACH_STEPS = {"native_transfer", "stone_steps"}


def register_landings(review, catalog, proofs):
    """Register the final walkable floor without granting a walk from its grace.
    登记最后一段可步行的地面，原赐福不接入这片步道。
    """
    groups = review.shared_paths
    if groups is None:
        return
    selected = {}
    blocked = review.pickups.keys() | review.stationary.keys() | review.departures.keys()
    for (origin, _), row in _path_groups(groups).items():
        if row.get("scope") != "landing":
            continue
        keys = row.get("keys")
        unverified = row.get("approach") == "unverified"
        fields = {"scope", "landing", "keys", "paths", "evidence"}
        prefix = row.get("prefix")
        if unverified:
            fields.add("approach")
            if prefix is not None:
                fields.add("prefix")
                if (not isinstance(prefix, list) or not all(isinstance(k, str) for k in prefix)
                        or not _APPROACH_MECHANISMS.intersection(prefix)
                        or set(prefix) - _APPROACH_MECHANISMS - _APPROACH_STEPS):
                    raise ValueError(f"Invalid landing approach: {origin}")
        if (set(row) != fields
                or not isinstance(keys, list) or not keys or keys != sorted(set(keys))
                or not row["landing"] or not set(keys) <= proofs.keys() or set(keys) & (blocked | selected.keys())):
            raise ValueError(f"Invalid landing roster: {origin}")
        for key in keys:
            proof = proofs[key]
            parts, links = proof["parts"], proof["links"]
            # The guide may include an unverified approach. Never infer a crossing from its last floor.
            # 攻略会保留尚未核实的前段。最后一段地面可走，不能据此接通前段。
            if unverified:
                # Match the entire prefix before omitting it from the final floor.
                # 先核对前段全部动作，再从最后一片地面开始规划。
                kinds = [link["kind"] for link in links]
                approach = (len(keys) >= 2 and all(link["forward"] for link in links)
                            and (kinds == prefix if prefix else set(kinds) <= _APPROACH_STEPS))
            else:
                approach = links and links[-1]["kind"] == "portal" and links[-1]["forward"] and not links[-1]["reverse"]
            if (proof["routeId"] != key or not proof["canDepart"] or not links or len(parts) != len(links) + 1
                    or not parts[-1]["reverse"] or len(parts[-1]["anchors"]) < 2
                    or parts[-1]["anchors"][0] != row["landing"] or not parts[-1]["anchors"][-1] or not approach):
                raise ValueError(f"Unverified landing: {key}")
            selected[key] = origin, row["landing"], unverified
    if not selected:
        return
    # Check all rewards before changing a shared stance. A missing route must leave the catalog intact.
    # 同站位的奖励须全部核对通过才更新目录，缺少轨迹时保留原始登记。
    bindings = []
    missing = set(selected)
    for source in catalog["sources"]:
        for site in source["sites"]:
            access = site["access"]
            if access["level"] == "local" or "landing" in access or "approach" in access:
                raise ValueError("Unreviewed local pickup")
            key = access["routeId"]
            if key in selected:
                origin, landing, unverified = selected[key]
                if access["origin"] != origin or access["level"] != "recorded":
                    raise ValueError(f"Changed landing source: {origin}")
                missing.discard(key)
                bindings.append((access, landing, unverified))
    if missing:
        raise ValueError(f"Missing landing sites: {sorted(missing)}")
    for access, landing, unverified in bindings:
        access.update(level="local", landing=landing)
        if unverified:
            access["approach"] = "unverified"


def _shared_paths(review, catalog, rules, *, proofs=None, outlets=None):
    """Bind a compact path index to the original walks and their complete access policy.
    逐条核对共用路线索引引用的取物轨迹和通行条件。
    """
    groups = review.shared_paths
    if groups is None:
        return {}
    slots = _path_groups(groups)
    walks_by_group = {slot: {} for slot in slots}
    landings = {}
    for source in catalog["sources"]:
        for site in source["sites"]:
            access = site["access"]
            origin = access["origin"]
            if origin not in groups or access["level"] not in ("walk", "local"):
                continue
            slot = (origin, access.get("landing"))
            if access["level"] == "local":
                if not slot[1] or slot not in slots:
                    raise ValueError("Mismatched pickup landing")
                landings.setdefault(slot, []).append([source["sourceId"], site])
            elif slot[1] is not None:
                raise ValueError("Unreviewed local pickup")
            elif slot not in slots:
                continue
            walks_by_group[slot][access["routeId"]] = site["position"]["layer"]
    result = {}
    one_way = set(rules["oneWay"])
    via = rules.get("returnVia", {})
    limited = set(rules["gates"]) | rules["terrain"].keys() | rules.get("thresholds", {}).keys()
    for slot, record in slots.items():
        origin, _ = slot
        # A changed helper, new one-way branch or conditional path needs a fresh survey.
        # 辅助路线发生变化、新增单向支路或出现门禁时，必须重新复核整组。
        walks = walks_by_group[slot]
        starts = one_way.intersection(walks)
        helpers = set().union(*(via.get(k, ()) for k in starts))
        if record.get("scope") == "landing":
            # The signed record covers the whole trace. Only the last reversible span is indexed.
            # 审核记录绑定整条轨迹，索引只引用最后一段双向地面。
            keys = sorted(walks)
            if (not keys or keys != record["keys"] or starts or limited.intersection(keys)
                    or via.keys() & walks.keys() or rules["returns"].keys() & walks.keys()):
                raise ValueError(f"Invalid local pickup group: {origin}")
            bindings = sorted(landings[slot], key=lambda pair: pair[1]["siteId"])
            if any(site["access"].get("approach") != record.get("approach") for _, site in bindings):
                raise ValueError(f"Changed pickup approach: {origin}")
            approved = [bindings, [proofs[k] for k in keys], record["paths"]]
            if "prefix" in record:
                approved.append(record["prefix"])
        elif record.get("scope") == "threshold":
            if starts:
                raise ValueError(f"One-way pickup at threshold: {origin}")
            keys, approved = _shared_threshold(origin, record, walks, limited, rules, proofs)
        elif record.get("scope") in ("reversible", "openedExit"):
            # A door with a working handle outside grants an exit only after it has opened.
            # 正门只能从外面推开，向外跨过门槛时必须核对开门记录。
            keys = sorted(walks)
            exits = {k for k in keys if "openedExit" in review.pickups.get(k, {})}
            if record["scope"] == "openedExit":
                rows = {k: review.pickups[k] for k in sorted(exits)}
                if (content_digest(rows) != "4cd181d724f1ef997446a36fef1052822f5c0fee2d918aea82a32e763c37280a"
                        or rules["returns"].keys() & walks.keys()
                        or (rules["terrain"].keys() | rules["gates"].keys()) & walks.keys()
                        or any(rules["thresholds"].get(k) != [["flag:2051458560", 3, 2]] for k in exits)):
                    raise ValueError(f"Changed cathedral exit: {origin}")
            elif exits:
                raise ValueError(f"Missing exit policy: {origin}")
            if (not keys or starts or limited.intersection(keys) != exits or via.keys() & walks.keys()
                    or set(record) != {"paths", "evidence", "scope"} or not proofs
                    or not walks.keys() <= proofs.keys()):
                raise ValueError(f"Invalid reversible pickup group: {origin}")
            for key in keys:
                proof = proofs[key]
                if (proof["routeId"] != key or not proof["canDepart"]
                        or not all(p["reverse"] for p in proof["parts"])
                        or not all(p["forward"] and p["reverse"] for p in proof["links"])):
                    raise ValueError(f"Incomplete reversible pickup proof: {key}")
            approved = [[[k, proofs[k], review.pickups.get(k)] for k in keys], record["paths"]]
            if exits:
                for row in approved[0]:
                    row.append(rules["thresholds"].get(row[0]))
        elif limited.intersection(walks) or not starts or not helpers:
            raise ValueError(f"Invalid shared pickup group: {origin}")
        elif record.get("scope") in ("catalog", "outlet", "guardedOutlet", "mixedOutlet"):
            # A complete group includes ordinary two-way paths and landings with no way out.
            # Bind each to its rebuilt proof, any changed survey and the exact return policy.
            # 整组索引包含普通双向路和无出口站位。逐条绑定重建凭据、复测记录和返程规则。
            keys = sorted(walks)
            if (set(record) != {"paths", "evidence", "scope"} or not proofs or not walks.keys() <= proofs.keys()
                    or any(proofs[k]["routeId"] != k for k in keys)):
                raise ValueError(f"Incomplete pickup proofs: {origin}")
            approved = [[k, proofs[k], review.pickups.get(k), k in starts, via.get(k)] for k in keys]
            if record["scope"] == "mixedOutlet":
                # Replay all eligible turns, including walks that can reach both an item and a crossing.
                # 对整组重算交接点，保留同一条步道通往取物支路和单向通道的两种走法。
                crossings = helpers - walks.keys()
                if (not crossings or not helpers & walks.keys() or not crossings <= _PICKUP_OUTLETS.keys()
                        or crossings & (limited | rules["returns"].keys())):
                    raise ValueError(f"Invalid mixed pickup outlet: {origin}")
                sites = [site for source in catalog["sources"] for site in source["sites"]
                         if site["access"]["routeId"] in walks]
                expected = _return_via({"sources": [{"sites": sites}]}, proofs, starts, rules, outlets=outlets)
                if expected != {key: via[key] for key in keys if key in via}:
                    raise ValueError(f"Changed mixed pickup outlets: {origin}")
                signed = [[k, _PICKUP_OUTLETS[k]] for k in sorted(crossings)]
                approved = [approved, signed, record["paths"]]
            elif record["scope"] in ("outlet", "guardedOutlet"):
                # A crossing remains a one-way exit. Only pickup tracks may be branch helpers.
                # 赐福通道仍是单向出口，岔路索引只能引用取物轨迹。
                pins = (outlets or {}).get(origin, {})
                guarded = record["scope"] == "guardedOutlet"
                if not helpers <= _PICKUP_OUTLETS.keys() or (not guarded and helpers & limited):
                    raise ValueError(f"Invalid shared pickup outlet: {origin}")
                for key in starts:
                    reachable = {ref for pin, _ in _return_anchors(proofs[key], leaving=True)
                                 for ref in pins.get(pin, ())}
                    if reachable != set(via.get(key, ())):
                        raise ValueError(f"Unmatched pickup outlet: {key}")
                signed = [[k, _PICKUP_OUTLETS[k]] for k in sorted(helpers)]
                if guarded:
                    # The arena exit stays closed until its fight is won. Bind the whole route and its gate together.
                    # 战斗结束前不得借用战场出口。单向赐福路线和通行条件须同时与凭据吻合。
                    if (helpers != {"grace-3fcfa9d8593b75"} or origin != "grace_nokron_eternal_city"
                            or starts != {"walk-e8e24b0de237a9"} or any(
                                rules["gates"].get(k) != ["flag:12020850"] or k in rules["terrain"]
                                or k in rules.get("thresholds", {}) or k in rules.get("returns", {}) for k in helpers)):
                        raise ValueError(f"Invalid guarded outlet: {origin}")
                    signed = [[k, stamp, rules["gates"][k]] for k, stamp in signed]
                approved = [approved, signed, record["paths"]]
            elif not helpers.issubset(walks):
                raise ValueError(f"Invalid shared pickup group: {origin}")
        else:
            if (set(record) != {"paths", "evidence"} or not starts.issubset(via)
                    or not helpers.issubset(walks) or helpers & starts):
                raise ValueError(f"Invalid shared pickup group: {origin}")
            keys = sorted(starts | helpers)
            approved = [[k, review.pickups[k]] for k in keys]
        rows = record["paths"]
        if (len({walks[k] for k in keys}) != 1
                or not isinstance(rows, list) or len(keys) != len(rows)
                or content_digest(approved) != record["evidence"]):
            raise ValueError(f"Shared pickup paths changed: {origin}")
        for index, refs in enumerate(rows):
            if (not isinstance(refs, list) or any(type(n) is not int or not 0 <= n < len(keys) for n in refs)
                    or refs != sorted(set(refs)) or index in refs):
                raise ValueError(f"Invalid pickup helper: {keys[index]}")
        _append_paths(result, origin, keys, rows)
        if record.get("approach") == "unverified":
            entry = result[origin]
            floor = [len(entry["keys"]) - len(keys), len(keys), record["landing"]]
            if "prefix" in record:
                floor.append(record["prefix"])
            entry.setdefault("floors", []).append(floor)
    return result


class WalkRestrictions:
    def __init__(self, registries, proofs, review: WalkReview, *, crossings=()):
        self.review = review
        self.book = registries["grace-walks"]
        self.names = registries["player-guide"]["graces"]
        self.proofs = proofs
        self.conditions = {"gates": {}, "terrain": {}, "returns": {}}
        self.records = []
        self.one_way = []
        # A cleared arena and a door on the same walk are independent requirements.
        # 战场解封和开门分别核对，整段路要同时满足这两项条件。
        self.pending = {}
        self.pending_encounters = set(review.encounters)
        arrivals = {row["trace"]["id"]: row for row in crossings}
        if set(review.departures.values()) - arrivals.keys():
            raise ValueError("Missing reviewed arrival")
        self.departures = {key: arrivals[edge] for key, edge in review.departures.items()}
        for crossing in crossings:
            if "requires" not in crossing:
                continue
            trace = crossing["trace"]
            key, flags = trace["id"], crossing["requires"]
            if (key in self.pending or key not in self.book["routes"]
                    or self.book["routes"][key][:2] != [trace["origin"], crossing["destination"]]
                    or not isinstance(flags, list) or not flags
                    or not all(isinstance(f, str) and f.strip() == f and f for f in flags)
                    or len(set(flags)) != len(flags)):
                raise ValueError(f"Invalid crossing conditions: {key}")
            self.pending[key] = flags

    def collect(self, route):
        key = route["id"]
        _collect_conditions(route, self.conditions, self.review, self.pending.pop(key, ()))
        self.pending_encounters.discard(key)
        outlet = self.review.pickups.get(key, {}).get("outlet")
        if outlet:
            # Splitting a line into door actions must not hide a gate on the original corridor.
            # 拆出推门动作时，也要检查原走廊穿过的全部门槛。
            walk = outlet["raw"]
            continuous = dict(walk, parts=outlet["continuous"], receipt={"map": walk["receipt"]["map"]})
            for path in (continuous, walk):
                policy = {"gates": {}, "terrain": {}}
                _collect_conditions(path, policy, self.review, ())
                if any(policy.values()):
                    raise ValueError(f"Conditional pickup outlet: {key}")
        # Index possible detours without downloading every nearby trace. The reader still
        # checks each step against the original proof in the selected direction.
        # 标出可能需要绕行的路线，避免下载附近的全部轨迹。读取时仍按原始凭据逐步核对方向。
        proof = self.proofs.get(key)
        if proof and key not in self.book["routes"] and (
                not proof["canDepart"] or any(not row["reverse"] for row in proof["parts"] + proof["links"])):
            self.one_way.append(key)
        floor = self.review.return_floors.get(key)
        if floor is None:
            return
        edge = self.book["routes"].get(key)
        if not edge or edge[0] in self.book["pairs"].get(edge[1], {}) or key in self.conditions["returns"]:
            raise ValueError(f"Invalid or duplicate return binding: {key}")
        proof = self.proofs[key]
        meters = _return_length(route, proof, self.names, edge, floor)
        anchors = proof["parts"][0]["anchors"]
        world = "intact" if key in self.book.get("crater", {}) else "both"
        self.records.append([key, edge[0], edge[1], world, proof["digest"], anchors[0], anchors[-1],
                             self.conditions["gates"].get(key, [])])
        self.conditions["returns"][key] = meters

    def export(self, *, catalog=None):
        if self.pending or self.pending_encounters:
            raise ValueError(f"Missing conditional crossing: {min(self.pending.keys() | self.pending_encounters)}")
        if (self.conditions["returns"].keys() != self.review.return_floors.keys()
                or content_digest(sorted(self.records)) != self.review.digest):
            raise ValueError("Return walks have changed since review")
        if catalog is None:
            return self.conditions
        # A recorded site can have a trace but no permission to plan from it.
        # 仅登记位置的地点也可能有轨迹，不能将这类轨迹列为绕行候选。
        walks = {site["access"]["routeId"] for row in catalog["sources"] for site in row["sites"]
                 if site["access"]["level"] == "walk"}
        one_way = walks.intersection(self.one_way)
        rules = {**self.conditions, "oneWay": sorted(one_way)}
        outlets = _outlet_index(self.book, self.proofs)
        if via := _return_via(catalog, self.proofs, one_way, self.conditions, outlets=outlets):
            rules["returnVia"] = via
        index_outlets(self.review.pickups, catalog, rules)
        if shared := _shared_paths(self.review, catalog, rules, proofs=self.proofs, outlets=outlets):
            rules["sharedPaths"] = shared
        return rules
