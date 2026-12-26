"""Validate and plan change batches before preparation. Apply operations to a copy so later failures cannot leave partial edits in the original records.
准备候选版本前，先校验变更批次并生成计划。各项操作只改动副本，避免后续失败时在原记录中留下部分修改。
"""
from __future__ import annotations

import copy
import datetime as _datetime
import os
from pathlib import Path
from typing import Any, Mapping

from data_maintenance import contract as batch_contract
from data_maintenance.release_records import digest as _content_digest, read, write
from scripts.snapshot_reader import load_active_artifact_manifest


ERROR_BATCH_ID_CONFLICT = "batch_id_conflict"
ERROR_STAGE_CONFLICT = "stage_conflict"
ERROR_SHARED_OBJECT_CONFLICT = "shared_object_conflict"
ERROR_DANGLING_EDGE_REFERENCE = "dangling_edge_reference"
ERROR_EVIDENCE_CONFLICT = "evidence_conflict"
ERROR_UNSUPPORTED_RECORD_TYPE = "unsupported_record_type"
ERROR_UNSUPPORTED_ACTION = "unsupported_action"
ERROR_MISSING_EXPECTED_DIGEST = "missing_expected_digest"
ERROR_BATCH_NOT_FOUND = "batch_not_found"

ACTIONS: tuple[str, ...] = (
    "add", "replace", "retire", "revoke_assertion", "revoke_evidence", "restore",
)

# These actions must identify the content they expect to replace.
# 执行这些操作前必须指明预期修改的内容。
_ACTIONS_REQUIRING_BEFORE_DIGEST = ("replace", "retire", "revoke_assertion",
                                   "revoke_evidence")

_RETIRED_STATE = "retired"


class ChangeNotFound(Exception):
    """The requested batch or record is missing.
    指定的批次或记录不存在。
    """

    def __init__(self, message: str = "", *, field: str | None = None,
                 error_code: str = ERROR_BATCH_NOT_FOUND):
        self.status_code = 404
        self.error_code = error_code
        self.field = field
        self.message = str(message)
        super().__init__(f"[404/{self.error_code}] field={field!r} {self.message}".rstrip())


class ChangeConflict(Exception):
    """Describe a rejected change and its cause.
    说明拒绝的变更及其原因。
    """

    def __init__(self, status_code: int, error_code: str, field: str | None = None,
                 message: str = ""):
        self.status_code = int(status_code)
        self.error_code = str(error_code)
        self.field = field
        self.message = str(message)
        super().__init__(
            f"[{self.status_code}/{self.error_code}] field={field!r} {self.message}".rstrip())

    def as_dict(self) -> dict[str, Any]:
        return {"statusCode": self.status_code, "errorCode": self.error_code,
                "field": self.field, "message": self.message}


def _now() -> str:
    return _datetime.datetime.now(_datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _sorted_unique(values: Any) -> list[str]:
    if values is None:
        return []
    if isinstance(values, (str, bytes)):
        return [str(values)]
    try:
        return sorted({str(item) for item in values})
    except TypeError:
        return []


def _read_json(path: str, default: Any = None) -> Any:
    try:
        return read(Path(path))
    except FileNotFoundError:
        return default


class MemoryStore:
    """Store batches in memory for the duration of this process.
    在当前进程内保存批次。
    """

    def __init__(self, *, active_records: dict | None = None,
                 active_snapshot_id: str = "snapshot:active",
                 source_revision: str = "rev:1",
                 revoked: list | None = None,
                 batch_records: dict | None = None):
        self._batches: dict[str, dict] = dict(batch_records or {})
        self._active_records: dict = copy.deepcopy(active_records or {})
        self._active_snapshot_id = str(active_snapshot_id)
        self._source_revision = str(source_revision)
        self._revoked: list = copy.deepcopy(list(revoked or []))

    def load_batch_record(self, batch_id: str) -> dict | None:
        record = self._batches.get(str(batch_id))
        return copy.deepcopy(record) if record is not None else None

    def save_batch_record(self, record: dict) -> None:
        self._batches[str(record.get("batchId"))] = copy.deepcopy(record)

    def list_batch_records(self) -> list[dict]:
        return [copy.deepcopy(self._batches[key]) for key in sorted(self._batches)]

    def load_active_records(self) -> dict:
        return copy.deepcopy(self._active_records)

    def load_active_snapshot_id(self) -> str:
        return self._active_snapshot_id

    def load_revoked_objects(self) -> list[dict]:
        return copy.deepcopy(self._revoked)

    def load_source_revision(self) -> str:
        return self._source_revision


class FileStore:
    """Persist maintenance records under the specified data root.
    在指定数据根目录下保存维护记录。
    """

    def __init__(self, root: str):
        self.root = os.path.abspath(root)
        self._base = os.path.join(self.root, ".local-work", "data-maintenance")
        self._batches_dir = os.path.join(self._base, "batches")

    def _batch_path(self, batch_id: str) -> str:
        safe = "".join(ch if (ch.isalnum() or ch in "-_.") else "_" for ch in str(batch_id))
        return os.path.join(self._batches_dir, f"{safe}.json")

    def load_batch_record(self, batch_id: str) -> dict | None:
        return _read_json(self._batch_path(batch_id), None)

    def save_batch_record(self, record: dict) -> None:
        write(self._batch_path(record.get("batchId")), record)

    def list_batch_records(self) -> list[dict]:
        if not os.path.isdir(self._batches_dir):
            return []
        records = []
        for name in sorted(os.listdir(self._batches_dir)):
            if name.endswith(".json"):
                payload = _read_json(os.path.join(self._batches_dir, name), None)
                if isinstance(payload, dict):
                    records.append(payload)
        return records

    def load_active_records(self) -> dict:
        return _read_json(os.path.join(self._base, "active-records.json"), {}) or {}

    def load_active_snapshot_id(self) -> str | None:
        pointer = load_active_artifact_manifest(Path(self.root))
        return pointer["snapshotId"] if pointer else None

    def load_revoked_objects(self) -> list[dict]:
        payload = _read_json(os.path.join(self._base, "revocation-floor.json"), None)
        if isinstance(payload, dict) and isinstance(payload.get("revoked"), list):
            return list(payload["revoked"])
        return []

    def load_source_revision(self) -> str | None:
        payload = _read_json(os.path.join(self._base, "source-revision.json"), None)
        return payload.get("sourceRevision") if isinstance(payload, dict) else None


def receive_batch(batch: Mapping[str, Any], *, store: Any) -> dict:
    """Reuse a batch only when its identifier and canonical content both match.
    批次编号和规范化后的内容都相同时才能复用原批次。
    """
    validated = batch_contract.validate_batch(batch)

    batch_id = str(validated.get("batchId"))
    digest = batch_contract.canonical_batch_digest(validated)

    existing = store.load_batch_record(batch_id)
    if isinstance(existing, dict):
        existing_digest = existing.get("batchDigest")
        if existing_digest == digest:
            reused = dict(existing)
            reused["idempotent"] = True
            reused["reused"] = True
            # Cleaning up prepared files must not erase a successful activation.
            # 清理候选文件后也要保留启用成功的记录。
            return reused
        raise ChangeConflict(
            409, ERROR_BATCH_ID_CONFLICT, "batchId",
            f"batchId {batch_id!r} already exists with different content "
            f"(existing digest {existing_digest!r}, submitted {digest!r}); "
            "an id identifies one immutable batch")

    record = {
        "schema": "data-change-record@1",
        "batchId": batch_id,
        "batchDigest": digest,
        "state": "received",
        "activationSequence": None,
        "sourceRevision": validated.get("baseSourceRevision"),
        "expectedActiveSnapshotId": validated.get("expectedActiveSnapshotId"),
        "owner": validated.get("owner"),
        "reason": validated.get("reason"),
        "operations": copy.deepcopy(validated.get("operations") or []),
        "attempts": [],
        "createdAt": _now(),
    }
    store.save_batch_record(record)
    fresh = copy.deepcopy(record)
    fresh["idempotent"] = False
    fresh["reused"] = False
    return fresh


# Only these explicit values delegate the digest calculation to the tool.
# 只有显式提供这些值时，才由工具计算原内容摘要。
_BEFORE_DIGEST_DELEGATION_SENTINELS: frozenset[str] = frozenset({
    "computed-by-tool", "computed_by_tool", "tool-computed", "auto",
})


def _expected_before_matches(expected: Any, current: Any) -> tuple[bool, str]:
    """Compare against current content and return the digest used for the decision.
    核对当前内容，返回是否匹配以及本次使用的摘要。
    """
    fields = _record_fields(current)
    computed_fields = _content_digest(fields)
    computed_record = _content_digest(dict(current) if isinstance(current, Mapping)
                                      else {})
    stored = str(fields.get("contentDigest") or "")
    recorded = str(dict(current).get("contentDigest") or "") \
        if isinstance(current, Mapping) else ""
    text = str(expected)
    if text in _BEFORE_DIGEST_DELEGATION_SENTINELS:
        return True, (stored or recorded or computed_fields)
    return text in {computed_fields, computed_record, stored, recorded}, text


def _operation_records(record: Any) -> dict:
    if not isinstance(record, Mapping):
        return {}
    fields = record.get("fields")
    return dict(fields) if isinstance(fields, Mapping) else dict(record)


def _record_is_effective(record: Any) -> bool:
    if not isinstance(record, Mapping):
        return False
    if record.get("retired") or record.get("revoked"):
        return False
    state = record.get("state")
    return not (isinstance(state, str) and state in {_RETIRED_STATE, "revoked", "invalid"})


def _effective_records(active_records: Mapping[str, Any] | None) -> dict:
    if not isinstance(active_records, Mapping):
        return {}
    effective: dict = {}
    for key, value in active_records.items():
        if isinstance(value, Mapping):
            effective[str(key)] = value
    return effective


def _flatten_groups(records: Mapping[str, Any]) -> dict:
    flat: dict = {}
    for key, value in records.items():
        if isinstance(value, Mapping) and "recordType" in value:
            flat[str(key)] = value
        elif isinstance(value, Mapping):
            for inner_key, inner in value.items():
                flat[str(inner_key)] = inner
    return flat


_SHARED_OBJECT_KEYS: tuple[str, ...] = (
    "merchantInstanceId", "physicalInstanceId", "endpointPhysicalInstanceId",
    "sharedObjectId", "instanceId", "physicalInstance", "merchantId",
)


def _shared_object_ids(record: Any) -> list[str]:
    """Include shared objects referenced inside endpoint lists, such as a merchant used by several purchases.
    一并检查端点列表中引用的共享对象，例如多条购买关系共用的商人。
    """
    ids: set[str] = set()

    def walk(node: Any, depth: int = 0) -> None:
        if depth > 4:
            return
        if isinstance(node, Mapping):
            for key, value in node.items():
                if key in _SHARED_OBJECT_KEYS and isinstance(value, str) and value:
                    ids.add(value)
                elif isinstance(value, (Mapping, list)):
                    walk(value, depth + 1)
        elif isinstance(node, (list, tuple)):
            for item in node:
                walk(item, depth + 1)

    walk(record)
    return sorted(ids)


def _co_users_of_shared_object(records: Mapping[str, Any], shared_id: str,
                               exclude: str) -> list[str]:
    """Find the other records that refer to this shared object.
    查找引用同一共享对象的其他记录。
    """
    return sorted(
        str(key) for key, value in records.items()
        if str(key) != exclude and isinstance(value, Mapping)
        and shared_id in _shared_object_ids(value))


def detect_conflicts(batch: Any, records: Any = None, *, store: Any = None,
                     active_records: Mapping[str, Any] | None = None,
                     operations: Any = None) -> list[dict]:
    """Identify conflicts and shared dependencies before applying any change.
    应用变更前找出冲突和共用的依赖对象。
    """
    batch_payload, record_payload = _split_batch_and_records(
        batch, records, explicit_batch=operations, explicit_records=None)
    if operations is not None and isinstance(records, Mapping):
        batch_payload, record_payload = _split_batch_and_records(
            records, None, explicit_batch=operations, explicit_records=None)
    if batch_payload is None:
        batch_payload = {}

    operations_list = list(batch_payload.get("operations") or [])
    effective_source = active_records
    if effective_source is None and isinstance(record_payload, Mapping) and record_payload:
        effective_source = record_payload
    effective_source = effective_source or {}

    claimed: dict[str, str] = {}
    list_records = getattr(store, "list_batch_records", None) if store is not None else None
    if callable(list_records):
        for record in list_records() or []:
            if not isinstance(record, Mapping):
                continue
            other_id = str(record.get("batchId"))
            if other_id == str(batch_payload.get("batchId")):
                continue
            for operation in record.get("operations") or []:
                if isinstance(operation, Mapping) and operation.get("recordId"):
                    claimed[str(operation["recordId"])] = other_id

    conflicts: list[dict] = []
    effective = _effective_records(effective_source)
    flat = _flatten_groups(effective)

    retired_ids: set[str] = set()
    for operation in operations_list:
        if isinstance(operation, Mapping):
            if str(operation.get("action") or "") == "retire" and operation.get("recordId"):
                retired_ids.add(str(operation["recordId"]))
    revoked_source = store.load_revoked_objects() if store is not None else []
    for entry in revoked_source or []:
        if isinstance(entry, Mapping) and entry.get("recordId"):
            retired_ids.add(str(entry["recordId"]))

    for operation in operations_list:
        if not isinstance(operation, Mapping):
            continue
        operation_id = str(operation.get("operationId") or "")
        record_id = str(operation.get("recordId") or "")
        record_type = str(operation.get("recordType") or "")
        action = str(operation.get("action") or "")
        # Resolve the same effective record for every check on this operation.
        # 同一项操作的全部检查都使用同一条生效记录。
        record = flat.get(record_id)

        if record_type not in {"acquisition_relation", "route_edge", "map_anchor",
                               "source_block", "condition_definition", "entity_alias"}:
            conflicts.append({
                "errorCode": ERROR_UNSUPPORTED_RECORD_TYPE,
                "operationId": operation_id, "recordId": record_id,
                "reason": f"记录类型 {record_type!r} 不在第一阶段支持范围内",
            })
        if action not in ACTIONS:
            conflicts.append({
                "errorCode": ERROR_UNSUPPORTED_ACTION,
                "operationId": operation_id, "recordId": record_id,
                "reason": f"变更动作 {action!r} 不是六种受支持动作之一",
            })

        # Reject overlapping writes from different batches.
        # 拒绝不同批次对同一记录的重叠写入。
        other = claimed.get(record_id)
        if other:
            conflicts.append({
                "errorCode": ERROR_SHARED_OBJECT_CONFLICT,
                "operationId": operation_id, "recordId": record_id,
                "otherBatchId": other,
                "reason": f"记录 {record_id!r} 已被批次 {other!r} 处理；"
                          "后批必须明确冲突，不得覆盖已生效内容",
            })

        # Name the remaining users of every shared object before retiring this record.
        # 停用记录前，列出各个共享对象仍有哪些使用者。
        if action == "retire" and record is not None:
            for shared_id in _shared_object_ids(record):
                co_users = _co_users_of_shared_object(flat, shared_id, record_id)
                conflicts.append({
                    "errorCode": ERROR_SHARED_OBJECT_CONFLICT,
                    "operationId": operation_id, "recordId": record_id,
                    "sharedObjectId": shared_id, "dependents": co_users,
                    "inboundDependencies": sorted({shared_id, *co_users}),
                    "reason": f"retire {record_id!r} 的入向依赖：共享对象 {shared_id!r}"
                              + (f" 仍被 {co_users} 使用" if co_users else " 本身保留")
                              + "；不隐式删除共享对象",
                })

        # Removing a referenced node would leave dangling roads.
        # 删除仍有道路指向的节点会让道路失去端点。
        if action == "retire" and record_type in {"route_node", "node"}:
            dependents = sorted(
                key for key, value in flat.items()
                if isinstance(value, Mapping) and value.get("recordType") == "route_edge"
                and isinstance(_operation_records(value), Mapping)
                and record_id in {str(_operation_records(value).get("from")),
                                  str(_operation_records(value).get("to"))})
            if dependents:
                conflicts.append({
                    "errorCode": ERROR_DANGLING_EDGE_REFERENCE,
                    "operationId": operation_id, "recordId": record_id,
                    "dependents": dependents,
                    "reason": f"节点 {record_id!r} 被删除但道路 {dependents} 仍指向它；"
                              "这属于输入错误，必须同批显式处理相关道路，不能静默修补",
                })

        fields = _operation_records(record) if record is not None else {}

        # Retiring a purchase must preserve the merchant shared by other purchases.
        # 停用购买关系时必须保留其他购买关系共用的商人。
        if action in {"retire", "revoke_assertion"} \
                and record_type == "acquisition_relation" and record is not None:
            instance = fields.get("endpointPhysicalInstanceId") or fields.get("physicalInstanceId")
            if instance:
                co_users = sorted(
                    key for key, value in flat.items()
                    if key != record_id and isinstance(value, Mapping)
                    and value.get("recordType") == "acquisition_relation"
                    and (_operation_records(value).get("endpointPhysicalInstanceId")
                         or _operation_records(value).get("physicalInstanceId")) == instance)
                if co_users:
                    conflicts.append({
                        "errorCode": ERROR_SHARED_OBJECT_CONFLICT,
                        "operationId": operation_id, "recordId": record_id,
                        "sharedObjectId": str(instance), "dependents": co_users,
                        "reason": f"物理实例 {instance!r} 被 {co_users} 等其他商品关系共享；"
                                  "删除本关系不得隐式删除该共享对象",
                    })

        # A corridor may still serve routes to other destinations.
        # 其他目的地的路线也可能经过同一通道。
        if action == "retire" and record_type == "route_edge" and record is not None:
            corridor = (str(fields.get("from") or ""), str(fields.get("to") or ""))
            if any(corridor):
                co_users = sorted(
                    key for key, value in flat.items()
                    if key != record_id and isinstance(value, Mapping)
                    and value.get("recordType") == "route_edge"
                    and (str(_operation_records(value).get("from") or ""),
                         str(_operation_records(value).get("to") or "")) == corridor)
                if co_users:
                    conflicts.append({
                        "errorCode": ERROR_SHARED_OBJECT_CONFLICT,
                        "operationId": operation_id, "recordId": record_id,
                        "sharedCorridor": list(corridor), "dependents": co_users,
                        "reason": f"走廊 {corridor} 仍被 {co_users} 使用；"
                                  "不得删除其他目标共用的共享走廊",
                    })

        # A rule change on a shared road affects every user of that road.
        # 共用道路的通行规则变动会影响经过该路的全部路线。
        if action == "replace" and record_type == "route_edge" and record is not None:
            payload = operation.get("payload")
            new_fields = payload.get("fields") if isinstance(payload, Mapping) else None
            if isinstance(new_fields, Mapping) and "requires" in new_fields:
                old_requires = _sorted_unique(fields.get("requires"))
                new_requires = _sorted_unique(new_fields.get("requires"))
                if old_requires != new_requires:
                    conflicts.append({
                        "errorCode": ERROR_SHARED_OBJECT_CONFLICT,
                        "operationId": operation_id, "recordId": record_id,
                        "before": old_requires, "after": new_requires,
                        "reason": f"道路 {record_id!r} 的通行条件由 {old_requires} "
                                  f"改为 {new_requires}；共享道路条件变化必须明确报告",
                    })

        # A pending declaration may still depend on this place.
        # 待处理批次可能仍然引用这个地点。
        if action == "retire" and record_type in {"map_anchor", "condition_definition",
                                                  "entity_alias"}:
            referenced = sorted(
                key for key, value in flat.items()
                if isinstance(value, Mapping) and record_id in {
                    str(item) for item in (_operation_records(value).get("references") or [])})
            if referenced:
                conflicts.append({
                    "errorCode": ERROR_SHARED_OBJECT_CONFLICT,
                    "operationId": operation_id, "recordId": record_id,
                    "dependents": referenced,
                    "reason": f"{record_type} {record_id!r} 仍被 {referenced} 引用；"
                              "删除前必须明确报告引用方",
                })

    conflicts.sort(key=lambda item: (str(item.get("errorCode")),
                                     str(item.get("operationId")),
                                     str(item.get("recordId"))))
    return conflicts


def _record_content(record: Any) -> dict:
    if isinstance(record, Mapping):
        return dict(record)
    return {"value": record}


def _records_as_mapping(records: Any) -> dict:
    """Index record lists and keyed collections by record identifier.
    按记录编号索引列表或已有映射中的记录。
    """
    if isinstance(records, Mapping):
        return {str(key): value for key, value in records.items()}
    if isinstance(records, (list, tuple)):
        result: dict = {}
        for index, item in enumerate(records):
            if not isinstance(item, Mapping):
                raise ChangeConflict(400, "invalid_value", "records",
                                     f"records[{index}] must be a mapping")
            key = item.get("recordId") or item.get("objectId") or item.get("id")
            result[str(key) if key is not None else f"records[{index}]"] = dict(item)
        return result
    raise ChangeConflict(400, "invalid_value", "records",
                         f"records must be a mapping or a list, got "
                         f"{type(records).__name__}")


def _deep_copy_records(records: Any) -> dict:
    """Isolate nested records before applying changes.
    应用变更前复制嵌套记录，防止改动原始输入。
    """
    return {key: copy.deepcopy(value)
            for key, value in _records_as_mapping(records).items()}


def _record_fields(record: Any) -> dict:
    """Read business fields from either a nested or a flat record.
    兼容嵌套记录和扁平记录中的业务字段。
    """
    if not isinstance(record, Mapping):
        return {}
    fields = record.get("fields")
    if isinstance(fields, Mapping):
        return dict(fields)
    return {key: value for key, value in record.items() if key != "fields"}


def _set_record_field(record: Any, key: str, value: Any) -> dict:
    """Preserve the record layout when updating a field.
    更新字段时保留原记录结构。
    """
    updated = dict(record) if isinstance(record, Mapping) else {}
    if isinstance(updated.get("fields"), Mapping):
        inner = dict(updated["fields"])
        inner[key] = value
        updated["fields"] = inner
    else:
        updated[key] = value
    return updated


def _mark_inactive(record: Any, *, reason: str, state: str = _RETIRED_STATE) -> dict:
    """Retain the record for review while removing it from the active set.
    从生效集合中移出记录，并保留历史内容以供复核。
    """
    return _set_record_field(record, "state", state)


def _is_inactive(record: Any) -> bool:
    if record is None:
        return True
    if not isinstance(record, Mapping):
        return False
    if record.get("retired") is True or record.get("revoked") is True:
        return True
    if record.get("active") is False:
        return True
    state = _record_fields(record).get("state")
    return isinstance(state, str) and state.strip().lower() in {
        _RETIRED_STATE, "revoked", "invalid", "invalidated", "deleted",
        "assertion_revoked",
    }


def _looks_like_batch(value: Any) -> bool:
    """Recognize a batch by its operations list.
    根据操作列表识别批次。
    """
    return (isinstance(value, Mapping)
            and ("operations" in value or value.get("schema") == "data-change-batch@1"))


def _split_batch_and_records(first: Any, second: Any, *,
                             explicit_batch: Any = None,
                             explicit_records: Any = None) -> tuple[Any, Any]:
    """Locate the operations and records regardless of their argument order.
    识别两种参数顺序中的操作列表和记录集合。
    """
    if explicit_batch is not None or explicit_records is not None:
        candidate_batch = explicit_batch if explicit_batch is not None else second
        candidate_records = explicit_records if explicit_records is not None else first
        if isinstance(candidate_records, (list, tuple)):
            return {"operations": list(candidate_records)}, candidate_batch
        return candidate_batch, candidate_records
    if _looks_like_batch(first):
        return first, second
    if _looks_like_batch(second):
        return second, first
    # Reject ambiguous inputs instead of treating a missing operation list as empty.
    # 输入含义不明时拒绝执行，避免把缺失的操作列表误读为空列表。
    if isinstance(second, (list, tuple)):
        return {"operations": list(second)}, first
    if isinstance(first, (list, tuple)):
        return {"operations": list(first)}, second
    if isinstance(first, Mapping) and second is None:
        return first, {}
    raise ChangeConflict(400, "invalid_value", "operations",
                         "apply_operations needs a batch carrying an 'operations' list "
                         "(or a records + operations pair); refusing to guess, because "
                         "guessing wrong would silently apply nothing")


def _locate(records: dict, record_id: str):
    """Locate the mutable container and key for one record.
    定位记录所在的可写容器和对应的键。
    """
    if record_id in records:
        return records, record_id
    for value in records.values():
        if isinstance(value, dict):
            if record_id in value:
                return value, record_id
            for inner in value.values():
                if isinstance(inner, dict) and record_id in {
                        str(inner.get("id") or ""), str(inner.get("recordId") or "")}:
                    return value, record_id
    for key, value in records.items():
        if isinstance(value, Mapping) and record_id in {
                str(value.get("id") or ""), str(value.get("recordId") or "")}:
            return records, key
    return None, None


def apply_operations(batch: Any, records: Any = None, *, operations: Any = None,
                     base: Any = None) -> dict:
    """Apply the operations in order to a private copy and return the resulting records and audit entries.
    按顺序在独立副本上执行操作，返回变更后的记录和审计明细。
    """
    batch_payload, record_payload = _split_batch_and_records(
        batch, records, explicit_batch=operations, explicit_records=base)
    if batch_payload is None:
        batch_payload = {}
    if record_payload is None:
        record_payload = {}

    working = _deep_copy_records(record_payload)
    applied: list[dict] = []
    skipped: list[dict] = []
    tombstones: list[dict] = list(_collect_tombstones(record_payload))

    operations_list = list(batch_payload.get("operations") or [])
    input_objects = len([op for op in operations_list if isinstance(op, Mapping)])
    changed = 0

    for operation in operations_list:
        if not isinstance(operation, Mapping):
            continue
        operation_id = str(operation.get("operationId") or "")
        action = str(operation.get("action") or "")
        record_id = str(operation.get("recordId") or "")
        record_type = str(operation.get("recordType") or "")

        if action not in ACTIONS:
            raise ChangeConflict(400, ERROR_UNSUPPORTED_ACTION, "action",
                                 f"unsupported action {action!r}")
        if record_type not in {"acquisition_relation", "route_edge", "map_anchor",
                               "source_block", "condition_definition", "entity_alias",
                               "route_node", "node", "physical_instance",
                               "qualification"}:
            raise ChangeConflict(400, ERROR_UNSUPPORTED_RECORD_TYPE, "recordType",
                                 f"unsupported recordType {record_type!r}")

        container, key = _locate(working, record_id)
        current = container[key] if container is not None else None

        if action == "add":
            payload = operation.get("payload")
            # Preserve the declared payload so a clean rebuild produces the same fields.
            # 保留声明的原始字段，确保全量重建得到相同内容。
            if isinstance(payload, Mapping) and isinstance(payload.get("record"),
                                                            Mapping):
                new_record = copy.deepcopy(dict(payload["record"]))
            elif isinstance(payload, Mapping) and "fields" in payload \
                    and isinstance(payload.get("fields"), Mapping):
                new_record = copy.deepcopy(dict(payload["fields"]))
            elif isinstance(payload, Mapping):
                new_record = copy.deepcopy(dict(payload))
            else:
                new_record = {}
            new_record.setdefault("recordType", record_type)
            if current is not None:
                if _content_digest(_record_fields(current)) == \
                        _content_digest(_record_fields(new_record)):
                    skipped.append({"operationId": operation_id, "recordId": record_id,
                                    "reason": "identical_content_already_present"})
                    continue
                raise ChangeConflict(
                    409, ERROR_SHARED_OBJECT_CONFLICT, "recordId",
                    f"add would overwrite the existing content of {record_id!r}; "
                    "同稳定标识的冲突内容不能覆盖")
            working[record_id] = new_record
            applied.append({"operationId": operation_id, "recordId": record_id,
                            "action": action})
            changed += 1
            continue

        if action == "replace":
            if current is None:
                raise ChangeConflict(404, ERROR_BATCH_NOT_FOUND, "recordId",
                                     f"cannot replace missing record {record_id!r}")
            expected = operation.get("expectedBeforeDigest")
            if expected is None:
                raise ChangeConflict(400, ERROR_MISSING_EXPECTED_DIGEST,
                                     "expectedBeforeDigest",
                                     "replace must state the content digest it expects "
                                     "to replace (不能静默覆盖)")
            actual_fields = _record_fields(current)
            matched, effective = _expected_before_matches(expected, current)
            if not matched:
                raise ChangeConflict(
                    409, ERROR_MISSING_EXPECTED_DIGEST, "expectedBeforeDigest",
                    f"the current content of {record_id!r} does not match the declared "
                    f"expectedBeforeDigest ({expected!r})")
            # Record the observed digest even when the caller delegates its calculation.
            # 即使摘要由工具代算，也要记录本次实际读取的内容摘要。
            before_digest = effective
            payload = operation.get("payload")
            # Replace all business fields so obsolete values cannot survive a full replacement.
            # 整体替换业务字段，避免保留新记录已经删除的旧值。
            if isinstance(payload, Mapping) and isinstance(payload.get("record"),
                                                          Mapping):
                new_content = copy.deepcopy(dict(payload["record"]))
            elif isinstance(payload, Mapping) and isinstance(payload.get("fields"),
                                                             Mapping):
                new_content = copy.deepcopy(dict(payload["fields"]))
            elif isinstance(payload, Mapping):
                new_content = copy.deepcopy(dict(payload))
            else:
                new_content = {}
            new_content.setdefault("recordType", record_type)
            working[key] = new_content
            applied.append({"operationId": operation_id, "recordId": record_id,
                            "action": action, "beforeDigest": before_digest})
            changed += 1
            continue

        if action == "retire":
            if current is None:
                raise ChangeConflict(404, ERROR_BATCH_NOT_FOUND, "recordId",
                                     f"cannot retire missing record {record_id!r}")
            reason = str(operation.get("reason") or batch.get("reason") or "retired")
            working[key] = _mark_inactive(current, reason=reason)
            tombstone = {
                "recordId": record_id, "recordType": record_type,
                "action": action, "reason": reason,
                "evidenceRefs": _sorted_unique(operation.get("evidenceRefs")),
                "recordedAt": _now(),
                "inboundDependencies": _inbound_dependencies(working, record_id),
            }
            changed += 1
            tombstones.append(tombstone)
            applied.append({"operationId": operation_id, "recordId": record_id,
                            "action": action, "reason": reason,
                            "inboundDependencies": tombstone["inboundDependencies"]})
            continue

        if action == "revoke_assertion":
            if current is None:
                raise ChangeConflict(404, ERROR_BATCH_NOT_FOUND, "recordId",
                                     f"cannot revoke a missing claim {record_id!r}")
            reason = str(operation.get("reason") or "")
            # Keep the assertion state on the record and the decision details in the audit log.
            # 记录中只保存断言状态，决策细节写入审计日志。
            working[key] = _mark_inactive(current, reason=reason,
                                          state="revoked_assertion")
            applied.append({"operationId": operation_id, "recordId": record_id,
                            "action": action, "reason": reason})
            changed += 1
            continue

        if action == "revoke_evidence":
            claims = []
            payload = operation.get("payload")
            if isinstance(payload, Mapping):
                claims = _sorted_unique(payload.get("claims"))
            affected = []
            for candidate_key, candidate in list(working.items()):
                if not isinstance(candidate, Mapping):
                    continue
                fields = _record_fields(candidate)
                evidence = _sorted_unique(fields.get("evidence")
                                          or fields.get("evidenceRefs"))
                if record_id not in evidence:
                    continue
                remaining = [item for item in evidence if item != record_id]
                if not remaining:
                    # With no remaining evidence, retain the claim for review and withdraw its eligibility.
                    # 唯一依据撤销后，取消该结论的生效资格，并保留记录供复核。
                    reason = (f"evidence {record_id!r} revoked and no alternative "
                              f"support remains")
                    working[candidate_key] = _mark_inactive(
                        candidate, reason=reason, state="revoked_evidence")
                    affected.append({"objectId": candidate_key,
                                     "outcome": "eligibility_revoked",
                                     "reason": reason})
                else:
                    # Retain the claim supported by independent evidence.
                    # 存在独立依据时保留该结论。
                    updated = candidate
                    for field_name in ("evidenceRefs", "evidence"):
                        if field_name in fields:
                            updated = _set_record_field(updated, field_name, remaining)
                            break
                    updated = _set_record_field(updated, "state", "active")
                    working[candidate_key] = updated
                    affected.append({"objectId": candidate_key,
                                     "outcome": "reexamined_alternative_support_remains",
                                     "remainingEvidence": remaining,
                                     "reason": f"evidence {record_id!r} withdrawn; "
                                               f"independent support remains"})
            evidence_record = working.get(record_id)
            if isinstance(evidence_record, Mapping):
                # Keep the original evidence with a fixed status so replays are reproducible.
                # 原始证据保留固定的撤销状态，确保重复执行得到相同结果。
                working[record_id] = _set_record_field(
                    evidence_record, "state", "evidence_revoked")
            applied.append({"operationId": operation_id, "recordId": record_id,
                            "action": action, "claims": claims, "affected": affected})
            changed += 1
            continue

        if action == "restore":
            target = working.get(record_id)
            if not isinstance(target, Mapping):
                raise ChangeConflict(404, ERROR_BATCH_NOT_FOUND, "recordId",
                                     f"cannot restore missing record {record_id!r}")
            grounds = operation.get("payload") if isinstance(
                operation.get("payload"), Mapping) else {}
            # A restore adds a decision to the log while preserving the earlier revocation.
            # 恢复操作会追加新的决策记录，原撤销记录继续保留。
            working[record_id] = _set_record_field(target, "state", "active")
            tombstones.append({"recordId": record_id, "recordType": record_type,
                               "action": "restore", "recordedAt": _now(),
                               "grounds": copy.deepcopy(dict(grounds)),
                               "reason": "restored as a new decision; the previous "
                                         "revocation record is retained",
                               "previousRevocationRetained": True,
                               "restoredAsNewDecision": True})
            applied.append({"operationId": operation_id, "recordId": record_id,
                            "action": action})
            changed += 1
            continue

    return {
        "schema": "applied-changes@1",
        "records": working,
        "applied": applied,
        "skipped": skipped,
        "tombstones": tombstones,
        "counts": {"inputObjects": input_objects, "changedObjects": changed},
    }


def _inbound_dependencies(records: Mapping[str, Any], record_id: str) -> list[str]:
    """List other records that still point to the retiring record.
    列出仍然指向待停用记录的其他记录。
    """
    dependents: set[str] = set()
    for key, value in records.items():
        if key == record_id or not isinstance(value, Mapping):
            continue
        fields = _record_fields(value)
        for field_name in ("endpointPhysicalInstanceId", "physicalInstanceId",
                           "sharedObjectId", "instanceId"):
            if str(fields.get(field_name) or "") == record_id:
                dependents.add(str(key))
        for field_name in ("references", "evidence", "evidenceRefs", "requires",
                           "sharedWith"):
            referenced = fields.get(field_name)
            if isinstance(referenced, (list, tuple, set)) \
                    and record_id in {str(item) for item in referenced}:
                dependents.add(str(key))
            elif isinstance(referenced, str) and referenced == record_id:
                dependents.add(str(key))
    return sorted(dependents)


def _collect_tombstones(records: Any) -> list[dict]:
    found: list[dict] = []
    for key, value in _records_as_mapping(records).items():
        if not isinstance(value, Mapping):
            continue
        if value.get("retired") is True or _is_inactive(value):
            fields = _record_fields(value)
            found.append({"recordId": str(key),
                          "recordType": value.get("recordType"),
                          "action": "retire",
                          "reason": fields.get("retiredReason")})
        inner = value.get("tombstones")
        if isinstance(inner, list):
            found.extend(item for item in inner if isinstance(item, dict))
    return found


def compute_plan(batch: Mapping[str, Any], *, store: Any, dependencies: Any = None,
                 impact_rules: Any = None, config: Any = None) -> dict:
    """Describe the intended changes before producing artifacts.
    生成产物前列出计划中的改动。
    """
    validated = batch_contract.validate_batch(batch)

    conflicts = detect_conflicts(validated, store=store)

    field_changes = []
    for operation in validated.get("operations") or []:
        if not isinstance(operation, Mapping):
            continue
        payload = operation.get("payload")
        changed_fields = _sorted_unique(payload.get("changedFields")
                                        if isinstance(payload, Mapping) else None)
        field_changes.append({
            "operationId": operation.get("operationId"),
            "action": operation.get("action"),
            "recordType": operation.get("recordType"),
            "recordId": operation.get("recordId"),
            "changedFields": changed_fields,
        })

    active = store.load_active_records() or {}
    flat = _flatten_groups(active) if isinstance(active, Mapping) else {}
    input_objects = len(validated.get("operations") or [])
    changed_ids = sorted({str(op.get("recordId")) for op in validated.get("operations") or []
                          if isinstance(op, Mapping) and op.get("recordId")})

    impact: dict = {}
    affected: list[str] = []
    impact_note = None
    if dependencies is not None:
        try:
            from data_maintenance import dependencies as deps_module  # noqa: WPS433
        except ImportError:
            deps_module = None
        impacted_fn = getattr(deps_module, "impacted_objects", None) if deps_module else None
        if callable(impacted_fn):
            changes = [{"objectId": str(op.get("recordId")),
                        "recordType": op.get("recordType"),
                        "changedFields": _sorted_unique(
                            (op.get("payload") or {}).get("changedFields")
                            if isinstance(op.get("payload"), Mapping) else None),
                        "changeKind": op.get("changeKind")}
                       for op in validated.get("operations") or []
                       if isinstance(op, Mapping) and op.get("recordId")]
            try:
                impact = impacted_fn(changes, dependencies, impact_rules=impact_rules)
                affected = _sorted_unique(impact.get("impacted")
                                          or impact.get("affectedObjects"))
            except Exception as exc:
                # Surface dependency failures in the plan to avoid concealing affected records.
                # 在计划中列出依赖检查失败的原因，避免遗漏受影响的记录。
                impact_note = (f"impact computation refused "
                               f"({type(exc).__name__}: {exc}); the affected set could "
                               f"not be established and must not be read as empty")
                impact = {"schema": "dependency-impact@1", "impacted": [],
                          "unresolved": changed_ids, "note": impact_note}
                affected = list(changed_ids)

    stages = ["validated", "planned", "preparing", "prepared", "activating", "active"]
    return {
        "schema": "data-change-plan@1",
        "batchId": validated.get("batchId"),
        "batchDigest": batch_contract.canonical_batch_digest(validated),
        "baseSourceRevision": validated.get("baseSourceRevision"),
        "rulesDigest": _content_digest(impact_rules) if impact_rules else None,
        "configDigest": _content_digest(config) if config else None,
        "fieldChanges": field_changes,
        "impact": impact,
        "impactNote": impact_note,
        "stages": stages,
        "conflicts": conflicts,
        "affectedObjects": affected,
        "counts": {
            "inputObjects": input_objects,
            "changedObjects": len(changed_ids),
            "affectedObjects": len(affected),
        },
    }


def split_suggestion(batch: Mapping[str, Any], conflicts: list[dict]) -> dict | None:
    """Suggest independent groups for resubmission without applying either group.
    为可独立提交的操作提出分组建议，等待重新提交。
    """
    if not conflicts:
        return None
    operations = [op for op in batch.get("operations") or [] if isinstance(op, Mapping)]
    if len(operations) < 2:
        return None

    offending: dict[str, set[str]] = {}
    for conflict in conflicts:
        operation_id = str(conflict.get("operationId") or "")
        record_id = str(conflict.get("recordId") or "")
        for operation in operations:
            if str(operation.get("operationId")) == operation_id \
                    or str(operation.get("recordId")) == record_id:
                offending.setdefault(str(operation.get("operationId")), set()).add(
                    str(conflict.get("errorCode")))

    invalid_ids = sorted(offending)
    valid_ids = sorted(str(op.get("operationId")) for op in operations
                       if str(op.get("operationId")) not in offending)
    if not invalid_ids or not valid_ids:
        return None

    return {
        "schema": "split-suggestion@1",
        "batchId": batch.get("batchId"),
        "validOperations": valid_ids,
        "invalidOperations": invalid_ids,
        "groups": [
            {"suggestedBatchId": f"{batch.get('batchId')}::valid",
             "operationIds": valid_ids,
             "reason": "these operations have no reported conflict and can be "
                       "resubmitted as their own batch"},
            {"suggestedBatchId": f"{batch.get('batchId')}::blocked",
             "operationIds": invalid_ids,
             "reason": "these operations conflict and must be resolved before they "
                       "can be resubmitted"},
        ],
        "note": "默认整批接收或拒绝；本建议不改变任何已生效内容，"
                "请以新的明确批次重新提交。",
    }


__all__ = [
    "ACTIONS",
    "ChangeConflict",
    "ChangeNotFound",
    "ERROR_BATCH_ID_CONFLICT",
    "ERROR_BATCH_NOT_FOUND",
    "ERROR_DANGLING_EDGE_REFERENCE",
    "ERROR_EVIDENCE_CONFLICT",
    "ERROR_MISSING_EXPECTED_DIGEST",
    "ERROR_SHARED_OBJECT_CONFLICT",
    "ERROR_STAGE_CONFLICT",
    "ERROR_UNSUPPORTED_ACTION",
    "ERROR_UNSUPPORTED_RECORD_TYPE",
    "FileStore",
    "MemoryStore",
    "apply_operations",
    "compute_plan",
    "detect_conflicts",
    "receive_batch",
    "split_suggestion",
]
