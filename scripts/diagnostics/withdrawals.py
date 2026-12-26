"""Verify the recorded withdrawals for the historical acquisition examples.
为历史获取用例核验已记录的撤回依据。
"""

import json
from pathlib import Path

from scripts.snapshot_reader import active_artifact_path_from_manifest

PERFUMER = "physical-v5-perfume-bottle-altus-highway"
PATCHES = "physical-v4-patches-margit-shackle-murkwater"
ROUTES = {
    "perfumer-traveler-garb-street-sages-repair": PERFUMER,
    "patches-margit-shackle-murkwater-c04": PATCHES,
    "patches-margit-shackle-murkwater-condition-c04": PATCHES,
}


def _require(value, message):
    if not value:
        raise AssertionError(message)


def _record(records, route):
    rows = [row for row in records if row["routeId"] == route]
    _require(len(rows) == 1, f"{route}: expected one review record")
    return rows[0]


def _isolation(data, scenario):
    row = _record(data["candidateRoutes"], PERFUMER)
    record = _record(data["isolationRecords"], PERFUMER)
    reason = record["isolationRecordId"]
    _require(
        row["status"] == record["status"] == "quarantined_candidate"
        and reason in row["isolationRecordIds"]
        and scenario["relationId"] in record["dependencies"]
        and f"endpointIndex:{scenario['endpointIndex']}" in record["dependencies"]
        and "origin_identity" in record["error"] and "Inner Aeonia" in record["error"],
        "Missing evidence for withdrawal of the Inner Aeonia approach",
    )
    return reason


def _review(scenario):
    file = Path(__file__).resolve().parents[2] / "data/v1/entities/formal-occurrence-route-semantic-reviews.json"
    row = _record(json.loads(file.read_bytes())["reviews"], PATCHES)
    _require(
        row["reviewStatus"] == "demoted_map_discontinuity"
        and row["recordState"] == "active_candidate"
        and row["originNodeId"] == scenario["origin"]["nodeId"]
        and row["originMapId"] == scenario["origin"]["mapId"]
        and row["endpointMapId"] == scenario["expected"]["mapId"]
        and row["endpointPosition"] == scenario["expected"]["position"]
        and scenario["relationId"] in row["dispositionReason"],
        "Missing evidence for withdrawal of the Murkwater shop approach",
    )
    return row["reviewId"]


def verify_withdrawals(root, manifest, scenarios):
    def read(name):
        return json.loads(active_artifact_path_from_manifest(root, manifest, "data/v1/" + name).read_bytes())

    graph = read("graph-v1.json")
    nodes = {row["id"] for row in graph["nodes"]}
    connected = {edge[key] for edge in graph["edges"] for key in ("from", "to")}
    evidence = {}
    for scenario in scenarios:
        key = scenario["scenarioId"]
        route = ROUTES.get(key)
        if route is None:
            continue
        old = scenario["expected"]["bindingRouteNodeIds"]
        _require(len(old) == 1 and old[0] not in connected, f"{key}: withdrawal conflicts with active edges")
        if route == PERFUMER:
            _require(old[0] not in nodes, f"{key}: unexpected endpoint")
            proof = _isolation(read("entities/formal-composable-acquisition-routes-v5.json"), scenario)
        else:
            _require(old[0] in nodes, f"{key}: isolated endpoint missing")
            proof = _review(scenario)
        evidence[key] = proof
    return evidence


def withdrawn_expectation(scenario):
    # A different shop can still serve the item after this endpoint was withdrawn.
    # 当前店铺撤回后，玩家仍可从其他店铺购买同一物品。
    return {
        **scenario["expected"],
        "bindingRouteNodeIds": [],
        "navigationState": "unavailable",
        "bindingUsableNow": False,
        "formalRoute": False,
        "routeReady": ROUTES[scenario["scenarioId"]] == PATCHES,
    }
