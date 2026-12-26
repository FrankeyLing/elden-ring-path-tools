#!/usr/bin/env python3
"""Load the formal access associations consumed by player projections.

The historical V4 access file remains the owner of occurrence-route v3
associations.  V5 composable routes are a separate verified projection, but
their association-only bindings must reach the same player read paths.  This
module joins both inputs in memory without rewriting the V4 contract or
promoting V5 candidates.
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
    """Return the exact formal association set used by player consumers.

    Only V5 routes present in the verified route list are joined.  Candidate
    routes and route topology remain owned by their own registries; this
    function contributes only the association fields the existing consumer
    path already understands.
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
        # Traversal conditions belong to graph paths, not an AND across all
        # alternative paths to this shared endpoint. Acquisition conditions
        # stay on the exact relation and the planner checks the chosen path.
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
