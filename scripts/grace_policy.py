"""Bind travel eligibility and map audit to a single installation.
绑定同一安装版本的赐福通行规则与地图核验结果。
"""
from hashlib import sha256
import json
from pathlib import Path

from scripts.snapshot_reader import active_artifact_path_from_manifest, within


def map_audit(folder: Path, snapshot: str, catalog: str) -> str:
    folder = folder.resolve(strict=True)
    raw = within(folder, "summary.json").read_bytes()
    report = json.loads(raw)
    if (report["snapshotId"] != snapshot or report["catalogSha256"] != catalog or report["rejected"] != 0
            or not report["sites"] or not report["routes"]
            or set(report["reports"]) != {"locations.jsonl", "routes.json", "transforms.json"}):
        raise ValueError("Incompatible or rejected map audit")
    for name, expected in report["reports"].items():
        if sha256(within(folder, name).read_bytes()).hexdigest() != expected:
            raise ValueError(f"Map audit changed: {name}")
    return sha256(raw).hexdigest()


def travel_policy(root: Path, pointer: dict, guide: dict) -> dict:
    def read(name: str):
        path = active_artifact_path_from_manifest(root, pointer, f"data/v1/{name}.json")
        return json.loads(path.read_bytes())

    profiles = read("route-profiles")
    rule = profiles["fastTravelRule"]
    active = [p for p in profiles["profiles"] if p["dynamicFastTravel"]]
    if (len(active) != 1 or active[0]["requires"] != [rule["id"]] or not rule["sourceEvidence"]
            or rule["id"] != "map_fast_travel_available" or not profiles["version"]):
        raise ValueError("Missing or incompatible travel declaration")
    graces = {n["id"]: n for n in read("graph-v1")["nodes"] if n["kind"] == "grace"}
    if graces.keys() != guide["graces"].keys():
        raise ValueError("Grace inventory does not match the versioned graph")

    # A trial can model the player's travel declaration only on verified outdoor anchors.
    # 试装版只在已核实的室外赐福之间使用玩家本次的传送声明。
    supported = {key for key, node in graces.items() if node["layer"] == "surface"
                 and node["verificationState"] == "online_cross_checked" and node["sourceEvidence"]
                 and not node.get("isCatalog") and guide["graces"][key][3]}
    restricted = sorted(graces.keys() - supported)
    if not supported:
        raise ValueError("Missing outdoor grace bindings")
    return {"snapshotId": pointer["snapshotId"], "rulesVersion": pointer["rulesVersion"],
            "profileVersion": profiles["version"], "rule": rule["id"], "graces": sorted(graces),
            "noDeparture": restricted, "noArrival": restricted, "scope": "outdoor-trial"}
