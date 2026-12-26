"""Bridge between registered acquisition identity and the routing service.

The player flow the product promises is

    search an object -> choose ONE concrete acquisition instance -> plan to it

and it needs three facts that must all come from the SAME activated version:

1. a **stable ``endpointId``** on the endpoint record the page renders;
2. the **acquisition relation** that owns that endpoint, reachable from the
   routing context (``routing/service.py`` resolves ``kind:"acquisition"`` against
   ``context.acquisition_relations``);
3. a **graph node** for that exact endpoint, reachable in the graph the same
   request is served with.

Measured state before this module existed (2026-10-10, snapshot
``3432d9ba83fad1b5db3299bc6b8633e4ddb9f2adec854c33004f502b284c754f``):

* ``data/v1/entities/acquisition-registry.json`` contains **zero** ``endpointId``
  fields, so the page had no stable id to send;
* ``server.py::_routing_context_loader`` returned no ``acquisitionRelations``, so
  the only relation list ``routing/service.py`` could see was the graph document's
  ``relations`` (13,812 *graph* relations, shape ``{id, from, to, type}``);
* **none** of the relation ids used by declared routes appears in that list, so a
  real ``POST /api/routes/plan`` answered
  ``404 object_not_found field='target.relationId'`` for every acquisition target.

This module fixes that without inventing anything:

* the endpoint id is derived by the project's **registered identity rules**
  (:mod:`data_maintenance.identity`), never from the array index, a display name,
  proximity or a mutable coordinate - so reordering the endpoint array cannot
  change it;
* the graph node is taken **only** from a *published* composable V5 route, which
  is the artefact that carries an evidence-backed navigable node per endpoint. An
  endpoint with no published route keeps **no** node id and is reported as
  unplannable rather than being pointed at a nearest or same-named node.

Nothing here writes data; every function is pure with respect to its inputs.
"""
from __future__ import annotations

import json
import hashlib
import sqlite3
from collections import Counter
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from data_maintenance import identity as identity_module

__all__ = [
    "endpoint_physical_identity",
    "endpoint_physical_key",
    "formal_endpoint_index",
    "endpoint_identity_for",
    "annotate_relation_endpoints",
    "routing_acquisition_relations",
    "load_relation_rows_from_read_model",
    "build_routing_relations_from_read_model",
    "read_model_relation_ids",
]

#: Read-model table holding the per-endpoint records the page is served.
_ENDPOINT_TABLE = "relation_endpoints"
_RELATION_TABLE = "relations"


def _readonly_sqlite_uri(database: Path | str) -> str:
    return Path(database).resolve().as_uri() + "?mode=ro"


def _text(value: Any) -> str | None:
    if isinstance(value, str):
        text = value.strip()
        return text or None
    return None


# --------------------------------------------------------------------------- #
# 1. the published-route index: (relationId, endpointPhysicalKey) -> exact graph node
# --------------------------------------------------------------------------- #
def endpoint_physical_identity(endpoint: Mapping[str, Any]) -> dict[str, Any]:
    """Return the V5 physical identity for one endpoint record.

    This deliberately mirrors the V5 projection contract: stable map and native
    occurrence fields plus coordinates rounded to the projection precision.
    Endpoint-array indexes are never part of the identity.
    """
    map_id = str(endpoint.get("map") or "")
    for suffix in (".msb.dcx", "_msb_dcx"):
        if map_id.endswith(suffix):
            map_id = map_id[:-len(suffix)]
    position = endpoint.get("position")
    canonical_position = None
    if isinstance(position, Mapping):
        try:
            canonical_position = {
                axis: round(float(position[axis]), 6)
                for axis in ("x", "y", "z")
            }
        except (KeyError, TypeError, ValueError):
            pass
    identity: dict[str, Any] = {
        "kind": endpoint.get("kind"),
        "map": map_id,
        "position": canonical_position,
    }
    for key in (
        "part", "instanceId", "entityId", "npcParamId", "talkId",
        "mapStudioLayer", "sourceLotRow", "sourcePositionIndex",
    ):
        if endpoint.get(key) is not None:
            identity[key] = endpoint[key]
    return identity


def endpoint_physical_key(endpoint: Mapping[str, Any]) -> str:
    payload = json.dumps(
        endpoint_physical_identity(endpoint),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return "sha256:" + hashlib.sha256(payload).hexdigest()


def formal_endpoint_index(v5_payload: Mapping[str, Any]) -> dict[tuple[str, str], dict[str, Any]]:
    """Index the PUBLISHED composable V5 routes by the endpoint they bind.

    ``candidateRoutes`` is deliberately not read: a candidate has no published
    navigable node, and treating it as one is exactly the defect this replaces.
    A malformed published row is skipped rather than guessed, so one bad record
    cannot silently relocate an unrelated endpoint.
    """
    index: dict[tuple[str, str], dict[str, Any]] = {}
    routes = v5_payload.get("routes")
    if not isinstance(routes, list):
        return index
    for row in routes:
        if not isinstance(row, Mapping):
            continue
        relation_id = _text(row.get("relationId"))
        physical_key = _text(row.get("endpointPhysicalKey"))
        node_id = _text(row.get("endpointNodeId"))
        route_id = _text(row.get("routeId"))
        raw_entity_ids = row.get("entityIds")
        if not isinstance(raw_entity_ids, list):
            raw_entity_ids = [row.get("entityId")]
        entity_ids = sorted({value for value in (_text(item) for item in raw_entity_ids) if value})
        if (relation_id is None or physical_key is None
                or not physical_key.startswith("sha256:")
                or len(physical_key) != len("sha256:") + 64
                or node_id is None or not entity_ids):
            continue
        key = (relation_id, physical_key)
        # Two published routes claiming the same physical endpoint would make the
        # node ambiguous. Keep the first and mark the collision so a caller can see
        # it instead of silently picking one.
        if key in index:
            index[key] = {**index[key], "ambiguous": True}
            continue
        index[key] = {
            "routeId": route_id,
            "entityIds": entity_ids,
            "endpointNodeId": node_id,
            "method": _text(row.get("method")),
            "mapId": _text(row.get("mapId")),
            "endpointIndex": row.get("endpointIndex"),
            "endpointPhysicalKey": physical_key,
            "ambiguous": False,
        }
    return index


# --------------------------------------------------------------------------- #
# 2. the stable endpoint id, from the registered identity rules
# --------------------------------------------------------------------------- #
def endpoint_identity_for(
    relation_id: str, endpoint: Mapping[str, Any]
) -> tuple[str | None, str | None]:
    """Return ``(endpointId, identityBasis)`` for one endpoint record.

    Delegates to :func:`data_maintenance.identity.legacy_endpoint_identity`, the
    project's registered rules. ``source_revision`` is accepted by that function
    but is deliberately not an identity input (identity must survive a revision
    bump), so the value passed here cannot leak into the id.
    """
    if not isinstance(endpoint, Mapping):
        return None, None
    if endpoint.get("endpointIdentityStatus") in {"ambiguous", "unavailable"}:
        return None, None
    declared_id = _text(endpoint.get("endpointId"))
    declared_basis = _text(endpoint.get("endpointIdentityBasis"))
    if declared_id is not None or declared_basis is not None:
        if (declared_id is None or not declared_id.startswith("endpoint-")
                or declared_basis not in {"native", "assigned"}):
            return None, None
        return declared_id, declared_basis
    relation = {"id": relation_id}
    try:
        endpoint_id, basis = identity_module.legacy_endpoint_identity(
            dict(endpoint), relation, source_revision="identity-rules-v1"
        )
    except (TypeError, ValueError, KeyError):
        return None, None
    return _text(endpoint_id), _text(basis)


def annotate_relation_endpoints(
    relation_id: str,
    endpoints: Sequence[Any],
    formal_index: Mapping[tuple[str, str], Mapping[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Return copies of ``endpoints`` carrying their stable id and route binding.

    Added fields (originals are preserved verbatim):

    * ``endpointId`` - the registered stable identity of this exact endpoint;
    * ``endpointIdentityBasis`` - ``"native"`` or ``"assigned"``, so a derived id
      is never presented as an exact native match;
    * ``formalRouteId`` / ``plannableRouteNodeId`` - present **only** when a
      published V5 route binds this exact ``(relationId, endpointPhysicalKey)``. Their
      absence is the honest signal that the endpoint is not plannable today.
    """
    formal_index = formal_index or {}
    result: list[dict[str, Any]] = []
    physical_key_counts = Counter(
        endpoint_physical_key(endpoint)
        for endpoint in endpoints
        if isinstance(endpoint, Mapping)
    )
    for endpoint in endpoints:
        if not isinstance(endpoint, Mapping):
            result.append(endpoint)  # type: ignore[arg-type]
            continue
        record = dict(endpoint)
        endpoint_id, basis = endpoint_identity_for(relation_id, record)
        if endpoint_id:
            record["endpointId"] = endpoint_id
        if basis:
            record["endpointIdentityBasis"] = basis
        physical_key = endpoint_physical_key(record)
        record["endpointPhysicalKey"] = physical_key
        binding = formal_index.get((relation_id, physical_key))
        if (binding and not binding.get("ambiguous")
                and physical_key_counts.get(physical_key) == 1):
            record["formalRouteId"] = binding.get("routeId")
            record["plannableRouteNodeId"] = binding.get("endpointNodeId")
        result.append(record)
    return result


# --------------------------------------------------------------------------- #
# 3. the relation shape routing/service.py resolves acquisition targets against
# --------------------------------------------------------------------------- #
def routing_acquisition_relations(
    relation_rows: Iterable[tuple[str, Any, Any, Sequence[Any]]],
    formal_index: Mapping[tuple[str, str], Mapping[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Build the ``acquisitionRelations`` list for a ``RuntimeContext``.

    ``relation_rows`` yields ``(relationId, entityIds, method, endpoint_records)``.
    Only endpoints that a published V5 route binds receive a ``nodeId`` and
    ``plannableRouteNodeId``; both name that exact formal endpoint node. The rest
    keep both fields ``None`` so ``routing/service.py`` answers
    ``endpoint ... carries no resolvable nodeId`` instead of planning to a
    same-named or neighbouring node. The explicit plannable field is also used
    by the player-facing acquisition selector, so it must survive this
    projection rather than being dropped while ``nodeId`` remains populated.
    """
    formal_index = formal_index or {}
    relations: list[dict[str, Any]] = []
    for relation_id, raw_entity_ids, method, endpoints in relation_rows:
        relation_id = _text(relation_id) or ""
        if not relation_id:
            continue
        if isinstance(raw_entity_ids, (list, tuple, set)):
            entity_ids = sorted({value for value in (_text(item) for item in raw_entity_ids) if value})
        else:
            entity_id = _text(raw_entity_ids)
            entity_ids = [entity_id] if entity_id else []
        projected: list[dict[str, Any]] = []
        endpoint_ids: set[str] = set()
        physical_key_counts = Counter(
            endpoint_physical_key(endpoint)
            for endpoint in (endpoints or [])
            if isinstance(endpoint, Mapping)
        )
        for endpoint in endpoints or []:
            if not isinstance(endpoint, Mapping):
                continue
            record = dict(endpoint)
            endpoint_id, _basis = endpoint_identity_for(relation_id, record)
            if endpoint_id and endpoint_id in endpoint_ids:
                raise ValueError(
                    f"relation {relation_id!r} has duplicate endpointId {endpoint_id!r}"
                )
            if endpoint_id:
                endpoint_ids.add(endpoint_id)
            physical_key = endpoint_physical_key(record)
            declared_physical_key = _text(record.get("endpointPhysicalKey"))
            if declared_physical_key is not None and declared_physical_key != physical_key:
                raise ValueError(
                    f"relation {relation_id!r} endpoint {endpoint_id!r} physical key changed"
                )
            record["endpointPhysicalKey"] = physical_key
            binding = formal_index.get((relation_id, physical_key))
            has_route = (
                endpoint_id is not None
                and
                bool(binding)
                and not binding.get("ambiguous")
                and physical_key_counts.get(physical_key) == 1
                and bool(set(entity_ids) & set(binding.get("entityIds", [])))
            )
            physical_instance_id = (
                _text(record.get("physicalInstanceId"))
                or _text(record.get("physical_instance_id"))
            )
            binding_ids = record.get("bindingIds")
            if not isinstance(binding_ids, list):
                binding_ids = identity_module.endpoint_bindings(record)
            projected.append(
                {
                    "endpointId": endpoint_id,
                    "endpointIdentityBasis": _basis,
                    "nodeId": binding.get("endpointNodeId") if has_route else None,
                    "plannableRouteNodeId": (
                        binding.get("endpointNodeId") if has_route else None
                    ),
                    "kind": _text(record.get("kind")),
                    "map": _text(record.get("map")) or _text(record.get("mapId")),
                    "bindingIds": [str(value) for value in binding_ids],
                    "physicalInstanceId": physical_instance_id,
                    "endpointIndex": record.get("endpointIndex"),
                    "endpointPhysicalKey": physical_key,
                    "formalRouteId": binding.get("routeId") if has_route else None,
                }
            )
        relations.append(
            {
                "id": relation_id,
                "entityId": entity_ids[0] if len(entity_ids) == 1 else None,
                "entityIds": entity_ids,
                "method": _text(method),
                "endpoints": projected,
            }
        )
    return relations


# --------------------------------------------------------------------------- #
# 4. sourcing the rows from the read model the server already serves
# --------------------------------------------------------------------------- #
def read_model_relation_ids(database: Path | str) -> list[str]:
    """Every relation id the read model holds, sorted (read-only connection)."""
    connection = sqlite3.connect(_readonly_sqlite_uri(database), uri=True)
    try:
        rows = connection.execute(
            f"SELECT DISTINCT relation_id FROM {_RELATION_TABLE} ORDER BY relation_id"
        ).fetchall()
    finally:
        connection.close()
    return [str(row[0]) for row in rows if row[0]]


def load_relation_rows_from_read_model(
    database: Path | str, relation_ids: Sequence[str]
) -> list[tuple[str, Any, Any, list[dict[str, Any]]]]:
    """Load ``(relationId, entityId, method, endpoints)`` for the given relations.

    Reads the same rows the catalog endpoint serves, so the id the page sends back
    is derived from exactly the record the page was shown. Relation and endpoint
    order is fixed by ``endpoint_index``/the requested id order, never by SQL row
    order, so the result is deterministic.
    """
    wanted = [str(value) for value in relation_ids if value]
    if not wanted:
        return []
    connection = sqlite3.connect(_readonly_sqlite_uri(database), uri=True)
    connection.row_factory = sqlite3.Row
    try:
        relations: dict[str, dict[str, Any]] = {}
        for start in range(0, len(wanted), 400):
            chunk = wanted[start : start + 400]
            placeholders = ",".join("?" for _ in chunk)
            for row in connection.execute(
                f"SELECT relation_id, relation_json FROM {_RELATION_TABLE}"
                f" WHERE relation_id IN ({placeholders})",
                chunk,
            ):
                payload: dict[str, Any] = {}
                try:
                    payload = json.loads(row["relation_json"])
                except (TypeError, ValueError):
                    payload = {}
                relations[str(row["relation_id"])] = payload
            endpoints: dict[str, dict[int, dict[str, Any]]] = {}
            for row in connection.execute(
                f"SELECT relation_id, endpoint_index, physical_instance_id, endpoint_json "
                f"FROM {_ENDPOINT_TABLE}"
                f" WHERE relation_id IN ({placeholders}) ORDER BY relation_id, endpoint_index",
                chunk,
            ):
                try:
                    record = json.loads(row["endpoint_json"])
                except (TypeError, ValueError):
                    continue
                if not isinstance(record, dict):
                    continue
                index = row["endpoint_index"]
                physical_instance_id = row["physical_instance_id"]
                if physical_instance_id:
                    serialized_id = (
                        _text(record.get("physicalInstanceId"))
                        or _text(record.get("physical_instance_id"))
                    )
                    if serialized_id and serialized_id != physical_instance_id:
                        raise ValueError(
                            "read-model endpoint JSON and physical_instance_id disagree "
                            f"for {row['relation_id']}[{index}]"
                        )
                    # Match player_entity_read_model._relation_from_row: this
                    # normalized column is the identity the catalog exposes to
                    # the page, although it is intentionally not duplicated in
                    # endpoint_json.
                    record.setdefault("physicalInstanceId", physical_instance_id)
                record.setdefault("endpointIndex", index)
                endpoints.setdefault(str(row["relation_id"]), {})[int(index)] = record
            rows: list[tuple[str, Any, Any, list[dict[str, Any]]]] = []
            for relation_id in chunk:
                payload = relations.get(relation_id)
                if payload is None:
                    continue
                by_index = endpoints.get(relation_id, {})
                ordered = [by_index[key] for key in sorted(by_index)]
                entity_ids = {
                    value for value in (
                        _text(item.get("item"))
                        for item in payload.get("items", [])
                        if isinstance(item, Mapping)
                    ) if value
                }
                for value in (payload.get("entityId"), payload.get("from")):
                    text_value = _text(value)
                    if text_value:
                        entity_ids.add(text_value)
                rows.append(
                    (
                        relation_id,
                        sorted(entity_ids),
                        payload.get("method"),
                        ordered,
                    )
                )
    finally:
        connection.close()
    return rows


def build_routing_relations_from_read_model(
    database: Path | str,
    v5_payload: Mapping[str, Any],
    *,
    only_relations_with_formal_routes: bool = True,
) -> list[dict[str, Any]]:
    """Convenience composition: read model + published V5 index -> routing list."""
    formal_index = formal_endpoint_index(v5_payload)
    if only_relations_with_formal_routes:
        relation_ids = sorted({relation_id for relation_id, _ in formal_index})
    else:
        relation_ids = read_model_relation_ids(database)
    rows = load_relation_rows_from_read_model(database, relation_ids)
    return routing_acquisition_relations(rows, formal_index)


def build_routing_context_artifact(
    database: Path | str,
    v5_payload: Mapping[str, Any],
    *,
    v5_sha256: str,
) -> dict[str, Any]:
    """Build the immutable routing projection that is published with one snapshot."""
    if not isinstance(v5_sha256, str) or len(v5_sha256) != 64:
        raise ValueError("v5_sha256 must be a lowercase SHA-256 hex digest")
    connection = sqlite3.connect(_readonly_sqlite_uri(database), uri=True)
    try:
        metadata = dict(connection.execute(
            "SELECT key, value FROM metadata WHERE key IN ('snapshot_id', 'input_hashes')"
        ).fetchall())
    finally:
        connection.close()
    if not metadata.get("snapshot_id") or not metadata.get("input_hashes"):
        raise ValueError("read-model metadata has no snapshot identity/input hashes")
    try:
        input_hashes = json.loads(metadata["input_hashes"])
    except (TypeError, ValueError) as exc:
        raise ValueError("read-model input_hashes metadata is invalid") from exc
    if input_hashes.get("formalComposableRoutesV5") != v5_sha256:
        raise ValueError(
            "read-model was built from a different formal V5 registry"
        )
    relations = build_routing_relations_from_read_model(database, v5_payload)
    if not relations:
        raise ValueError("published V5 registry yielded no acquisition routing relations")
    return {
        "schema": "elden-ring-routing-acquisition-context@1",
        "sourceArtifacts": {
            "readModelSnapshotId": metadata["snapshot_id"],
            "formalComposableRoutesV5Sha256": v5_sha256,
        },
        "relationCount": len(relations),
        "endpointCount": sum(len(row["endpoints"]) for row in relations),
        "acquisitionRelations": relations,
    }
