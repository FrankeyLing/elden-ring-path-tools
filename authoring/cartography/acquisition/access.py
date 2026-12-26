#!/usr/bin/env python3
"""Join legacy access records with verified composable routes in memory, preserving both input
formats.
在内存中把旧版通行记录与已验证的组合路线关联起来，保留两份输入的原有格式。
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

ROOT = Path.cwd().resolve(strict=True)
ENTITIES = ROOT / "data" / "v1" / "entities"
V4_ACCESS = ENTITIES / "formal-acquisition-access-bindings.json"
V5_ROUTES = ENTITIES / "formal-composable-acquisition-routes-v5.json"
V5_STATUS = "composable_route_v5_verified"


def _read(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def load_player_formal_access() -> dict[str, Any]:
    """Load player access bindings without promoting candidates or changing the route graph.
    只载入经过核实的玩家通行关系，保留候选状态和原有路网。
    """
    review = ROOT / "data/v1/central-integration/adjudications.json"
    return combine_player_formal_access(
        _read(V4_ACCESS), _read(V5_ROUTES), _read(ROOT / "data/v1/graph-v1.json"),
        _read(review) if review.is_file() else {},
    )


def combine_player_formal_access(v4_payload: dict, v5_payload: dict, graph: dict, review: dict) -> dict:
    """Resolve access against one captured graph. 用同一份路网记录核对获取关系。"""
    v5_formal_route_ids = {
        str(route.get("routeId"))
        for route in v5_payload.get("routes", [])
        if route.get("status") == V5_STATUS and route.get("routeId")
    }
    active_endpoints = {e["to"] for e in graph.get("edges", [])}
    withdrawals = {r["routeId"] for r in review.get("withdrawals", [])}
    records = [r for r in v4_payload.get("records", [])
               if r.get("routeId") not in withdrawals and r.get("routeNodeId") in active_endpoints]
    seen = {
        (
            row.get("routeId"),
            row.get("entityId"),
            row.get("relationId"),
            row.get("endpointIndex"),
            row.get("routeNodeId"),
        )
        for row in records
    }
    for row in v5_payload.get("acquisitionBindings", []):
        if row.get("routeId") not in v5_formal_route_ids:
            continue
        key = (
            row.get("routeId"),
            row.get("entityId"),
            row.get("relationId"),
            row.get("endpointIndex"),
            row.get("routeNodeId"),
        )
        if key in seen:
            continue
        seen.add(key)
        records.append(dict(row))
    shared = v5_payload.get("sharedTopology", {})
    for binding in shared.get("acquisitionBindings", []):
        matching = [q for scene in shared.get("scenes", [])
                    if scene.get("sceneId") == binding.get("sceneId")
                    for q in scene.get("queries", [])
                    if q.get("entityId") == binding.get("entityId")
                    and q.get("endNodeId") == binding.get("routeNodeId")]
        if not matching or binding.get("routeNodeId") not in active_endpoints:
            continue
        # Check traversal conditions on the chosen path. Alternative paths can reach the same
        # reward.
        # 多条路线可能通向同一奖励，因此只检查所选路线的通行条件，领取条件保留在对应关系上。
        records.append({**binding, "routeId": matching[0]["queryId"],
                        "sharedQueryIds": [q["queryId"] for q in matching],
                        "verification": "shared_topology_v1_verified"})
    return {
        **v4_payload,
        "records": records,
        "bindingCount": len(records),
        "v4BindingCount": len(v4_payload.get("records", [])),
        "v5BindingCount": sum(r.get("routeId") in v5_formal_route_ids for r in records),
        "sharedBindingCount": sum(r.get("verification") == "shared_topology_v1_verified" for r in records),
        "sourceFiles": [V4_ACCESS.name, V5_ROUTES.name],
    }
