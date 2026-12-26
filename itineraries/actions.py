"""Keep landmark and action identities independent of translated instructions.
地标和动作编号只引用已核实的结构数据，改写提示文字不会改变编号。
"""

from hashlib import sha256
import json
import math

from cartography.geometry.objects import require


def identity(*values):
    text = json.dumps(values, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return sha256(text.encode()).hexdigest()[:24]


def _action(site, kind, layer, begin, end, evidence):
    dx, dz = end[0] - begin[0], end[2] - begin[2]
    bearing = round(math.degrees(math.atan2(dx, dz)) % 360, 3) if dx or dz else None
    return dict(id=identity(site, kind, layer, begin, end, evidence), kind=kind, layer=layer,
                depart=begin, arrive=end, degrees=bearing, evidence=evidence)


def landmarks(site, parts, guide):
    require(len(guide["labels"]) == len(guide["steps"]), "missing landmark")
    rows = []
    for segment, point, level, *_ in guide["steps"]:
        require(0 <= segment < len(parts) and 0 <= level < len(guide["levels"]), "wrong floor")
        require(0 <= point < len(parts[segment]["points"]), "unknown landmark")
        xyz = parts[segment]["points"][point]
        rows.append(dict(id=identity(site, segment, level, xyz), at=[segment, point, level], point=xyz))
    return rows


def _crossing(gap):
    key = {"native_transfer": "transition", "switch_door": "mechanism", "map_edge": "boundary",
           "stone_steps": "stones", "ladder": "ladder"}[gap["reason"]]
    record = gap[key]
    if key == "boundary":
        return "seam", {side: record[side] for side in ("left", "right")}
    fields = ("map", "entity", "part", "edge", "opposite", "flags", "stage", "button",
              "flag", "stoneswordKeys", "digest", "up", "handle", "registration")
    proof = {name: record[name] for name in fields if name in record}
    require(proof, "missing transfer proof")
    return record.get("kind", key), proof


def describe(route, site, layer):
    parts = route["parts"]
    guide = route["guide"]
    receipt = route["receipt"]
    marks = landmarks(site, parts, guide)
    actions = []
    gaps = receipt.get("gaps", [])
    require(len(gaps) + 1 == len(parts), "missing transition")
    for i, gap in enumerate(gaps):
        # The source names refer to the end of one piece and start of the next.
        # 原记录的末点属于上一段，起点属于下一段。
        a, b = parts[i]["points"][-1], parts[i + 1]["points"][0]
        require(gap["end"] == a and gap["start"] == b, "wrong transfer direction")
        kind, evidence = _crossing(gap)
        actions.append(_action(site, kind, layer, a, b, evidence))
    for key in ("walls", "locks"):
        for record in receipt.get(key, []):
            proof = {k: record[k] for k in ("map", "entity", "flag", "stage", "scene")}
            actions.append(_action(site, key, layer, record["point"], record["exitPoint"], proof))
    interaction = receipt.get("interaction") or {}
    binding = interaction.get("bindings", {}).get(site, {})
    support = interaction.get("support") or {}
    if support.get("floors"):
        floors = support["floors"]
        require(len(guide["floorPlan"]["places"]) == len(floors) + 1, "missing landing")
        last = parts[-1]["points"][-1]
        for floor in floors:
            require(last == floor["from"], "broken landing sequence")
            evidence = dict(survey=support["survey"], part=interaction["part"], via=floor["via"])
            actions.append(_action(site, floor["kind"], layer, last, floor["to"], evidence))
            last = floor["to"]
        require(last == interaction["stand"], "wrong landing")
    target = {k: binding.get(k, interaction.get(k)) for k in ("part", "lot", "object", "flag", "action")}
    return {"landmarks": marks, "actions": actions, "target": target, "layer": layer,
            "origin": route["origin"], "end": receipt["end"], "siteId": site}
