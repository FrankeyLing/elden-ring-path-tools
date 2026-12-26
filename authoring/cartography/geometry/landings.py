"""Check the last walk point against the destination and any scripted action.
核对步行末端、原始导航目标和脚本指定的交互位置。
"""

from hashlib import sha256
import json
import math
import re

from .objects import require


def load_landings(data, walks):
    ids = set(walks["sites"].values()) | set(walks["partialSites"].values())
    for route in sorted(ids):
        require(re.fullmatch(r"walk-[a-f0-9]{14}", route), f"invalid route: {route}")
        payload = (data / f"route-{route}.json").read_bytes()
        obj = json.loads(payload)
        require(obj["id"] == route, f"{route}: identity mismatch")
        part = obj["parts"][-1]
        receipt = obj["receipt"]
        actions = [receipt[k] for k in ("interaction", "trigger", "mount", "puppet") if k in receipt]
        require(len(actions) <= 1, f"{route}: ambiguous final action")
        yield route, {
            "digest": sha256(payload).hexdigest(), "tile": receipt["endMap"], "end": receipt["end"],
            "tail": part["points"][-1], "trace": (part.get("trace") or obj["trace"])[-1],
            "action": actions[0] if actions else {}, "approach": receipt.get("approachOnly", False),
        }


def verify_landing(record, site_id, tile, target):
    require(record["tile"] == tile, "wrong destination tile")
    delta = math.dist(record["end"], target)
    require(delta < 0.0001, "wrong destination")
    tail = record["tail"]
    require(math.dist(tail, record["trace"]) <= 0.0001, "trace ends away from walk")
    action = record["action"]
    separation = math.dist(tail, target)
    if action:
        # A manual approach can begin where the path ends and lead to a separate stand.
        # 若从步行终点开始手动接近物品，最终交互站位可以落在另一处。
        require(tail in (action.get("stand"), action.get("start")), "unbound action")
        require(action.get("end", record["end"]) == record["end"], "wrong action destination")
        for key in ("sites", "bindings"):
            require(key not in action or site_id in action[key], "wrong action site")
        kind = action.get("kind", "scripted")
    elif record["approach"]:
        kind = "approach"
    else:
        require(separation <= 1.28, "walk too far from destination")
        kind = "walk"
    return {
        "goalErrorMeters": round(delta, 7), "walkToGoalMeters": round(separation, 6),
        "landing": tail, "action": kind, "stand": action.get("stand", tail),
    }
