#!/usr/bin/env python3
"""Change-batch contract for the unified data-maintenance entry (domain F1).

This module is the **frozen** interface other domains call: it defines the
``data-change-batch@1`` shape, the six operation actions (《开发文档》8.1), the
supported record types (《契约》§6.1), the batch state machine (《契约》§6.1 /
《契约 2 号》§8), and the tool-computed canonical digests (《契约 2 号》§8).

Hard rules implemented here
---------------------------
* **operations order is batch semantics.**  ``canonical_batch_digest`` and
  ``operation_fingerprint`` never sort the operation list; sorting it for a
  digest would change the batch (《开发文档》8.2).
* **Self-reported digests are never trusted.**  ``batchDigest`` / ``selfDigest``
  may appear in submitted JSON (so they do not trip the unknown-field check),
  but they are stripped before hashing and dropped from the normalised batch.
* **Whole-batch accept or reject.**  Validation either returns a fully
  validated normalised batch or raises; it never keeps a partially valid subset.
* **Pure checker.**  No file is written, no data is activated, no ``routing.*``
  and no ``server.py`` is imported (《契约》§1 import direction).  The only
  non-stdlib import is ``scripts/snapshot_reader.py`` for ``canonical``.

Normalisation performed by :func:`validate_batch` / :func:`normalize_batch` is
*ordering only*: unknown fields are rejected, self-reported digest fields are
dropped, and the surviving keys are re-emitted in a fixed canonical order.
No value is invented, no default is injected, and no list is reordered.
"""
from __future__ import annotations

import json
import time
from typing import Any, NoReturn

from scripts.snapshot_reader import content_digest as canonical


# ---------------------------------------------------------------------------
# Versioned schemas
# ---------------------------------------------------------------------------

BATCH_SCHEMA = "data-change-batch@1"
BATCH_STATE_SCHEMA = "data-change-batch-state@1"

# ---------------------------------------------------------------------------
# The six operations (《开发文档》8.1)
# ---------------------------------------------------------------------------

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

#: Actions that create a new record / revive a revoked one: they have no
#: "before" content to match, so ``expectedBeforeDigest`` is optional for them.
ACTIONS_WITHOUT_EXPECTED_BEFORE_DIGEST: frozenset[str] = frozenset({
    ACTION_ADD,
    ACTION_RESTORE,
})

#: Every other action must prove which content it edits
#: (《开发文档》8.1 "必须匹配修改前内容摘要"); a missing digest is rejected with
#: ``missing_expected_digest``.
ACTIONS_REQUIRING_EXPECTED_BEFORE_DIGEST: frozenset[str] = (
    ACTIONS - ACTIONS_WITHOUT_EXPECTED_BEFORE_DIGEST
)

# ---------------------------------------------------------------------------
# Record types supported by phase 1 (《契约》§6.1).  Anything else is rejected
# with 400 ``unsupported_record_type`` - never silently accepted.
# ---------------------------------------------------------------------------

SUPPORTED_RECORD_TYPES: frozenset[str] = frozenset({
    "acquisition_relation",
    "route_edge",
    "map_anchor",
    "source_block",
    "condition_definition",
    "entity_alias",
})

# ---------------------------------------------------------------------------
# Batch state machine (《契约》§6.1 / 《契约 2 号》§8)
# ---------------------------------------------------------------------------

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

#: ``event`` names the destination state, so the legal edges are directly
#: auditable against :data:`BATCH_STATES`.  ``"failed"`` / ``"fail"`` record the
#: stage the batch failed in (``failed:<stage>``); ``"retry"`` returns a failed
#: attempt to its stage (a retry is a *new attempt record* for the same batch,
#: the failed record is kept - 《开发文档》8.4/8.2).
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

# ---------------------------------------------------------------------------
# Error codes.  Format/type failures are 400, unknown batches 404 and stale
# expectations 409, mirroring routing.contract error conventions.
# ---------------------------------------------------------------------------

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

# ---------------------------------------------------------------------------
# Field inventory.  These tuples are the single source of the batch shape; the
# sibling ``data/maintenance/batch-schema.json`` must stay in step with them.
# ---------------------------------------------------------------------------

REQUIRED_BATCH_FIELDS: tuple[str, ...] = (
    "batchId",
    "baseSourceRevision",
    "expectedActiveSnapshotId",
    "owner",
    "reason",
    "operations",
)

#: Fields a submitter may add that the tool deliberately ignores.  Accepting
#: them keeps a hand-written batch from failing as an "unknown field"; dropping
#: them keeps a self-reported digest out of both the record and the hash.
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
    """One rejected change batch.

    Isomorphic to ``routing.contract.RouteRequestError``: ``status_code`` is the
    HTTP status the CLI/service must report, ``error_code`` is one of
    :data:`ERROR_CODES` and ``field`` names the offending field (dot path with
    list indexes, e.g. ``operations[0].action``) when one exists.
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
        """Serialisable form for ``validate``/``plan`` failure reports."""
        return {
            "statusCode": self.status_code,
            "errorCode": self.error_code,
            "field": self.field,
            "message": self.message,
        }


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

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
    """Drop submitter-asserted digests (never trusted, never hashed)."""
    return {key: value for key, value in mapping.items() if key not in SELF_REPORTED_DIGEST_FIELDS}


def _normalize_operation(operation: dict[str, Any]) -> dict[str, Any]:
    """Re-emit an operation with a fixed key order, without touching values."""
    return {name: operation[name] for name in _OPERATION_FIELD_ORDER if name in operation}


# ---------------------------------------------------------------------------
# Digests - operations order is semantics, so it is never sorted
# ---------------------------------------------------------------------------

def operation_fingerprint(operation: dict) -> str:
    """Canonical sha256 of a single operation.

    ``canonical`` already sorts object keys, so the digest is independent of the
    order the submitter wrote the operation's *fields* in; the order of the
    operations themselves is untouched by construction.
    """
    if not isinstance(operation, dict):
        _reject(ERROR_INVALID_VALUE, "operations[]", "operation must be a JSON object")
    return canonical(_strip_self_reported_digest(operation))


def canonical_batch_digest(batch: dict) -> str:
    """Tool-computed canonical digest of a whole batch.

    Construction (《契约》§6.1, 《开发文档》8.2):
      1. drop every self-reported digest field from the batch object;
      2. replace ``operations`` with the list of per-operation canonical
         fingerprints, **in the submitted order** (no sorting, ever);
      3. canonical-hash the resulting object (``sort_keys=True``,
         ``separators=(",", ":")``) -> full 64-hex sha256.

    Computing this digest must never reorder ``operations``: two batches that
    differ only in operation order are different batches and must hash
    differently.
    """
    if not isinstance(batch, dict):
        _reject(ERROR_INVALID_SCHEMA, "batch", "batch must be a JSON object")
    payload = _strip_self_reported_digest(batch)
    operations = payload.get("operations")
    if isinstance(operations, list):
        payload["operations"] = [operation_fingerprint(item) for item in operations]
    return canonical(payload)


# ---------------------------------------------------------------------------
# Validation / normalisation
# ---------------------------------------------------------------------------

def normalize_batch(batch: dict) -> dict:
    """Re-emit a batch in canonical key order.

    Non-validating: unknown keys and self-reported digest fields are dropped,
    values are copied verbatim, and ``operations`` keeps its submitted order.
    :func:`validate_batch` calls this only after every rule has passed.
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
    """Strictly validate a decoded batch; return the normalised batch.

    Never generates or mutates data: values are copied verbatim, defaults are
    not invented, and ``operations`` keeps its submitted order.  The whole batch
    is accepted or rejected - there is no partial application.  Every violation
    raises :class:`BatchError`.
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


# ---------------------------------------------------------------------------
# State machine
# ---------------------------------------------------------------------------

def is_failed_state(state: str) -> bool:
    """True for ``failed:<stage>`` with a non-empty stage."""
    return (
        isinstance(state, str)
        and state.startswith(FAILED_STATE_PREFIX)
        and len(state) > len(FAILED_STATE_PREFIX)
    )


def is_active_state(state: str) -> bool:
    """True only for the activated state ``active`` (``activating`` is not live)."""
    return state == "active"


def stage_of(state: str) -> str:
    """Plain stage name of a state: ``failed:preparing`` -> ``preparing``."""
    if is_failed_state(state):
        return state[len(FAILED_STATE_PREFIX):]
    return state


def is_known_state(state: str) -> bool:
    """True when ``state`` is a batch state or a well-formed ``failed:<stage>``."""
    if is_failed_state(state):
        return stage_of(state) in BATCH_STATES
    return state in BATCH_STATES


def next_state(current: str, event: str) -> str:
    """Return the state reached from ``current`` by ``event``.

    ``event`` is the **destination state name** (``validated``, ``planned``,
    ``preparing``, ``prepared``, ``activating``, ``active``) so the table can be
    audited against :data:`BATCH_STATES` one-to-one.  Additional events:

    * ``"fail"`` / ``"failed"`` -> ``failed:<stage of current>`` (《开发文档》8.3);
    * ``"failed:<stage>"`` -> records that exact failure of the current stage;
    * ``"retry"`` -> back to the stage of a failed attempt (the caller must keep
      the failed attempt record: recovery uses a new attempt of the same batch,
      and a successful batch is never re-executed - 《开发文档》8.2/8.4);
    * an event equal to ``current`` -> ``current``, i.e. an idempotent re-run of
      an already reached stage (a retried, already activated batch reports the
      activated fact instead of failing).

    ``active`` is terminal apart from that self transition.  Every illegal move
    raises ``BatchError(stage_conflict)``; an unrecognised *current* state raises
    ``invalid_value`` because there is no transition table to consult.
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
    """Build one batch state record (《契约》§6.1, 《开发文档》8.3).

    ``stage`` is a batch state (``received``…``active``) or a failure state
    (``failed:<stage>``).  ``detail`` and ``extra`` carry the per-stage facts
    (plan digest, prepared receipt, attempt number, ...).  The returned record
    is JSON-serialisable and uses a fixed key order; reserved keys cannot be
    overridden through ``extra``.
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
