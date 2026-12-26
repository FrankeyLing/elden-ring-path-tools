"""Verify the directions and explicit transfers in each registered walk.
核对每条登记路线的行走步骤和中途衔接说明。
"""

from hashlib import sha256
from math import dist
from pathlib import Path
import argparse
import json

from player_delivery import read_walk


def map_seam(gap: dict, before: dict, after: dict, sources: dict) -> bool:
    """Validate the recorded crossing in its forward direction.
    按记录的正向行进顺序核验地图接缝。
    """
    if gap.get("boundary") or gap.get("subedge"):
        return True
    if "frameOffset" in gap or "frameCells" in gap:
        if not (gap.get("frameDigest") and gap.get("frameCells") and gap.get("frameSource")
                and gap.get("frameOffset")):
            return False
        moved = [p + d for p, d in zip(gap["end"], gap["frameOffset"], strict=True)]
        return abs(dist(moved, gap["start"]) - gap["distance"]) <= 0.01
    left, right = before["faces"][-1], after["faces"][0]
    if seam := gap.get("nokronSeam"):
        return (seam["left"] in sources.values() and seam["right"] in sources.values()
                and seam["width"] >= 2 * seam["radius"] > 0
                and any(a == left[1] and b == right[1] for a, _, b, _ in seam["edges"]))
    if gap.get("fromMap") and gap.get("toMap"):
        return (abs(dist(gap["start"], gap["end"]) - gap["distance"]) <= 0.01
                and all(key + ".json.gz" in sources and face[0].startswith("n" + key[1:] + "_")
                        for key, face in ((gap["fromMap"], left), (gap["toMap"], right))))
    return False


TRANSFER_EVIDENCE = {
    "native_transfer": ("transition",), "stone_steps": ("stones",),
    "ladder": ("ladder",), "switch_door": ("mechanism",), "event_lift": ("mechanism",),
    "encounter_gate": ("mechanism",), "spirit_spring": ("mechanism",),
    "paired_lift": ("landmarks",),
    "portal": ("fromMap", "toMap", "event", "instruction", "activation", "arrival"),
}


def problem(route: dict, meters: int) -> str | None:
    guide, parts = route["guide"], route["parts"]
    steps = guide["steps"]
    if len(steps) < 2 or len(steps) != len(guide["labels"]) or guide["length"] != meters:
        return "guide_length"
    last_part, last_point = -1, -1
    for step in steps:
        section, point, level = step[:3]
        if len(step) < 7 or not all(step[3:7]):
            return "missing_instruction"
        if not (0 <= level < len(route["terrain"]) and route["terrain"][level]):
            return "missing_terrain"
        # Every section starts at its first waypoint. A gap cannot stand in for a step.
        # 每段都要从第一个坐标开始。中途衔接说明不能替代行走步骤。
        if section == last_part:
            if point <= last_point:
                return "unordered_steps"
        elif section != last_part + 1 or point != 0:
            return "missing_section"
        if section >= len(parts) or point >= len(parts[section]["points"]):
            return "unknown_point"
        last_part, last_point = section, point
    if (last_part, last_point) != (len(parts) - 1, len(parts[-1]["points"]) - 1):
        return "missing_arrival"

    receipt = route["receipt"]
    if receipt.get("approachOnly"):
        return "approach_only"
    gaps = receipt.get("gaps", [])
    if len(gaps) != len(parts) - 1:
        return "missing_transfer"
    for gap, before, after in zip(gaps, parts[:-1], parts[1:], strict=True):
        if not gap["reason"] or not gap.get("detail"):
            return "missing_transfer_detail"
        for key, expected in (("end", before["points"][-1]), ("start", after["points"][0])):
            if not dist(gap[key], expected) <= 0.0001:
                return "wrong_transfer_position"
        fields = TRANSFER_EVIDENCE.get(gap["reason"])
        if gap["reason"] == "map_edge":
            if not map_seam(gap, before, after, route["sources"]):
                return "unverified_transfer:map_edge"
        elif not fields or any(gap.get(field) in (None, "", [], {}) for field in fields):
            return "unverified_transfer:" + gap["reason"]
        if gap["reason"] == "paired_lift":
            landmarks = gap["landmarks"]
            if len(landmarks) != 2 or any(
                marker["kind"] != "lift" or not dist(gap[key], marker["point"]) < 4.401
                for marker, key in zip(landmarks, ("end", "start"), strict=True)
            ):
                return "wrong_lift_end"
        if gap["reason"] == "native_transfer":
            edge = gap["transition"]
            if not (edge["map"] and edge["digest"] and edge["fromFace"] != edge["toFace"]
                    and dist(gap["end"], edge["depart"]) < 2.501
                    and dist(gap["start"], edge["arrival"]) < 2.501):
                return "wrong_native_transfer"
    return None


def inspect_routes(root: Path, walks: dict):
    for table in ("partialRoutes", "routes"):
        for route_id, (origin, meters, *_) in sorted(walks[table].items()):
            raw = read_walk(root, route_id, origin, walks["snapshotId"], {})
            route = json.loads(raw)
            reason = problem(route, meters)
            yield route_id, {
                "digest": sha256(raw).hexdigest(),
                "issue": reason,
                "transfers": [gap["reason"] for gap in route["receipt"].get("gaps", [])],
                "fieldVerified": route.get("fieldVerified") is True,
            }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    root = args.runtime.resolve(strict=True)
    walks = json.loads((root / "data/walk-index.json").read_bytes())
    with args.output.open("x", encoding="utf-8", newline="\n") as output:
        for count, (key, proof) in enumerate(inspect_routes(root, walks), 1):
            row = {"routeId": key, **proof}
            output.write(json.dumps(row, separators=(",", ":")) + "\n")
            if count % 2500 == 0:
                output.flush()
                print(count, key, flush=True)


if __name__ == "__main__":
    main()
