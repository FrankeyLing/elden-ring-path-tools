"""Follow surveyed ground beyond a pickup's last navigation face.
沿实测地面从取物路线的最后一块导航面走到实际站位。
"""

from itertools import pairwise
from math import dist

from scripts.connection_proofs import survey_parts, transfer, walk_meters, walk_relief
from scripts.snapshot_reader import content_digest


def _require(test, key):
    if not test:
        raise ValueError(f"Invalid measured pickup: {key}")


def _jump(leg):
    a, b = leg["from"], leg["to"]
    step = {"point": b, "rise": round(b[1] - a[1], 2), "distance": round(dist(a, b), 2),
            "run": round(dist(a[::2], b[::2]), 2)}
    return {"end": a, "start": b, "reason": "stone_steps", "detail": leg["action"],
            "stones": {"kind": "leap", "departure": a, "legs": [step]}}


def restore(route, original):
    """Extend an approach only to its verified stance, even for a moving enemy.
    即使目标是移动的敌人，步行路线也只延伸到实测站位。
    """
    key = route["id"]
    receipt, guide = route["receipt"], route["guide"]
    target = receipt["interaction"]
    support = target["support"]
    prefix, = route["parts"]
    prior, = original["parts"]
    _require(not original["canDepart"] and not original["links"] and prior["reverse"]
             and target["kind"] == support["kind"] == "measuredFloors"
             and receipt["end"] == target["end"] and prefix["points"][-1] == target["start"]
             and support["radius"] == .30 and not support.get("access")
             and not route.get("returnParts") and route["retrace"]["steps"]
             and not any(receipt.get(n) for n in ("gaps", "locks", "trigger", "walls", "approachOnly",
                                                  "portcullis", "crossMap", "variant")), key)
    runs = survey_parts(target)
    total = sum(dist(a, b) for a, b in pairwise(p for run in runs for p in run))
    _require(abs(total - target["distance"]) < .0001, key)
    parts = [dict(prefix, points=prefix["points"] + runs[0][1:])]
    parts.extend({"points": points, "surface": support["survey"]} for points in runs[1:])
    # The previous retrace stopped before the first unmeshed stand.
    # 原折返说明从最后一块导航面出发，不能用来指引玩家从测量终点离开。
    approach = prior if len(runs[0]) == 1 else dict(
        prior, reverse=False, anchors=prior["anchors"] + [None] * (len(runs[0]) - 1))
    floors = [approach, *({"floor": target["mapId"], "reverse": False, "anchors": [None] * len(p)}
                          for p in runs[1:])]
    gaps, links = [], []
    labels, levels = guide["labels"][:-1], list(guide["levels"])
    steps = guide["steps"][:-1]
    names = guide["floorPlan"]["places"]
    _require(len(names) == len(support["floors"]) + 1, key)
    at = len(prefix["points"]) - 1
    for i, leg in enumerate(support["floors"]):
        words = [leg[n] for n in ("label", "action", "cue", "recovery")]
        _require(all(words) and (i or guide["steps"][-1][3:] == words), key)
        if names[i] not in levels:
            levels.append(names[i])
        step = [len(gaps), at, levels.index(names[i]), *words]
        if leg["kind"] == "jump":
            step.append("衔接")
            gap = _jump(leg)
            links.append(transfer(gap, leg["from"], leg["to"]))
            gaps.append(gap)
            at = 0
        else:
            at += 1 + len(leg["via"])
        steps.append(step)
        labels.append(names[i])
    if names[-1] not in levels:
        levels.append(names[-1])
    _require(at == len(parts[-1]["points"]) - 1, key)
    steps.append([len(gaps), at, levels.index(names[-1]), names[-1], leg["cue"], "请在这里核对目标和获取提示。", leg["recovery"]])
    labels.append(names[-1])
    route.pop("retrace")
    receipt.pop("reverse")
    receipt["gaps"] = gaps
    route["parts"] = parts
    route["guide"] = {"steps": steps, "labels": labels, "levels": levels,
                      "length": walk_meters(parts), "relief": walk_relief(parts, links)}
    return dict(original, parts=floors, links=links)


def rebuild_floor(route, row, original):
    key = route["id"]
    _require(row.keys() == {"original", "origin", "sites", "priorMeters", "measuredFloor", "guide"}
             and row["priorMeters"] == route["guide"]["length"]
             and list(row["sites"]) == route["receipt"]["interaction"]["sites"], key)
    proof = restore(route, original)
    _require(row["guide"] == route["guide"]
             and row["measuredFloor"] == content_digest([route, proof]), key)
    return proof
