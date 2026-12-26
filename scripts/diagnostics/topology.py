"""Trace directed map evidence and locate acquisition endpoints.
追踪有向地图连接，并按获取关系定位终点。
"""

from collections import Counter, deque


def bounded_map_bfs(adjacency, starts, targets=None, *, max_hops=2000, max_nodes=10000):
    """Count directed map hops without planning a player journey.
    统计抽象地图之间的有向跳数，不计算玩家行程。
    """
    start_ids = [str(value) for value in starts if value]
    target_ids = {str(value) for value in (targets or []) if value}
    visited = set(start_ids)
    depth = {value: 0 for value in start_ids}
    predecessor = {}
    queue = deque(start_ids)
    node_budget_exhausted = False
    hop_budget_exhausted = False
    edges_scanned = 0
    while queue:
        current = queue.popleft()
        current_depth = depth[current]
        if target_ids and target_ids.issubset(visited):
            break
        neighbors = adjacency.get(current, []) or []
        if current_depth >= max_hops:
            if any(target not in visited for target in neighbors):
                hop_budget_exhausted = True
            continue
        for target in neighbors:
            if not target:
                continue
            edges_scanned += 1
            if target in visited:
                continue
            if len(visited) >= max_nodes:
                node_budget_exhausted = True
                queue.clear()
                break
            visited.add(target)
            depth[target] = current_depth + 1
            predecessor[target] = current
            queue.append(target)
    return {
        "visited": visited,
        "depth": depth,
        "predecessor": predecessor,
        "edgesScanned": edges_scanned,
        "nodeBudgetExhausted": node_budget_exhausted,
        "hopBudgetExhausted": hop_budget_exhausted,
        "budgetExhausted": node_budget_exhausted or hop_budget_exhausted,
    }


def map_index(data):
    maps = {row["mapId"]: row for row in data["nodes"] if row.get("nodeType") == "abstract_map"}
    edges = {edge["id"]: edge for edge in data["edges"]}
    adjacency = data["adjacency"]
    incoming = Counter(
        edges[key]["toMapId"] for source, keys in adjacency.items() if source in maps for key in keys
    )
    records = [
        {
            "mapId": key,
            "region": row.get("region"),
            "subRegion": row.get("subRegion"),
            "layerIds": row.get("layerIds") or [],
            "verificationState": row.get("verificationState"),
            "abstractRouteable": bool(row.get("abstractRouteable")),
            "outgoingCount": len(adjacency.get(key, [])),
            "incomingCount": incoming[key],
        }
        for key, row in sorted(maps.items())
    ]
    return {
        "schema": "elden-ring-abstract-topology-route-maps@1",
        "status": data.get("status"),
        "abstractRouteable": True,
        "playerRouteable": False,
        "routeable": False,
        "stats": data.get("stats", {}),
        "records": records,
    }


def warning(edge, candidate):
    evidence = edge.get("evidence" if candidate else "sourceEvidence") or {}
    blockers = evidence.get("blockers") or [] if isinstance(evidence, dict) else []
    condition = (evidence if candidate else edge).get("conditionStatus")
    unresolved = ((evidence.get("guard") or {}).get("unresolved_reasons") or []) if candidate else []
    if not blockers and not unresolved and condition in (None, "", "not_evaluated"):
        return None
    flags = {"guardUnresolvedReasons": unresolved} if candidate else {"requires": edge.get("requires") or []}
    return {"edgeId": edge["id"], "conditionStatus": condition, "blockers": blockers, **flags}


def trace(data, source, target, *, candidate=False, max_hops=2000, max_nodes=10000):
    # Only traverse evidence-backed edges in the stated direction.
    # 只沿证据标明的方向查找地图连接。
    maps = {
        node["mapId"]: node for node in data["nodes"]
        if candidate or node.get("nodeType") == "abstract_map"
    }
    result = {
        "schema": "elden-ring-abstract-topology-candidates-path@1" if candidate else "elden-ring-abstract-topology-route@1",
        "mode": "abstract_topology_evidence_trace" if candidate else "abstract_topology_route_evidence",
        "fromMapId": source,
        "toMapId": target,
        "abstractRouteable": False,
        "playerRouteable": False,
        "routeable": False,
        "found": False,
    }
    if source not in maps or target not in maps:
        reason = "map_not_in_candidate_index" if candidate else "map_not_in_abstract_route_graph"
        return {**result, "reason": reason}

    edges = {edge["id"]: edge for edge in data["edges"]}
    outgoing = data["adjacency"]
    if candidate:
        edges.update((edge["id"], edge) for edge in data.get("transportRelations", []))
        outgoing = {key: row["abstractOutgoingEdgeIds"] for key, row in outgoing.items()}
    adjacency = {key: [edges[item]["toMapId"] for item in ids] for key, ids in outgoing.items()}
    search = bounded_map_bfs(adjacency, [source], [target], max_hops=max_hops, max_nodes=max_nodes)
    result.update(
        visitedMapCount=len(search["visited"]), maxHops=max_hops, maxNodes=max_nodes,
        edgesScanned=search["edgesScanned"], budgetExhausted=search["budgetExhausted"],
    )
    if target not in search["visited"]:
        if search["budgetExhausted"]:
            reason = "abstract_candidate_search_budget_exhausted" if candidate else "abstract_route_search_budget_exhausted"
        else:
            reason = "no_abstract_identity_backed_path" if candidate else "no_identity_backed_abstract_topology_path"
        return {**result, "reason": reason}

    path = [target]
    while path[-1] != source:
        path.append(search["predecessor"][path[-1]])
    path.reverse()
    selected = [
        next(edges[key] for key in outgoing[a] if edges[key]["toMapId"] == b)
        for a, b in zip(path, path[1:])
    ]
    return {
        **result, "found": True, "abstractRouteable": True,
        "mapIds": path, "maps": [maps[key] for key in path], "edges": selected,
        "warnings": [flag for edge in selected if (flag := warning(edge, candidate))],
    }


def bridge(data, *, map_id=None, relation_id=None, method=None, limit=1000):
    if bool(map_id) == bool(relation_id):
        raise ValueError("Select one map or one acquisition relation")
    if map_id:
        records = [
            row for row in data["records"]
            if map_id in (row.get("abstractAnchor", {}).get("mapIds") or [])
            and (not method or row.get("method") == method)
        ]
        result = {
            "schema": "elden-ring-acquisition-topology-bridge-map@1",
            "found": map_id in data["mapIndex"], "mapId": map_id, "map": data["mapIndex"].get(map_id),
            "query": {"mapId": map_id, "method": method, "limit": limit},
        }
    else:
        records = [
            row for row in data["records"]
            if relation_id in (row.get("relationId"), row.get("sourceRecordId"))
        ]
        result = {
            "schema": "elden-ring-acquisition-topology-bridge-relation@1",
            "found": bool(records), "relationId": relation_id,
        }
    return {**result, "totalMatches": len(records), "records": records[:limit], "routeable": False}
