#!/usr/bin/env python3
"""Generic shared-topology validation and projection helpers.

The document handled here is a compatibility adapter for the existing route
families.  A query case owns a path *reference*; a shared edge is owned by the
topology registry and may be referenced by many query cases.
"""
from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from typing import Any, Iterable


class SharedTopologyError(ValueError):
    """Raised when a shared topology document is malformed or disconnected."""


def canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def digest(value: Any) -> str:
    return hashlib.sha256(canonical(value).encode("utf-8")).hexdigest()


def edge_identity(edge: dict[str, Any]) -> dict[str, Any]:
    """Return the topology identity, excluding route/display/provenance text."""
    return {
        "fromNodeId": edge.get("fromNodeId"),
        "toNodeId": edge.get("toNodeId"),
        "fromMapId": edge.get("fromMapId"),
        "toMapId": edge.get("toMapId"),
        "mechanism": edge.get("mechanism"),
        "direction": edge.get("direction"),
        "conditionStatus": edge.get("conditionStatus"),
        "requires": sorted(set(edge.get("requires") or [])),
    }


def edge_key(edge: dict[str, Any]) -> str:
    return digest(edge_identity(edge))


def _require_string(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise SharedTopologyError(f"{label} must be a non-empty string")
    return value


def _edge_map(edges: Iterable[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    result: dict[str, dict[str, Any]] = {}
    identities: dict[str, str] = {}
    for edge in edges:
        if not isinstance(edge, dict):
            raise SharedTopologyError("shared edge must be an object")
        edge_id = _require_string(edge.get("edgeId"), "shared edgeId")
        if edge_id in result:
            raise SharedTopologyError(f"duplicate shared edgeId: {edge_id}")
        key = edge_key(edge)
        previous = identities.get(key)
        if previous is not None:
            raise SharedTopologyError(
                f"duplicate topology identity: {previous} and {edge_id}"
            )
        identities[key] = edge_id
        _require_string(edge.get("fromNodeId"), f"{edge_id}.fromNodeId")
        _require_string(edge.get("toNodeId"), f"{edge_id}.toNodeId")
        if edge.get("fromNodeId") == edge.get("toNodeId"):
            raise SharedTopologyError(f"self-loop is not a direct travel edge: {edge_id}")
        if edge.get("direction") not in {"forward", "backward"}:
            raise SharedTopologyError(f"invalid direction: {edge_id}")
        condition_status = edge.get("conditionStatus")
        if condition_status not in {"none_required", "none_known", "required"}:
            raise SharedTopologyError(f"invalid conditionStatus: {edge_id}")
        requires = edge.get("requires") or []
        if not isinstance(requires, list) or any(
            not isinstance(value, str) or not value.strip() for value in requires
        ):
            raise SharedTopologyError(f"invalid requires: {edge_id}")
        if condition_status == "required" and not requires:
            raise SharedTopologyError(f"required edge has no condition: {edge_id}")
        if condition_status != "required" and requires:
            raise SharedTopologyError(f"condition label contradicts requirements: {edge_id}")
        result[edge_id] = edge
    return result


def validate_path(path_edge_ids: list[str], start: str, end: str, edges: dict[str, dict[str, Any]], label: str) -> None:
    if not isinstance(path_edge_ids, list) or not path_edge_ids:
        raise SharedTopologyError(f"{label}: path must contain at least one shared edge")
    current = start
    for edge_id in path_edge_ids:
        edge = edges.get(edge_id)
        if edge is None:
            raise SharedTopologyError(f"{label}: unknown edge {edge_id}")
        if edge["fromNodeId"] != current:
            raise SharedTopologyError(
                f"{label}: edge {edge_id} starts at {edge['fromNodeId']}, expected {current}"
            )
        current = edge["toNodeId"]
    if current != end:
        raise SharedTopologyError(f"{label}: path ends at {current}, expected {end}")


def validate_document(document: dict[str, Any]) -> dict[str, Any]:
    if document.get("schema") != "elden-ring-shared-topology@1":
        raise SharedTopologyError(f"unsupported shared topology schema: {document.get('schema')!r}")
    scenes = document.get("scenes")
    if not isinstance(scenes, list) or not scenes:
        raise SharedTopologyError("shared topology requires scenes")
    scene_ids: set[str] = set()
    result_scenes = []
    for scene in scenes:
        if not isinstance(scene, dict):
            raise SharedTopologyError("shared scene must be an object")
        scene_id = _require_string(scene.get("sceneId"), "sceneId")
        if scene_id in scene_ids:
            raise SharedTopologyError(f"duplicate sceneId: {scene_id}")
        scene_ids.add(scene_id)
        edges = _edge_map(scene.get("edges", []))
        starts = scene.get("starts") or []
        if not isinstance(starts, list) or not starts:
            raise SharedTopologyError(f"{scene_id}: at least one evidence-backed start is required")
        start_ids = set()
        for start in starts:
            if not isinstance(start, dict):
                raise SharedTopologyError(f"{scene_id}: malformed start")
            start_id = _require_string(start.get("nodeId"), f"{scene_id}.start.nodeId")
            if start_id in start_ids:
                raise SharedTopologyError(f"{scene_id}: duplicate start {start_id}")
            start_ids.add(start_id)
            if not isinstance(start.get("evidence"), list) or not start["evidence"]:
                raise SharedTopologyError(f"{scene_id}: start lacks evidence: {start_id}")
        bindings = scene.get("acquisitions") or []
        binding_keys: set[tuple[Any, ...]] = set()
        for binding in bindings:
            if not isinstance(binding, dict):
                raise SharedTopologyError(f"{scene_id}: malformed acquisition binding")
            key = (binding.get("relationId"), binding.get("endpointIndex"), binding.get("entityId"))
            if key in binding_keys:
                raise SharedTopologyError(f"{scene_id}: duplicate acquisition binding {key}")
            binding_keys.add(key)
            _require_string(binding.get("relationId"), f"{scene_id}.relationId")
            if not isinstance(binding.get("endpointIndex"), int) or binding["endpointIndex"] < 0:
                raise SharedTopologyError(f"{scene_id}: invalid endpointIndex")
            _require_string(binding.get("entityId"), f"{scene_id}.entityId")
        queries = scene.get("queries") or []
        if not isinstance(queries, list) or not queries:
            raise SharedTopologyError(f"{scene_id}: at least one query case is required")
        query_ids: set[str] = set()
        for query in queries:
            if not isinstance(query, dict):
                raise SharedTopologyError(f"{scene_id}: malformed query")
            query_id = _require_string(query.get("queryId"), f"{scene_id}.queryId")
            if query_id in query_ids:
                raise SharedTopologyError(f"{scene_id}: duplicate queryId {query_id}")
            query_ids.add(query_id)
            validate_path(
                query.get("pathEdgeIds"),
                _require_string(query.get("startNodeId"), f"{query_id}.startNodeId"),
                _require_string(query.get("endNodeId"), f"{query_id}.endNodeId"),
                edges,
                query_id,
            )
        for negative in scene.get("negativeCases") or []:
            if not isinstance(negative, dict):
                raise SharedTopologyError(f"{scene_id}: malformed negative case")
            _require_string(negative.get("caseId"), f"{scene_id}.negative.caseId")
            if negative.get("expected") != "rejected":
                raise SharedTopologyError(f"{scene_id}: negative case must be rejected")
            # Validate the attempted path as a directed graph only when it is
            # intentionally a real forward path; reverse/blocked examples are
            # checked by the runtime acceptance test.
        result_scenes.append({**scene, "_edges": edges, "_startIds": start_ids})
    return {**document, "_scenes": result_scenes}


def isolate_document(document: dict[str, Any]) -> dict[str, Any]:
    """Validate independent facts first, then only quarantine their dependents.

    The strict validator remains available to authors. The integration loader
    uses this adapter so one missing edge or malformed condition is local.
    """
    if document.get("schema") != "elden-ring-shared-topology@1":
        raise SharedTopologyError("unsupported shared topology schema")
    scenes = []; isolated = []; seen = set()
    for scene in document.get("scenes", []):
        sid = scene.get("sceneId") if isinstance(scene, dict) else None
        if not sid or sid in seen:
            isolated.append(dict(sceneId=str(sid), edgeId='', reason='missing or duplicate scene identity'))
            continue
        seen.add(sid); edges = {}; conflicted = set()
        for edge in scene.get("edges", []):
            eid = edge.get("edgeId") if isinstance(edge, dict) else None
            try:
                _edge_map([edge])
                if eid in conflicted or (eid in edges and canonical(edges[eid]) != canonical(edge)):
                    edges.pop(eid, None); conflicted.add(eid)
                    raise SharedTopologyError('conflicting edge identity')
                edges[eid] = edge
            except (SharedTopologyError, TypeError) as exc:
                isolated.append(dict(sceneId=sid, edgeId=str(eid), reason=str(exc)))
        starts = [s for s in scene.get('starts', []) if isinstance(s,dict) and s.get('nodeId') and s.get('evidence')]
        start_ids = {s['nodeId'] for s in starts}; queries = []
        for query in scene.get('queries', []):
            try:
                if query.get('startNodeId') not in start_ids:
                    raise SharedTopologyError('query start lacks identity evidence')
                validate_path(query.get('pathEdgeIds'), query.get('startNodeId'), query.get('endNodeId'), edges, query.get('queryId'))
                queries.append(query)
            except (SharedTopologyError, TypeError) as exc:
                isolated.append(dict(sceneId=sid, edgeId=query.get('queryId',''), reason=str(exc)))
        if starts:
            scenes.append({**scene, 'starts':starts, 'queries':queries, '_edges':edges, '_startIds':start_ids})
    return {**document, '_scenes':scenes, '_isolationRecords':isolated}


def shared_edge_usage(document: dict[str, Any]) -> dict[str, int]:
    usage: defaultdict[str, int] = defaultdict(int)
    for scene in document.get("scenes", []):
        for query in scene.get("queries", []):
            for edge_id in query.get("pathEdgeIds", []):
                usage[edge_id] += 1
    return dict(usage)
