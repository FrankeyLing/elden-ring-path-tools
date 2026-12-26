#!/usr/bin/env python3
"""Assign stable identities to acquisition endpoints and migrate old references. Several endpoints may share an object, so physical instances have a separate namespace.
为获取端点分配稳定编号并迁移旧引用。多个端点可能对应同一件场景物件，因此物件实例单独编号。
"""
from __future__ import annotations

import hashlib
import json
from typing import Any as _Any
from typing import Iterable as _Iterable
from typing import Mapping as _Mapping
from typing import Sequence as _Sequence

__all__ = [
    "endpoint_identity",
    "physical_instance_identity",
    "endpoint_digest",
    "legacy_endpoint_identity",
    "adopt_legacy_endpoints",
    "build_migration_table",
    "resolve_legacy_reference",
    "classify_migration",
    "assert_not_recycled",
    "endpoint_bindings",
]

_DIGEST_LEN = 24

_ENDPOINT_PREFIX = "endpoint-"
_PHYSICAL_PREFIX = "physical-instance-"

_ENDPOINT_LIST_KEYS = ("endpoints", "endpointInstances", "instances", "endpointList")

# Check endpoint-specific keys from most to least precise.
# 按精确程度从高到低检查端点专用键。
_NATIVE_KEY_FIELDS = ("nativeId", "instanceKey")

# Shared physical keys also need a relation to identify one endpoint.
# 使用共享物件的键时，还需要关联关系才能确定端点。
_PHYSICAL_KEY_FIELDS = ("physicalInstanceId", "nodeId", "node", "physicalInstanceRef")

# A placement identifies a particular object within the map.
# 场景布置字段用于区分地图内具体放置的物件。
_PLACEMENT_KEY_FIELDS = (
    "part",
    "instanceId",
    "entityId",
    "model",
    "npcParamId",
    "sourceRecordId",
    "mapStudioLayer",
)

# Source row indices survive endpoint reordering.
# 端点重排不会改变来源表里的行号。
_SOURCE_INDEX_FIELDS = ("sourcePositionIndex", "sourceIndex")

# Exclude mutable labels, coordinates, evidence and existing identifiers from the fallback key.
# 生成备用键时排除可变的名称、坐标、证据和已有编号。
_FINGERPRINT_EXCLUDED = frozenset(
    {
        "position",
        "coordinate",
        "coordinates",
        "x",
        "y",
        "z",
        "name",
        "names",
        "label",
        "treasureName",
        "sourceEvidence",
        "evidence",
        "reason",
        "verification",
        "topologyBinding",
        "extra",
        "endpointId",
        "id",
        "stage",
    }
)

_BINDING_LIST_KEYS = ("bindingIds", "bindings", "bindingRefs")

_RETIRED_ID_KEYS = ("endpointId", "id", "retiredEndpointId")

_BASIS_NATIVE = "native"
_BASIS_ASSIGNED = "assigned"

_MIGRATION_ROW_KEYS = (
    "sourceRevision",
    "relationId",
    "endpointIndex",
    "oldEndpointDigest",
    "endpointId",
)


def _text(value: _Any) -> str | None:
    """Extract a nonempty scalar as trimmed text.
    取出非空标量并去掉文本首尾的空白。
    """
    if value is None:
        return None
    if isinstance(value, str):
        text = value.strip()
        return text or None
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    return None


def _sha256_hex(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _labelled_digest(prefix: str, text: str) -> str:
    return prefix + _sha256_hex(text)[:_DIGEST_LEN]


def _mapping(value: _Any) -> _Mapping[str, _Any]:
    return value if isinstance(value, _Mapping) else {}


def _relation_id(relation: _Mapping[str, _Any]) -> str:
    return _text(relation.get("id")) or _text(relation.get("relationId")) or "-"


def _relation_endpoint_records(relation: _Mapping[str, _Any]) -> list[_Any]:
    """Read endpoint records across legacy field names.
    按旧版本可能使用的字段名读取端点记录。
    """
    for key in _ENDPOINT_LIST_KEYS:
        value = relation.get(key)
        if isinstance(value, (list, tuple)):
            return list(value)
    return []


def _derive_scope(
    endpoint: _Mapping[str, _Any], relation: _Mapping[str, _Any]
) -> tuple[str, str]:
    """Resolve the source namespace and map using the endpoint and its relation.
    从端点和所属关系中确定来源命名空间与地图。
    """
    endpoint = _mapping(endpoint)
    relation = _mapping(relation)
    source_namespace = (
        _text(endpoint.get("sourceNamespace"))
        or _text(relation.get("sourceNamespace"))
        or _text(relation.get("source"))
        or _text(endpoint.get("namespace"))
        or _text(relation.get("namespace"))
        or "legacy"
    )
    map_id = (
        _text(endpoint.get("map"))
        or _text(endpoint.get("mapId"))
        or _text(relation.get("map"))
        or _text(relation.get("mapId"))
        or "-"
    )
    return source_namespace, map_id


def _declared_physical_key(endpoint: _Mapping[str, _Any]) -> str | None:
    """Read an explicitly declared physical key.
    读取记录中明确声明的物件实例键。
    """
    for field in _PHYSICAL_KEY_FIELDS:
        value = _text(endpoint.get(field))
        if value:
            return value
    return None


def _derived_physical_key(endpoint: _Mapping[str, _Any]) -> str | None:
    """Derive a physical key from placement fields shared across relations.
    从多条关系共用的场景布置字段推导物件实例键。
    """
    map_id = _text(endpoint.get("map")) or _text(endpoint.get("mapId"))
    for field in ("part", "instanceId", "entityId", "sourceRecordId"):
        value = _text(endpoint.get(field))
        if value:
            return f"{map_id or '-'}|{field}={value}"
    return None


def _physical_output_key(endpoint: _Mapping[str, _Any]) -> str | None:
    """Prefer a declared physical key over a derived one.
    优先采用显式声明的物件实例键。
    """
    return _declared_physical_key(endpoint) or _derived_physical_key(endpoint)


def _structural_projection(endpoint: _Mapping[str, _Any]) -> str | None:
    """Build a stable placement key only when the record supplies identifying fields.
    只有记录提供可识别的场景布置字段时才生成稳定的布置键。
    """
    parts: list[str] = []
    for field in _PLACEMENT_KEY_FIELDS + _SOURCE_INDEX_FIELDS:
        value = _text(endpoint.get(field))
        if value is not None:
            parts.append(f"{field}={value}")
    if not parts:
        return None
    return "|".join(parts)


def _assigned_fingerprint(endpoint: _Mapping[str, _Any]) -> str:
    """Use eligible scalar fields in a fixed order for records without placement identifiers.
    记录缺少布置编号时，按固定顺序取可用的标量字段生成指纹。
    """
    items: list[str] = []
    for key in sorted(endpoint):
        if key in _FINGERPRINT_EXCLUDED:
            continue
        value = endpoint[key]
        if isinstance(value, (_Mapping, list, tuple, set)):
            continue
        text = _text(value)
        if text is not None:
            items.append(f"{key}={text}")
    return "|".join(items)


def _derive_instance_key(
    endpoint: _Mapping[str, _Any], relation: _Mapping[str, _Any]
) -> tuple[str, str]:
    """Derive a key and record whether it was declared or assigned.
    生成实例键，同时标明该键来自原始记录还是由程序分配。
    """
    endpoint = _mapping(endpoint)
    relation_id = _relation_id(_mapping(relation))

    for field in _NATIVE_KEY_FIELDS:
        value = _text(endpoint.get(field))
        if value:
            return value, _BASIS_NATIVE

    # Scope the physical key by relation to keep shared placements distinguishable.
    # 按关系限定物件实例键，区分共用同一物件的多个端点。
    physical_key = _declared_physical_key(endpoint)
    if physical_key:
        return f"{relation_id}:{physical_key}", _BASIS_NATIVE

    # Record a key inferred from placement fields as assigned.
    # 从场景布置字段推导的键应标为程序分配。
    projection = _structural_projection(endpoint)
    if projection is not None:
        map_text = _text(endpoint.get("map")) or "-"
        return f"{relation_id}:map={map_text}|{projection}", _BASIS_ASSIGNED

    # Fall back to the available scalar fields or the endpoint's own bindings.
    # 缺少布置字段时，改用已有标量字段或该端点自身的绑定。
    kind = _text(endpoint.get("kind")) or _text(endpoint.get("endpointKind")) or "-"
    fingerprint = _assigned_fingerprint(endpoint)
    marker = fingerprint or ",".join(endpoint_bindings(endpoint)) or "-"
    return f"assigned:{relation_id}:{kind}:{marker}", _BASIS_ASSIGNED


def _migration_matches(
    migration_table: _Any,
    relation_id: str,
    source_revision: str,
    old_endpoint_digest: str,
) -> list[_Mapping[str, _Any]]:
    """Match the relation, source revision and original endpoint digest together.
    同时核对关系、来源版本和原端点摘要。
    """
    matches: list[_Mapping[str, _Any]] = []
    if not isinstance(migration_table, (list, tuple)):
        return matches
    for row in migration_table:
        if not isinstance(row, _Mapping):
            continue
        if _text(row.get("relationId")) != relation_id:
            continue
        if _text(row.get("sourceRevision")) != source_revision:
            continue
        if _text(row.get("oldEndpointDigest")) != old_endpoint_digest:
            continue
        matches.append(row)
    return matches


def _adopted_endpoint_ids(current_endpoints: _Any) -> set[str]:
    ids: set[str] = set()
    if not isinstance(current_endpoints, (list, tuple)):
        return ids
    for endpoint in current_endpoints:
        if not isinstance(endpoint, _Mapping):
            continue
        endpoint_id = _text(endpoint.get("endpointId")) or _text(endpoint.get("id"))
        if endpoint_id:
            ids.add(endpoint_id)
    return ids


def endpoint_identity(
    *,
    source_namespace: str,
    map_id: str,
    instance_key: str,
    stage: str | None = None,
) -> str:
    """Identify an endpoint by source, map, instance and stage. Renaming or reordering it must preserve its identifier.
    按来源、地图、实例和阶段确定端点编号。改名或调整端点顺序时编号不变。
    """
    namespace_text = _text(source_namespace) or "-"
    map_text = _text(map_id) or "-"
    instance_text = _text(instance_key) or "-"
    stage_text = _text(stage) or "-"
    raw = f"{namespace_text}:{map_text}:{instance_text}:{stage_text}"
    return _labelled_digest(_ENDPOINT_PREFIX, raw)


def physical_instance_identity(
    *, source_namespace: str, map_id: str, instance_key: str
) -> str:
    """Give a physical instance one identifier across the endpoints that share it.
    共用同一场景物件的端点使用同一个物件实例编号。
    """
    namespace_text = _text(source_namespace) or "-"
    map_text = _text(map_id) or "-"
    instance_text = _text(instance_key) or "-"
    raw = f"{namespace_text}:{map_text}:{instance_text}"
    return _labelled_digest(_PHYSICAL_PREFIX, raw)


def endpoint_digest(endpoint: dict) -> str:
    """Digest the full canonical legacy record to detect changes during migration.
    按完整的规范化旧记录计算摘要，供迁移时检查内容变化。
    """
    if not isinstance(endpoint, _Mapping):
        raise TypeError("endpoint_digest() expects a mapping (legacy endpoint record)")
    canonical = json.dumps(
        dict(endpoint),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        default=str,
    )
    return _sha256_hex(canonical)


def legacy_endpoint_identity(
    endpoint: dict, relation: dict, *, source_revision: str
) -> tuple[str, str]:
    """Keep the source revision in the migration table so a new revision can reuse a stable identifier.
    来源版本单独记入迁移表，使新版本能沿用同一端点编号。
    """
    record = _mapping(endpoint)
    rel = _mapping(relation)
    source_namespace, map_id = _derive_scope(record, rel)
    instance_key, basis = _derive_instance_key(record, rel)
    stage = _text(record.get("stage"))
    endpoint_id = endpoint_identity(
        source_namespace=source_namespace,
        map_id=map_id,
        instance_key=instance_key,
        stage=stage,
    )
    return endpoint_id, basis


def adopt_legacy_endpoints(
    relation: dict,
    *,
    source_revision: str,
    migration_table: dict | None = None,
) -> dict:
    """Return a new relation with stable endpoints and keep their original indices for migration.
    返回包含稳定端点编号的新关系，并保留旧序号供迁移使用。
    """
    rel = _mapping(relation)
    if not isinstance(relation, _Mapping):
        raise TypeError("adopt_legacy_endpoints() expects a relation mapping")

    relation_id = _relation_id(rel)
    records = _relation_endpoint_records(rel)
    # Carry retired identifiers forward to prevent reuse.
    # 保留已停用的编号，防止再次分配。
    raw_retired = rel.get("retiredEndpoints")
    retired = (
        list(raw_retired)
        if isinstance(raw_retired, (list, tuple))
        else _normalize_retired(raw_retired)
    )
    known = (
        list(migration_table.get("rows", []))
        if isinstance(migration_table, _Mapping)
        else migration_table
    )

    endpoints: list[dict] = []
    for index, record in enumerate(records):
        if not isinstance(record, _Mapping):
            raise TypeError(
                f"relation {relation_id!r}: endpoint #{index} is not a mapping"
            )
        digest = endpoint_digest(dict(record))
        endpoint_id, basis = legacy_endpoint_identity(
            dict(record), dict(rel), source_revision=source_revision
        )

        reuse = _migration_matches(known, relation_id, source_revision, digest)
        if len(reuse) == 1:
            row_index = reuse[0].get("endpointIndex")
            if isinstance(row_index, int) and row_index == index:
                table_id = _text(reuse[0].get("endpointId"))
                if table_id:
                    endpoint_id = table_id

        assert_not_recycled(endpoint_id, retired)

        source_namespace, map_id = _derive_scope(record, rel)
        physical_key = _physical_output_key(record)
        physical_id = (
            physical_instance_identity(
                source_namespace=source_namespace,
                map_id=map_id,
                instance_key=physical_key,
            )
            if physical_key
            else None
        )

        endpoints.append(
            {
                "endpointId": endpoint_id,
                "nodeId": _text(record.get("nodeId")) or _text(record.get("node")),
                "kind": _text(record.get("kind")) or _text(record.get("endpointKind")),
                "map": _text(record.get("map"))
                or _text(record.get("mapId"))
                or _text(rel.get("map"))
                or _text(rel.get("mapId")),
                "bindingIds": endpoint_bindings(record),
                "physicalInstanceId": physical_id,
                "identityBasis": basis,
                "endpointIndex": index,
            }
        )

    return {
        "id": _text(rel.get("id")) or _text(rel.get("relationId")),
        "entityId": _text(rel.get("entityId")) or _text(rel.get("entity")),
        "method": _text(rel.get("method")),
        "consumable": rel.get("consumable", False),
        "endpoints": endpoints,
        "retiredEndpoints": retired,
    }


def _normalize_retired(value: _Any) -> list[str]:
    """Normalize retired records and plain identifiers to a list of strings.
    将停用记录和直接提供的编号整理成字符串列表。
    """
    if value is None:
        return []
    if isinstance(value, (str, bytes)):
        text = _text(value)
        return [text] if text else []
    if not isinstance(value, (list, tuple, set)):
        return []
    retired: list[str] = []
    for item in value:
        if isinstance(item, _Mapping):
            found = None
            for key in _RETIRED_ID_KEYS:
                found = _text(item.get(key))
                if found:
                    break
            if found:
                retired.append(found)
        else:
            text = _text(item)
            if text:
                retired.append(text)
    return retired


def build_migration_table(relation: dict, *, source_revision: str) -> list[dict]:
    """Bind each legacy position and record digest to its stable endpoint in this source revision.
    按来源版本把旧位置与原始记录摘要对应到稳定端点编号。
    """
    rel = _mapping(relation)
    if not isinstance(relation, _Mapping):
        raise TypeError("build_migration_table() expects a relation mapping")

    relation_id = _relation_id(rel)
    records = _relation_endpoint_records(rel)
    adopted = adopt_legacy_endpoints(relation, source_revision=source_revision)

    rows: list[dict] = []
    for endpoint in adopted["endpoints"]:
        index = endpoint["endpointIndex"]
        record = records[index] if 0 <= index < len(records) else None
        rows.append(
            {
                "sourceRevision": source_revision,
                "relationId": relation_id,
                "endpointIndex": index,
                "oldEndpointDigest": (
                    endpoint_digest(dict(record))
                    if isinstance(record, _Mapping)
                    else ""
                ),
                "endpointId": endpoint["endpointId"],
            }
        )
    return rows


def resolve_legacy_reference(
    relation_id: str,
    endpoint_index: int,
    old_endpoint_digest: str,
    *,
    migration_table: list[dict],
    source_revision: str,
) -> str | None:
    """Resolve a legacy reference only when its complete migration key has one match.
    只有迁移键完整且匹配唯一时，才返回对应的端点编号。
    """
    matches = _migration_matches(
        migration_table, relation_id, source_revision, old_endpoint_digest
    )
    if len(matches) != 1:
        return None
    row = matches[0]
    row_index = row.get("endpointIndex")
    if not isinstance(row_index, int) or row_index != endpoint_index:
        return None
    return _text(row.get("endpointId"))


def classify_migration(
    relation_id: str,
    endpoint_index: int,
    old_endpoint_digest: str,
    *,
    migration_table: list[dict],
    source_revision: str,
    current_endpoints: list[dict],
) -> dict:
    """Distinguish a missing migration from an ambiguous match. A reordered endpoint cannot stand in for its former neighbor.
    区分迁移记录缺失和匹配有歧义两种情况。端点重排后，不得用邻近端点替代原记录。
    """
    matches = _migration_matches(
        migration_table, relation_id, source_revision, old_endpoint_digest
    )
    if not matches:
        return {
            "status": "unresolved",
            "endpointId": None,
            "reason": (
                "no migration row for relationId=%r sourceRevision=%r "
                "oldEndpointDigest=%r" % (relation_id, source_revision, old_endpoint_digest)
            ),
        }
    if len(matches) > 1:
        return {
            "status": "ambiguous",
            "endpointId": None,
            "reason": (
                "%d migration rows share relationId=%r sourceRevision=%r "
                "oldEndpointDigest=%r; digest is not unique"
                % (len(matches), relation_id, source_revision, old_endpoint_digest)
            ),
        }

    row = matches[0]
    row_index = row.get("endpointIndex")
    if not isinstance(row_index, int) or row_index != endpoint_index:
        return {
            "status": "ambiguous",
            "endpointId": None,
            "reason": (
                "migration row for oldEndpointDigest=%r sits at endpointIndex=%r "
                "but %r was requested (endpoint array was reordered); "
                "refusing to substitute a neighbouring endpoint"
                % (old_endpoint_digest, row_index, endpoint_index)
            ),
        }

    endpoint_id = _text(row.get("endpointId"))
    if not endpoint_id:
        return {
            "status": "unresolved",
            "endpointId": None,
            "reason": "migration row has no endpointId",
        }

    present = _adopted_endpoint_ids(current_endpoints)
    if endpoint_id not in present:
        return {
            "status": "unresolved",
            "endpointId": None,
            "reason": (
                "endpointId %r from the migration row is not present in the "
                "current endpoints of relation %r" % (endpoint_id, relation_id)
            ),
        }

    return {
        "status": "resolved",
        "endpointId": endpoint_id,
        "reason": (
            "unique migration row at endpointIndex=%d(sourceRevision=%r, digest match)"
            % (endpoint_index, source_revision)
        ),
    }


def assert_not_recycled(new_id: str, retired_ids: _Iterable[_Any] | None) -> None:
    """Reject any attempt to reissue a retired identifier.
    拒绝重新分配已停用的编号。
    """
    if retired_ids is None:
        return
    retired = set(_normalize_retired(retired_ids))
    if isinstance(retired_ids, (str, bytes)):
        text = _text(retired_ids)
        retired = {text} if text else set()
    if new_id in retired:
        raise ValueError(
            f"endpoint id {new_id!r} was retired and may never be reissued"
        )


def endpoint_bindings(endpoint: dict) -> list[str]:
    """Preserve every distinct binding declared on this endpoint in a stable order.
    保留该端点声明的全部绑定，去重后按固定顺序排列。
    """
    record = _mapping(endpoint)
    raw: _Sequence[_Any] | None = None
    for key in _BINDING_LIST_KEYS:
        value = record.get(key)
        if isinstance(value, (list, tuple, set)):
            raw = list(value)
            break
    if raw is None:
        return []
    collected: set[str] = set()
    for item in raw:
        if isinstance(item, _Mapping):
            found = None
            for key in ("id", "bindingId", "binding"):
                found = _text(item.get(key))
                if found:
                    break
            if found:
                collected.add(found)
        else:
            text = _text(item)
            if text:
                collected.add(text)
    return sorted(collected)
