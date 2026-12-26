#!/usr/bin/env python3
"""Small shared primitives for acquisition consumers and incremental builds.

This module deliberately is not a task scheduler.  It provides only the
stable identities, stage counters, reverse-dependency plan, and corridor
projection needed by the repository's existing builders and real consumers.
"""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import tempfile
import time
from typing import Any, Iterator


EXECUTION_SCHEMA = "elden-ring-acquisition-execution@1"
CORRIDOR_SCHEMA = "elden-ring-corridor-batch@1"
CORRIDOR_PROJECTION_SCHEMA = "elden-ring-corridor-projection@1"
QUALIFICATION_LOGIC_VERSION = "v5-qualification-20260917-2"
# `source_read_skipped` is a COUNTER, not a fourth read stage: it records how many source reads a build
# AVOIDED by reusing unchanged block text, so the saving is observable in the build's own result line
# instead of having to be inferred from `source_read` dropping.  Added for the no-op fan-out fix, where
# a no-change re-run must be able to show 0 reads AND N skips.
STAGES = ("source_read", "source_parse", "qualification", "projection", "container_write",
          "source_read_skipped")


def canonical(value: Any) -> str:
    payload = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def write_json_atomic(path: Path, value: Any) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(value, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
        os.replace(temporary_name, path)
    except Exception:
        try:
            os.unlink(temporary_name)
        except FileNotFoundError:
            pass
        raise


class ExecutionMetrics:
    """Actual stage observations, separate from dependency predictions."""

    def __init__(self, *, run_id: str | None = None) -> None:
        self.run_id = run_id or time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
        self.counts = {stage: 0 for stage in STAGES}
        self.seconds = {stage: 0.0 for stage in STAGES}
        self.cache_hits = 0
        self.cache_misses = 0
        self.projection_cache_hits = 0
        self.projection_cache_misses = 0
        self.events: list[dict[str, Any]] = []

    def add(self, stage: str, *, count: int = 1, seconds: float = 0.0, detail: str | None = None) -> None:
        if stage not in self.counts:
            raise ValueError(f"unknown execution stage: {stage}")
        if count < 0:
            raise ValueError("stage count cannot be negative")
        self.counts[stage] += count
        self.seconds[stage] += max(0.0, float(seconds))
        if detail:
            # `seconds` is recorded PER EVENT as well as per stage.  Without it the stage TOTAL is the
            # finest granularity the report carries, so a unit-level split is not recoverable after the
            # fact - measured: the four projection units contributed one event each with `count` only,
            # while their 7.2667 s existed only as a stage total.  That made "which projection unit
            # dominates?" unanswerable from a finished run, which is exactly the question the no-op
            # budget needs.  `timed()` already computes the per-call duration; recording it here is what
            # was missing, NOT a new measurement.
            self.events.append({
                "stage": stage,
                "detail": detail,
                "count": count,
                "seconds": round(max(0.0, float(seconds)), 6),
            })

    @contextmanager
    def timed(self, stage: str, *, count: int = 1, detail: str | None = None) -> Iterator[None]:
        started = time.perf_counter()
        try:
            yield
        finally:
            self.add(stage, count=count, seconds=time.perf_counter() - started, detail=detail)

    def report(self, *, plan: dict[str, Any] | None = None, extra: dict[str, Any] | None = None) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "schema": EXECUTION_SCHEMA,
            "runId": self.run_id,
            "qualificationLogicVersion": QUALIFICATION_LOGIC_VERSION,
            "counts": dict(self.counts),
            "seconds": {key: round(value, 6) for key, value in self.seconds.items()},
            "cacheHits": self.cache_hits,
            "cacheMisses": self.cache_misses,
            "projectionCacheHits": self.projection_cache_hits,
            "projectionCacheMisses": self.projection_cache_misses,
            "events": list(self.events),
        }
        if plan is not None:
            payload["dependencyPlan"] = plan
        if extra:
            payload.update(extra)
        return payload


def _source_ids(route: dict[str, Any]) -> list[str]:
    values = {str(value) for value in route.get("sourceIds", []) if value}
    for edge in route.get("traversalEdges", []) or route.get("segments", []):
        if not isinstance(edge, dict):
            continue
        for atom in edge.get("proofAtoms", []) + edge.get("citations", []):
            if isinstance(atom, dict) and atom.get("sourceId"):
                values.add(str(atom["sourceId"]))
    return sorted(values)


def build_dependency_manifest(
    routes: list[dict[str, Any]],
    *,
    review_rows: dict[str, dict[str, Any]] | None = None,
    frozen_rows: dict[str, dict[str, Any]] | None = None,
    source_digests: dict[str, str] | None = None,
    acquisitions: dict[str, dict[str, Any]] | None = None,
    global_digests: dict[str, str] | None = None,
    logic_version: str = QUALIFICATION_LOGIC_VERSION,
) -> dict[str, Any]:
    """Build route -> source/relation/review dependencies from current inputs."""
    review_rows = review_rows or {}
    frozen_rows = frozen_rows or {}
    source_digests = source_digests or {}
    acquisitions = acquisitions or {}
    global_digests = global_digests or {}
    records = {}
    for route in routes:
        if not isinstance(route, dict):
            # Batch isolation deliberately keeps malformed rows visible to
            # the composer, but dependency accounting must remain fail-closed
            # for the valid routes that can still be projected.
            continue
        route_id = route.get("routeId")
        if not isinstance(route_id, str) or not route_id:
            continue
        relation_id = route.get("relationId")
        endpoint_index = route.get("endpointIndex")
        relation = acquisitions.get(relation_id) if isinstance(relation_id, str) else None
        endpoint = None
        if isinstance(relation, dict) and isinstance(endpoint_index, int):
            endpoints = relation.get("endpointInstances", [])
            if 0 <= endpoint_index < len(endpoints):
                endpoint = endpoints[endpoint_index]
        sources = _source_ids(route)
        condition_ids = set()
        for edge in route.get("traversalEdges", []) + route.get("segments", []):
            if not isinstance(edge, dict):
                continue
            requires = edge.get("requires", [])
            if isinstance(requires, (list, tuple, set)):
                condition_ids.update(str(value) for value in requires if value)
        dependency = {
            "route": route,
            "review": review_rows.get(route_id),
            "frozen": frozen_rows.get(route_id),
            "sourceDigests": {source_id: source_digests.get(source_id) for source_id in sources},
            "relation": relation,
            "endpoint": endpoint,
            "logicVersion": logic_version,
        }
        records[route_id] = {
            "routeId": route_id,
            "relationId": relation_id,
            "endpointIndex": endpoint_index,
            "sourceIds": sources,
            "conditionIds": sorted(condition_ids),
            "digest": canonical(dependency),
        }
    return {
        "schema": "elden-ring-acquisition-dependency-manifest@1",
        "qualificationLogicVersion": logic_version,
        "globalDigests": {key: global_digests[key] for key in sorted(global_digests)},
        "sourceDigests": {key: source_digests[key] for key in sorted(source_digests)},
        "routes": {key: records[key] for key in sorted(records)},
    }


def _changed_sources(previous: dict[str, Any], current: dict[str, Any]) -> list[str]:
    old = previous.get("sourceDigests", {}) if isinstance(previous, dict) else {}
    new = current.get("sourceDigests", {}) if isinstance(current, dict) else {}
    return sorted(key for key in set(old) | set(new) if old.get(key) != new.get(key))


def incremental_plan(previous: dict[str, Any] | None, current: dict[str, Any]) -> dict[str, Any]:
    """Consume reverse dependencies and report actual affected route sets.

    This is a plan, not an execution claim.  Callers must record actual stage
    counters separately after doing the work.
    """
    previous = previous or {}
    old_routes = previous.get("routes", {}) if isinstance(previous, dict) else {}
    new_routes = current.get("routes", {})
    changed_sources = _changed_sources(previous, current)
    old_globals = previous.get("globalDigests", {}) if isinstance(previous, dict) else {}
    new_globals = current.get("globalDigests", {}) if isinstance(current, dict) else {}
    global_changed = sorted(key for key in set(old_globals) | set(new_globals) if old_globals.get(key) != new_globals.get(key))
    changed: dict[str, list[str]] = {}
    for route_id in sorted(set(old_routes) | set(new_routes)):
        old = old_routes.get(route_id)
        new = new_routes.get(route_id)
        if old is None:
            changed[route_id] = ["new_route"]
        elif new is None:
            changed[route_id] = ["deleted_route"]
        elif old.get("digest") != new.get("digest"):
            reasons = ["route_or_dependency_digest"]
            if set(old.get("sourceIds", [])) & set(changed_sources):
                reasons.append("source_content")
            if old.get("relationId") != new.get("relationId") or old.get("endpointIndex") != new.get("endpointIndex"):
                reasons.append("acquisition_endpoint")
            if old.get("conditionIds") != new.get("conditionIds"):
                reasons.append("condition_input")
            changed[route_id] = reasons
    if previous.get("qualificationLogicVersion") != current.get("qualificationLogicVersion"):
        for route_id in new_routes:
            changed.setdefault(route_id, []).append("qualification_logic_version")
    if global_changed:
        for route_id in new_routes:
            changed.setdefault(route_id, []).append("global_input")
    current_ids = set(new_routes)
    return {
        "schema": "elden-ring-acquisition-incremental-plan@1",
        "changedSourceIds": changed_sources,
        "changedGlobalInputs": global_changed,
        "changedRouteIds": sorted(route_id for route_id in changed if route_id in current_ids),
        "deletedRouteIds": sorted(route_id for route_id in changed if route_id not in current_ids),
        "unaffectedRouteIds": sorted(current_ids - set(changed)),
        "reasonsByRoute": {key: sorted(set(changed[key])) for key in sorted(changed)},
        "stageScope": {
            "source_read": changed_sources,
            "source_parse": changed_sources,
            "qualification": sorted(route_id for route_id in changed if route_id in current_ids),
            "projection": sorted(route_id for route_id in changed if route_id in current_ids),
            "container_write": "full_serialization_allowed",
        },
    }


def _endpoint_identity(endpoint: dict[str, Any]) -> dict[str, Any]:
    return {
        key: endpoint.get(key)
        for key in ("kind", "map", "part", "instanceId", "entityId", "npcParamId", "talkId", "position")
        if endpoint.get(key) is not None
    }


def prepare_corridor_batch(batch: dict[str, Any], acquisitions: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """Resolve a corridor input once into shared edges and independent bindings."""
    if batch.get("schema") != CORRIDOR_SCHEMA:
        raise ValueError(f"unsupported corridor schema: {batch.get('schema')!r}")
    batch_id = batch.get("batchId")
    if not isinstance(batch_id, str) or not batch_id:
        raise ValueError("corridor batchId must be non-empty")
    shared: dict[str, dict[str, Any]] = {}
    by_identity: dict[str, str] = {}
    bindings: dict[str, dict[str, Any]] = {}
    for corridor in batch.get("corridors", []):
        if not isinstance(corridor, dict) or not corridor.get("corridorId"):
            raise ValueError("corridor requires corridorId")
        for connection in corridor.get("connections", []):
            if not isinstance(connection, dict):
                raise ValueError(f"{corridor['corridorId']}: connection must be an object")
            connection_id = connection.get("connectionId")
            required = ("fromNodeId", "toNodeId", "mechanism", "direction")
            if not isinstance(connection_id, str) or not connection_id or any(not connection.get(key) for key in required):
                raise ValueError(f"{corridor['corridorId']}: incomplete connection")
            identity = canonical({key: connection.get(key) for key in (*required, "requires", "mapId")})
            previous_id = by_identity.get(identity)
            if previous_id is not None:
                if previous_id != connection_id:
                    # Different names for the same physical connection still
                    # share one generated edge; the first stable id owns it.
                    continue
                if shared[connection_id] != connection:
                    raise ValueError(f"conflicting shared connection: {connection_id}")
                continue
            if connection_id in shared and shared[connection_id] != connection:
                raise ValueError(f"conflicting shared connection id: {connection_id}")
            shared[connection_id] = {
                key: connection[key]
                for key in sorted(connection)
                if not key.startswith("_")
            }
            by_identity[identity] = connection_id
        for binding in corridor.get("acquisitions", []):
            if not isinstance(binding, dict):
                raise ValueError(f"{corridor['corridorId']}: acquisition binding must be an object")
            entity_id = binding.get("entityId")
            relation_id = binding.get("relationId")
            endpoint_index = binding.get("endpointIndex")
            relation = acquisitions.get(relation_id)
            if not isinstance(entity_id, str) or not entity_id or not isinstance(relation_id, str) or not isinstance(endpoint_index, int):
                raise ValueError(f"{corridor['corridorId']}: incomplete acquisition binding")
            if relation is None:
                raise ValueError(f"{corridor['corridorId']}: unknown relation {relation_id}")
            endpoints = relation.get("endpointInstances", [])
            if endpoint_index < 0 or endpoint_index >= len(endpoints):
                raise ValueError(f"{corridor['corridorId']}: invalid endpoint {relation_id}:{endpoint_index}")
            yielded = {item.get("item") for item in relation.get("items", []) if isinstance(item, dict)}
            if entity_id not in yielded:
                raise ValueError(f"{corridor['corridorId']}: {entity_id} is not yielded by {relation_id}")
            key = f"{entity_id}:{relation_id}:{endpoint_index}"
            row = {
                "bindingId": "corridor-binding-" + canonical(key)[:20],
                "corridorId": corridor["corridorId"],
                "entityId": entity_id,
                "relationId": relation_id,
                "endpointIndex": endpoint_index,
                "method": relation.get("method"),
                "sharedConnectionIds": sorted(set(binding.get("sharedConnectionIds", []))),
                "endpointIdentity": _endpoint_identity(endpoints[endpoint_index]),
            }
            for connection_id in row["sharedConnectionIds"]:
                if connection_id not in shared:
                    raise ValueError(f"{key}: unknown shared connection {connection_id}")
            if key in bindings and bindings[key] != row:
                raise ValueError(f"duplicate acquisition binding with conflicting ownership: {key}")
            bindings[key] = row
    projection = {
        "schema": CORRIDOR_PROJECTION_SCHEMA,
        "batchId": batch_id,
        "inputDigest": canonical(batch),
        "sharedConnections": sorted(shared.values(), key=lambda row: row["connectionId"]),
        "acquisitionBindings": sorted(bindings.values(), key=lambda row: row["bindingId"]),
        "stats": {
            "corridorCount": len(batch.get("corridors", [])),
            "sharedConnectionCount": len(shared),
            "acquisitionBindingCount": len(bindings),
            "uniquePhysicalBindings": len(bindings),
        },
    }
    projection["projectionDigest"] = canonical(projection)
    return projection


def prepare_corridor_file(batch_path: Path, acquisitions_path: Path, output_path: Path | None = None, *, check_only: bool = False) -> dict[str, Any]:
    batch = read_json(batch_path)
    acquisition_payload = read_json(acquisitions_path)
    acquisitions = {
        row.get("id"): row
        for row in acquisition_payload.get("relations", [])
        if isinstance(row, dict) and row.get("id")
    }
    projection = prepare_corridor_batch(batch, acquisitions)
    existing = None
    already_applied = False
    if output_path is not None and output_path.is_file():
        existing = read_json(output_path)
        already_applied = existing == projection
        if not check_only and not already_applied:
            write_json_atomic(output_path, projection)
    elif output_path is not None and not check_only:
        write_json_atomic(output_path, projection)
    return {
        "valid": True,
        "checkOnly": check_only,
        "alreadyApplied": already_applied,
        "batchId": projection["batchId"],
        "inputDigest": projection["inputDigest"],
        "projectionDigest": projection["projectionDigest"],
        **projection["stats"],
    }
