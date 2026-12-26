#!/usr/bin/env python3
"""Validate maintenance batches, compute their digests and enforce the permitted state transitions.
校验维护批次、计算内容摘要，并检查每次状态变更是否符合约定。
"""
from __future__ import annotations

import json
import time
from typing import Any, NoReturn

from scripts.snapshot_reader import content_digest as canonical


BATCH_SCHEMA = "data-change-batch@1"
BATCH_STATE_SCHEMA = "data-change-batch-state@1"


ACTION_ADD = "add"
ACTION_REPLACE = "replace"
ACTION_RETIRE = "retire"
ACTION_REVOKE_ASSERTION = "revoke_assertion"
ACTION_REVOKE_EVIDENCE = "revoke_evidence"
ACTION_RESTORE = "restore"

ACTIONS: frozenset[str] = frozenset({
    ACTION_ADD,
    ACTION_REPLACE,
    ACTION_RETIRE,
    ACTION_REVOKE_ASSERTION,
    ACTION_REVOKE_EVIDENCE,
    ACTION_RESTORE,
})

# Additions and restorations may omit the previous content digest.
# 新增和恢复操作可以省略原内容摘要。
ACTIONS_WITHOUT_EXPECTED_BEFORE_DIGEST: frozenset[str] = frozenset({
    ACTION_ADD,
    ACTION_RESTORE,
})

# All other actions require a digest to detect concurrent edits.
# 其余操作必须提供原内容摘要，以便发现并发修改。
ACTIONS_REQUIRING_EXPECTED_BEFORE_DIGEST: frozenset[str] = (
    ACTIONS - ACTIONS_WITHOUT_EXPECTED_BEFORE_DIGEST
)


SUPPORTED_RECORD_TYPES: frozenset[str] = frozenset({
    "acquisition_relation",
    "route_edge",
    "map_anchor",
    "source_block",
    "condition_definition",
    "entity_alias",
})


BATCH_STATES: tuple[str, ...] = (
    "received",
    "validated",
    "planned",
    "preparing",
    "prepared",
    "activating",
    "active",
)

FAILED_STATE_PREFIX = "failed:"

# Each ordinary event names its destination. Failures and retries have their own rules.
# 常规事件按目标状态命名。失败和重试另有转换规则。
TRANSITIONS: dict[str, dict[str, str]] = {
    "received": {"validated": "validated"},
    "validated": {"planned": "planned"},
    "planned": {"preparing": "preparing"},
    "preparing": {"prepared": "prepared"},
    "prepared": {"activating": "activating"},
    "activating": {"active": "active"},
}

FAILURE_EVENTS: frozenset[str] = frozenset({"fail", "failed"})
RETRY_EVENT = "retry"


ERROR_INVALID_SCHEMA = "invalid_schema"
ERROR_INVALID_FIELD = "invalid_field"
ERROR_INVALID_VALUE = "invalid_value"
ERROR_UNSUPPORTED_RECORD_TYPE = "unsupported_record_type"
ERROR_UNSUPPORTED_ACTION = "unsupported_action"
ERROR_BATCH_ID_CONFLICT = "batch_id_conflict"
ERROR_BATCH_NOT_FOUND = "batch_not_found"
ERROR_STAGE_CONFLICT = "stage_conflict"
ERROR_MISSING_EXPECTED_DIGEST = "missing_expected_digest"
ERROR_SOURCE_REVISION_CONFLICT = "source_revision_conflict"
ERROR_ACTIVE_SNAPSHOT_CONFLICT = "active_snapshot_conflict"

ERROR_CODES: frozenset[str] = frozenset({
    ERROR_INVALID_SCHEMA,
    ERROR_INVALID_FIELD,
    ERROR_INVALID_VALUE,
    ERROR_UNSUPPORTED_RECORD_TYPE,
    ERROR_UNSUPPORTED_ACTION,
    ERROR_BATCH_ID_CONFLICT,
    ERROR_BATCH_NOT_FOUND,
    ERROR_STAGE_CONFLICT,
    ERROR_MISSING_EXPECTED_DIGEST,
    ERROR_SOURCE_REVISION_CONFLICT,
    ERROR_ACTIVE_SNAPSHOT_CONFLICT,
})

ERROR_STATUS_CODES: dict[str, int] = {
    ERROR_INVALID_SCHEMA: 400,
    ERROR_INVALID_FIELD: 400,
    ERROR_INVALID_VALUE: 400,
    ERROR_UNSUPPORTED_RECORD_TYPE: 400,
    ERROR_UNSUPPORTED_ACTION: 400,
    ERROR_BATCH_ID_CONFLICT: 409,
    ERROR_BATCH_NOT_FOUND: 404,
    ERROR_STAGE_CONFLICT: 409,
    ERROR_MISSING_EXPECTED_DIGEST: 400,
    ERROR_SOURCE_REVISION_CONFLICT: 409,
    ERROR_ACTIVE_SNAPSHOT_CONFLICT: 409,
}

# Use the same field inventory for validation and canonicalization.
# 校验与规范化共用同一份字段清单。

REQUIRED_BATCH_FIELDS: tuple[str, ...] = (
    "batchId",
    "baseSourceRevision",
    "expectedActiveSnapshotId",
    "owner",
    "reason",
    "operations",
)

# Ignore caller-supplied digests because the tool computes them from the content.
# 工具按实际内容计算摘要，因此忽略提交方自行填入的摘要。
SELF_REPORTED_DIGEST_FIELDS: tuple[str, ...] = ("batchDigest", "selfDigest")

_BATCH_FIELD_ORDER: tuple[str, ...] = ("schema",) + REQUIRED_BATCH_FIELDS

REQUIRED_OPERATION_FIELDS: tuple[str, ...] = (
    "operationId",
    "action",
    "recordType",
    "recordId",
)

_OPERATION_FIELD_ORDER: tuple[str, ...] = REQUIRED_OPERATION_FIELDS + (
    "expectedBeforeDigest",
    "payload",
    "evidenceRefs",
    "declaredDependentActions",
)

_STRING_LIST_OPERATION_FIELDS: tuple[str, ...] = ("evidenceRefs", "declaredDependentActions")

_BATCH_STATE_RESERVED_KEYS: frozenset[str] = frozenset({
    "schema",
    "batchId",
    "state",
    "stage",
    "failed",
    "detail",
    "recordedAt",
})


class BatchError(Exception):
    """Report the reason and field associated with a rejected batch.
    批次被拒绝时，给出原因和对应字段。
    """

    def __init__(
        self,
        status_code: int,
        error_code: str,
        field: str | None = None,
        message: str = "",
    ) -> None:
        self.status_code = int(status_code)
        self.error_code = str(error_code)
        self.field = field
        self.message = str(message)
        super().__init__(
            f"[{self.status_code}/{self.error_code}] field={field!r} {message}".rstrip()
        )

    def as_dict(self) -> dict[str, Any]:
        """Serialize validation and planning errors for the report.
        将校验和计划阶段的错误写成可供报告读取的记录。
        """
        return {
            "statusCode": self.status_code,
            "errorCode": self.error_code,
            "field": self.field,
            "message": self.message,
        }


def _reject(error_code: str, field: str | None, message: str) -> NoReturn:
    raise BatchError(ERROR_STATUS_CODES.get(error_code, 400), error_code, field, message)


def _require_non_empty_string(value: Any, field: str) -> str:
    if not isinstance(value, str) or value == "":
        _reject(ERROR_INVALID_VALUE, field, "must be a non-empty string")
    return value


def _require_string_list(value: Any, field: str) -> list[str]:
    if not isinstance(value, list):
        _reject(ERROR_INVALID_VALUE, field, "must be an array of strings")
    for index, item in enumerate(value):
        if not isinstance(item, str):
            _reject(ERROR_INVALID_VALUE, f"{field}[{index}]", "must be a string")
    return value


def _strip_self_reported_digest(mapping: dict[str, Any]) -> dict[str, Any]:
    """Remove declared digests before computing the actual digest.
    计算实际摘要前移除自行声明的摘要。
    """
    return {key: value for key, value in mapping.items() if key not in SELF_REPORTED_DIGEST_FIELDS}


def _normalize_operation(operation: dict[str, Any]) -> dict[str, Any]:
    """Emit operation fields in a fixed order without changing values.
    按固定顺序输出操作字段，保留原值。
    """
    return {name: operation[name] for name in _OPERATION_FIELD_ORDER if name in operation}


def operation_fingerprint(operation: dict) -> str:
    """Compute the operation digest independently of field insertion order.
    按规范化内容计算操作摘要，字段插入顺序不影响结果。
    """
    if not isinstance(operation, dict):
        _reject(ERROR_INVALID_VALUE, "operations[]", "operation must be a JSON object")
    return canonical(_strip_self_reported_digest(operation))


def canonical_batch_digest(batch: dict) -> str:
    """Hash the batch in declared operation order because changing that order can change the result.
    操作换序可能改变结果，因此计算批次摘要时必须保留操作顺序。
    """
    if not isinstance(batch, dict):
        _reject(ERROR_INVALID_SCHEMA, "batch", "batch must be a JSON object")
    payload = _strip_self_reported_digest(batch)
    operations = payload.get("operations")
    if isinstance(operations, list):
        payload["operations"] = [operation_fingerprint(item) for item in operations]
    return canonical(payload)


def normalize_batch(batch: dict) -> dict:
    """Project known fields in canonical order. Validate separately before accepting a batch.
    按固定顺序输出已知字段。接收批次前必须单独执行校验。
    """
    if not isinstance(batch, dict):
        _reject(ERROR_INVALID_SCHEMA, "batch", "batch must be a JSON object")
    normalized: dict[str, Any] = {}
    for name in _BATCH_FIELD_ORDER:
        if name not in batch:
            continue
        value = batch[name]
        if name == "operations" and isinstance(value, list):
            normalized[name] = [
                _normalize_operation(item) if isinstance(item, dict) else item
                for item in value
            ]
        else:
            normalized[name] = value
    return normalized


def _validate_operation(operation: Any, index: int, seen_operation_ids: set[str]) -> None:
    path = f"operations[{index}]"
    if not isinstance(operation, dict):
        _reject(ERROR_INVALID_VALUE, path, "operation must be a JSON object")

    for key in operation:
        if key not in _OPERATION_FIELD_ORDER and key not in SELF_REPORTED_DIGEST_FIELDS:
            _reject(ERROR_INVALID_FIELD, f"{path}.{key}", "unknown operation field")

    for name in REQUIRED_OPERATION_FIELDS:
        if name not in operation:
            _reject(ERROR_INVALID_FIELD, f"{path}.{name}", "missing required operation field")

    operation_id = _require_non_empty_string(operation["operationId"], f"{path}.operationId")
    if operation_id in seen_operation_ids:
        _reject(ERROR_INVALID_VALUE, f"{path}.operationId", f"duplicate operationId {operation_id!r} in batch")
    seen_operation_ids.add(operation_id)

    action = operation["action"]
    if not isinstance(action, str) or action not in ACTIONS:
        _reject(ERROR_UNSUPPORTED_ACTION, f"{path}.action", f"unsupported action {action!r}")

    record_type = operation["recordType"]
    if not isinstance(record_type, str) or record_type not in SUPPORTED_RECORD_TYPES:
        _reject(
            ERROR_UNSUPPORTED_RECORD_TYPE,
            f"{path}.recordType",
            f"unsupported recordType {record_type!r}",
        )

    _require_non_empty_string(operation["recordId"], f"{path}.recordId")

    if "expectedBeforeDigest" not in operation:
        if action in ACTIONS_REQUIRING_EXPECTED_BEFORE_DIGEST:
            _reject(
                ERROR_MISSING_EXPECTED_DIGEST,
                f"{path}.expectedBeforeDigest",
                f"action {action!r} must match the previous content digest",
            )
    else:
        _require_non_empty_string(operation["expectedBeforeDigest"], f"{path}.expectedBeforeDigest")

    if "payload" in operation and not isinstance(operation["payload"], dict):
        _reject(ERROR_INVALID_VALUE, f"{path}.payload", "payload must be a JSON object")

    for name in _STRING_LIST_OPERATION_FIELDS:
        if name in operation:
            _require_string_list(operation[name], f"{path}.{name}")


def validate_batch(batch: object) -> dict:
    """Validate a decoded batch and return a normalized copy.
    校验已解码的批次并返回规范化副本。
    """
    if not isinstance(batch, dict):
        _reject(ERROR_INVALID_SCHEMA, "batch", "batch must be a JSON object")

    for key in batch:
        if not isinstance(key, str):
            _reject(ERROR_INVALID_FIELD, "batch", "batch keys must be strings")

    if batch.get("schema") != BATCH_SCHEMA:
        _reject(ERROR_INVALID_SCHEMA, "schema", f"schema must be {BATCH_SCHEMA!r}")

    for name in batch:
        if name not in _BATCH_FIELD_ORDER and name not in SELF_REPORTED_DIGEST_FIELDS:
            _reject(ERROR_INVALID_FIELD, name, "unknown top-level field")

    for name in SELF_REPORTED_DIGEST_FIELDS:
        if name in batch and not isinstance(batch[name], str):
            _reject(ERROR_INVALID_VALUE, name, "self-reported digest must be a string")

    for name in REQUIRED_BATCH_FIELDS:
        if name not in batch:
            _reject(ERROR_INVALID_FIELD, name, "missing required field")

    for name in REQUIRED_BATCH_FIELDS:
        if name != "operations":
            _require_non_empty_string(batch[name], name)

    operations = batch["operations"]
    if not isinstance(operations, list):
        _reject(ERROR_INVALID_VALUE, "operations", "operations must be an array")
    if not operations:
        _reject(ERROR_INVALID_VALUE, "operations", "operations must not be empty")

    seen_operation_ids: set[str] = set()
    for index, operation in enumerate(operations):
        _validate_operation(operation, index, seen_operation_ids)

    return normalize_batch(batch)


def is_failed_state(state: str) -> bool:
    """Check for the failure prefix followed by a nonempty stage.
    检查失败标记后是否带有非空的阶段名称。
    """
    return (
        isinstance(state, str)
        and state.startswith(FAILED_STATE_PREFIX)
        and len(state) > len(FAILED_STATE_PREFIX)
    )


def is_active_state(state: str) -> bool:
    """Recognize only completed activation as active.
    只有启用完成后才视为生效。
    """
    return state == "active"


def stage_of(state: str) -> str:
    """Recover the stage name from a normal or failed state.
    从正常状态或失败状态中取出阶段名称。
    """
    if is_failed_state(state):
        return state[len(FAILED_STATE_PREFIX):]
    return state


def is_known_state(state: str) -> bool:
    """Require a registered stage even for failures.
    即使执行失败，阶段名称也必须已登记。
    """
    if is_failed_state(state):
        return stage_of(state) in BATCH_STATES
    return state in BATCH_STATES


def next_state(current: str, event: str) -> str:
    """Advance to a legal destination or retry the failed stage. Repeating the current state is idempotent.
    按允许的顺序进入下一状态，或重试失败的阶段。重复提交当前状态不会改变结果。
    """
    if not isinstance(current, str) or current == "":
        _reject(ERROR_INVALID_VALUE, "state", "current state must be a non-empty string")
    if not isinstance(event, str) or event == "":
        _reject(ERROR_INVALID_VALUE, "event", "event must be a non-empty string")

    if is_failed_state(current):
        stage = stage_of(current)
        if stage not in BATCH_STATES:
            _reject(ERROR_STAGE_CONFLICT, "state", f"unknown failed stage {current!r}")
        if event == current or event in FAILURE_EVENTS:
            return current
        if event == RETRY_EVENT:
            return stage
        _reject(ERROR_STAGE_CONFLICT, "event", f"illegal transition {current!r} -> {event!r}")

    if current not in BATCH_STATES:
        _reject(ERROR_INVALID_VALUE, "state", f"unknown batch state {current!r}")

    if current == "active":
        if event == current:
            return current
        _reject(ERROR_STAGE_CONFLICT, "event", f"illegal transition 'active' -> {event!r}: 'active' is terminal")

    if event == current:
        return current
    if event in FAILURE_EVENTS:
        return FAILED_STATE_PREFIX + current
    if event.startswith(FAILED_STATE_PREFIX):
        expected = FAILED_STATE_PREFIX + current
        if event == expected:
            return expected
        _reject(ERROR_STAGE_CONFLICT, "event", f"illegal transition {current!r} -> {event!r}")

    target = TRANSITIONS.get(current, {}).get(event)
    if target is None:
        _reject(ERROR_STAGE_CONFLICT, "event", f"illegal transition {current!r} -> {event!r}")
    return target


def batch_state_record(*, batch_id: str, stage: str, detail: Any = None, **extra: Any) -> dict:
    """Capture the batch stage and the evidence available at that point.
    记录批次所处阶段和当时已有的依据。
    """
    if not isinstance(batch_id, str) or batch_id == "":
        _reject(ERROR_INVALID_VALUE, "batchId", "batchId must be a non-empty string")
    if not isinstance(stage, str) or not is_known_state(stage):
        _reject(ERROR_INVALID_VALUE, "stage", f"unknown batch state {stage!r}")

    for key in extra:
        if key in _BATCH_STATE_RESERVED_KEYS:
            _reject(ERROR_INVALID_FIELD, key, "reserved batch-state-record key")

    failed = is_failed_state(stage)
    record: dict[str, Any] = {
        "schema": BATCH_STATE_SCHEMA,
        "batchId": batch_id,
        "state": stage,
        "stage": stage_of(stage),
        "failed": failed,
        "detail": detail,
        "recordedAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    record.update(extra)

    try:
        json.dumps(record, ensure_ascii=False, sort_keys=True)
    except (TypeError, ValueError) as error:  # pragma: no cover - guard rail
        _reject(ERROR_INVALID_VALUE, "extra", f"batch state record is not JSON-serialisable: {error}")
    return record


__all__ = [
    "BATCH_SCHEMA",
    "BATCH_STATE_SCHEMA",
    "ACTIONS",
    "ACTION_ADD",
    "ACTION_REPLACE",
    "ACTION_RETIRE",
    "ACTION_REVOKE_ASSERTION",
    "ACTION_REVOKE_EVIDENCE",
    "ACTION_RESTORE",
    "ACTIONS_WITHOUT_EXPECTED_BEFORE_DIGEST",
    "ACTIONS_REQUIRING_EXPECTED_BEFORE_DIGEST",
    "SUPPORTED_RECORD_TYPES",
    "BATCH_STATES",
    "FAILED_STATE_PREFIX",
    "TRANSITIONS",
    "FAILURE_EVENTS",
    "RETRY_EVENT",
    "REQUIRED_BATCH_FIELDS",
    "REQUIRED_OPERATION_FIELDS",
    "SELF_REPORTED_DIGEST_FIELDS",
    "ERROR_CODES",
    "ERROR_STATUS_CODES",
    "ERROR_INVALID_SCHEMA",
    "ERROR_INVALID_FIELD",
    "ERROR_INVALID_VALUE",
    "ERROR_UNSUPPORTED_RECORD_TYPE",
    "ERROR_UNSUPPORTED_ACTION",
    "ERROR_BATCH_ID_CONFLICT",
    "ERROR_BATCH_NOT_FOUND",
    "ERROR_STAGE_CONFLICT",
    "ERROR_MISSING_EXPECTED_DIGEST",
    "ERROR_SOURCE_REVISION_CONFLICT",
    "ERROR_ACTIVE_SNAPSHOT_CONFLICT",
    "BatchError",
    "canonical",
    "canonical_batch_digest",
    "operation_fingerprint",
    "normalize_batch",
    "validate_batch",
    "batch_state_record",
    "next_state",
    "is_active_state",
    "is_failed_state",
    "is_known_state",
    "stage_of",
]
