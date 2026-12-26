"""Project historical acquisition relations onto the verified routes of one snapshot. Attach a node only when both the relation and the physical endpoint match unambiguously.
将历史获取关系对应到同一快照中已核实的路线。只有关系和场景端点都能唯一确定时，才绑定路线节点。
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

_ENDPOINT_TABLE = "relation_endpoints"
_RELATION_TABLE = "relations"


def _readonly_sqlite_uri(database: Path | str) -> str:
    return Path(database).resolve().as_uri() + "?mode=ro"


def _text(value: Any) -> str | None:
    if isinstance(value, str):
        text = value.strip()
        return text or None
    return None


def endpoint_physical_identity(endpoint: Mapping[str, Any]) -> dict[str, Any]:
    """Reproduce the physical lookup key from the map, placement fields and coordinates rounded to six decimals.
    根据地图、场景布置字段和保留六位小数的坐标复原物件查找键。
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
    """Index published routes by relation and physical endpoint. Pending candidates cannot supply a node.
    按关系和物件端点为已发布路线建立索引，待审候选不参与节点绑定。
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
        # Flag duplicate claims so the retained entry cannot be used as a unique match.
        # 若多条路线指向同一端点，就标记冲突，避免把保留的首条记录视为唯一匹配。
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


def endpoint_identity_for(
    relation_id: str, endpoint: Mapping[str, Any]
) -> tuple[str | None, str | None]:
    """Use the shared identity rules to obtain a stable identifier and its basis.
    复用统一的端点编号规则，取得稳定编号和对应依据。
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
    """Annotate copies of the endpoints and attach routes only to unique matches.
    为端点副本补充身份信息，仅给唯一匹配的端点绑定路线。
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


def routing_acquisition_relations(
    relation_rows: Iterable[tuple[str, Any, Any, Sequence[Any]]],
    formal_index: Mapping[tuple[str, str], Mapping[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Build the snapshot's acquisition relations while retaining endpoints that lack a verified route.
    生成快照中的获取关系，同时保留暂缺可靠路线的端点。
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


def read_model_relation_ids(database: Path | str) -> list[str]:
    """Return the identifier of each stored relation in sorted order.
    按排序结果返回库中全部关系的编号。
    """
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
    """Read the requested relations and their endpoints in bounded batches.
    分批读取指定关系及其端点，限制每批查询规模。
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
                    # The normalized column may be the only stored copy of the physical instance identifier.
                    # 物件实例编号可能只保存在独立列中，因此读取端点时要补齐该字段。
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
    """Join the read model with the index of published routes.
    将读取模型中的关系与已发布路线索引匹配。
    """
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
    """Build the immutable acquisition projection for a single snapshot.
    生成单个快照对应的只读获取关系。
    """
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
