"""Own the durable switch, rollback and crash recovery for one data directory.
统一管理由同一数据目录发起的版本启用、回退和故障恢复。
"""

from contextlib import closing, contextmanager
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3

from data_maintenance.preparation import verify_prepared
from data_maintenance.release_records import baseline, digest, read, require, write
from routing.runtime import (
    ActivationBarrier, DEFAULT_ACTIVE_POINTER_RELPATH, DEFAULT_ACTIVATION_LOCK_RELPATH, RuntimeManager,
)
from scripts.snapshot_reader import load_active_artifact_manifest, within

AREA = Path(".local-work/data-maintenance")
POINTER = Path(DEFAULT_ACTIVE_POINTER_RELPATH)
LOCK = Path(DEFAULT_ACTIVATION_LOCK_RELPATH)


def _now():
    return datetime.now(timezone.utc).isoformat()


def _guard(root):
    path = within(root, LOCK)
    within(root, AREA / "transactions")
    within(root, POINTER)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("ab"):
        pass
    return ActivationBarrier(str(path))


def revocation_floor(*, root, config=None):
    name = (config or {}).get("revocationFloorPath", AREA / "revocation-floor.json")
    path = within(Path(root).resolve(), name)
    data = read(path) if path.exists() else {"schema": "revocation-floor@1", "revoked": []}
    require(isinstance(data["revoked"], list), "Invalid revocation floor")
    return data


def _revoked(root, candidate, config):
    # Resolve real object identities even when rollback was requested by snapshot id.
    # 按版本编号回退时也必须检查实际记录，不能只检查调用方传来的名称。
    keys = {"id", "recordId", "objectId", "edgeId", "endpointId", "routeId", "relationId",
            "entityId", "nodeId", "routeNodeId", "physicalInstanceId", "evidenceId"}
    revoked = set()
    for row in revocation_floor(root=root, config=config)["revoked"]:
        require(isinstance(row, (str, dict)), "Invalid revocation record")
        values = [row] if isinstance(row, str) else [row[k] for k in keys & row.keys()]
        require(values and all(isinstance(k, str) and k for k in values), "Invalid revoked identifier")
        revoked.update(values)
    if not revoked:
        return []

    hits = set()

    def visit(value):
        if isinstance(value, list):
            for item in value:
                visit(item)
        elif isinstance(value, dict):
            for key, item in value.items():
                if key in keys and isinstance(item, str) and item in revoked:
                    hits.add(item)
                elif key in ("containsRevoked", "revoked") and isinstance(item, list):
                    hits.update(k for k in item if isinstance(k, str) and k in revoked)
                visit(item)

    for name in candidate["files"]:
        path = within(root / candidate["generationPath"], name)
        if name.endswith(".json"):
            visit(json.loads(path.read_bytes()))
        elif name.endswith(".jsonl"):
            with path.open(encoding="utf-8") as stream:
                for line in stream:
                    visit(json.loads(line))
        elif name == ".local-work/read-model/player-entity-read-model.sqlite3":
            # Published identifiers also occur only in the query database.
            # 部分已发布标识只出现在查询库中。
            query = """
                SELECT entity_id FROM entities
                UNION ALL SELECT relation_id FROM relations
                UNION ALL SELECT physical_instance_id FROM physical_instances
            """
            try:
                with closing(sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)) as database:
                    hits.update(value for (value,) in database.execute(query) if value in revoked)
            except sqlite3.Error as error:
                raise ValueError("Cannot check revoked identifiers in the read model") from error
        else:
            raise ValueError(f"Cannot check revoked identifiers in {name}")
    return sorted(hits)


def _legacy_high_water(directory):
    # Legacy entries are read as witnesses only. All new state lives in the journal.
    # 旧记录仅用于核实已用序号，新事务只写入同一套日志。
    def highest(value):
        if isinstance(value, list):
            return max((highest(v) for v in value), default=0)
        result = 0
        if isinstance(value, dict):
            for key, item in value.items():
                if key in {"activationSequence", "activation_sequence", "sequence", "plannedSequence",
                           "sequenceHighWater", "lastIssuedSequence"} and item is not None:
                    require(type(item) is int and item >= 0, "Malformed historical activation sequence")
                    result = max(result, item)
                elif isinstance(item, (dict, list)):
                    result = max(result, highest(item))
        return result

    floor = 0
    for name in ("activation-sequence.json", "recovery-record.json", "activation-recovery.json"):
        path = directory / name
        if path.exists():
            floor = max(floor, highest(read(path)))
    log = directory / "recovery-log.jsonl"
    if log.exists():
        with log.open("rb") as stream:
            for line in stream:
                require(line.endswith(b"\n"), "Unterminated historical recovery record")
                event = json.loads(line)
                require(isinstance(event, dict), "Invalid historical recovery record")
                floor = max(floor, highest(event))
    return floor


def _history(root):
    rows = []
    for path in sorted((root / AREA / "transactions").glob("*.json")):
        row = read(path)
        require(row.pop("recordDigest") == digest(row) and row["schema"] == "release-transaction@1"
                and path.stem == f"{row['pointer']['activationSequence']:020d}"
                and row["status"] in {"switching", "active", "cancelled", "failed"},
                f"Corrupt activation history: {path.name}")
        if rows:
            require(rows[-1]["status"] != "switching"
                    and rows[-1]["pointer"]["activationSequence"] + 1 == row["pointer"]["activationSequence"],
                    "Incomplete activation history")
        rows.append(row)
    return rows


def batch_status(*, root, batch_id):
    root = Path(root).resolve(strict=True)
    for row in reversed(_history(root)):
        if row["key"] == batch_id:
            current = load_active_artifact_manifest(root)
            return {"state": row["status"], "active": current == row["pointer"] and row["status"] == "active",
                    "activationSequence": row["pointer"]["activationSequence"],
                    "batchDigest": row["receipt"]["batchDigest"], "reason": row.get("reason")}
    return {}


def _check_consistency(active, history):
    latest = next((row for row in reversed(history) if row["status"] != "cancelled"), None)
    if latest:
        require(latest["status"] == "active" and latest["pointer"] == active, "Run recovery before switching")
    elif active:
        require("candidateDigest" not in active, "Missing transaction history for this release")


def _record(root, row, status, reason=None):
    row.update(status=status, updatedAt=_now())
    if reason:
        row["reason"] = reason
    path = root / AREA / "transactions" / f"{row['pointer']['activationSequence']:020d}.json"
    require(status != "switching" or not path.exists(), "Sequence already reserved")
    write(path, {**row, "recordDigest": digest(row)})


def _result(row, active, *, retry=False):
    return {
        "schema": "activation-result@2", **baseline(row["pointer"]), "current": baseline(active),
        "idempotent": retry, "batchId": row["key"], "scope": row["pointer"]["scope"],
        "candidateDigest": row["pointer"]["candidateDigest"],
        "acceptanceDigest": row["pointer"]["acceptanceDigest"], "releaseAllowed": False,
    }


def _retry(history, key, receipt, active):
    for row in history:
        if row["status"] == "active" and row["key"] == key:
            require(digest(receipt) == digest(row["receipt"]), "Batch identity reused with different contents")
            return _result(row, active, retry=True)
    return None


def _verify(root, config, receipt):
    candidate = verify_prepared(receipt, root=root, config=config)
    revoked = _revoked(root, candidate, config)
    require(not revoked, f"Refusing to restore revoked objects: {revoked[:8]}")
    return candidate


@contextmanager
def _preload(manager, candidate, receipt):
    prepared = manager.prepare_activation_record(candidate, receipt)
    try:
        yield prepared
    finally:
        discard = getattr(manager, "discard_activation_record", None)
        if discard:
            discard(prepared)


def _apply(manager, pointer, prepared):
    try:
        result = manager.apply_activation_record(pointer, prepared)
        require(baseline(result) == baseline(pointer), "Runtime did not acknowledge the exact version")
    except Exception:
        manager.fail_closed_activation()
        raise


def _commit(root, history, previous, key, operation, receipt, candidate, manager, prepared):
    # Reserving the sequence and recording intent are one durable operation.
    # 先把预留序号和切换意图持久写入同一条记录，再替换活动指针。
    sequence = 1 + max(
        _legacy_high_water(root / AREA),
        previous["activationSequence"] if previous else 0,
        history[-1]["pointer"]["activationSequence"] if history else 0,
    )
    pointer = {
        **candidate, "activationSequence": sequence, "batchId": key,
        "batchDigest": receipt["batchDigest"], "acceptanceDigest": receipt["acceptanceDigest"],
        "scope": receipt["acceptance"]["scope"], "releaseAllowed": False,
    }
    row = {
        "schema": "release-transaction@1", "key": key, "operation": operation,
        "startedAt": _now(), "previous": previous, "pointer": pointer, "receipt": receipt,
    }
    _record(root, row, "switching")
    write(root / POINTER, pointer)
    _apply(manager, pointer, prepared)
    _record(root, row, "active")
    return _result(row, pointer)


def _switch(root, config, receipt, expected, manager, operation, key):
    root = Path(root).resolve(strict=True)
    manager = manager or RuntimeManager(root=root, config=config)
    with _guard(root):
        previous = load_active_artifact_manifest(root)
        history = _history(root)
        _check_consistency(previous, history)
        prior = _retry(history, key, receipt, previous)
        if prior:
            return prior
        require(expected == baseline(previous), "Unexpected activation baseline")
        if operation == "initialize":
            require(previous is None and not any(r["status"] == "active" for r in history),
                    "Cannot initialize an existing release")
        else:
            require(previous is not None, "Uninitialized directory: initialize an accepted candidate first")
        if operation != "rollback":
            require(receipt["plan"]["baseline"] == expected, "Prepared for a different release")
    candidate = _verify(root, config, receipt)
    with _preload(manager, candidate, receipt) as prepared, _guard(root):
        active = load_active_artifact_manifest(root)
        history = _history(root)
        _check_consistency(active, history)
        prior = _retry(history, key, receipt, active)
        if prior:
            return prior
        require(previous == active, "Baseline changed while preparing the runtime")
        _verify(root, config, receipt)
        return _commit(root, history, previous, key, operation, receipt, candidate, manager, prepared)


def activate_prepared(*, root, config, receipt, expected_active, runtime_manager=None, initialize=False):
    require(initialize == (expected_active is None), "Only initialization may omit a baseline")
    return _switch(root, config, receipt, expected_active, runtime_manager,
                   "initialize" if initialize else "activate", receipt["batchId"])


def _target(root, target):
    for row in reversed(_history(root)):
        pointer = row["pointer"]
        if row["status"] != "active":
            continue
        if target in (pointer["snapshotId"], pointer["candidateDigest"], pointer["generationPath"],
                      str(root / pointer["generationPath"])):
            return row["receipt"]
    raise ValueError("Refusing rollback to an unknown or unverified release")


def check_rollback_compatible(*, root, config, target_snapshot):
    root = Path(root).resolve(strict=True)
    try:
        _verify(root, config, _target(root, target_snapshot))
    except (OSError, ValueError, KeyError) as exc:
        return {"compatible": False, "reason": str(exc)}
    return {"compatible": True, "reason": "Rechecked the candidate and current revocation floor"}


def rollback(*, root, config, target_snapshot, expected_active, runtime_manager=None):
    root = Path(root).resolve(strict=True)
    receipt = _target(root, target_snapshot)
    key = "rollback:" + digest([expected_active, receipt["candidateDigest"]])
    return _switch(root, config, receipt, expected_active, runtime_manager, "rollback", key)


def recover_after_crash(*, root, config, runtime_manager=None):
    root = Path(root).resolve(strict=True)
    manager = runtime_manager or RuntimeManager(root=root, config=config)
    with _guard(root):
        history = _history(root)
        high = _legacy_high_water(root / AREA)
        if history:
            high = max(high, history[-1]["pointer"]["activationSequence"])
        pointer = read(root / POINTER) if (root / POINTER).exists() else None
        status = "confirmed"
        if history and history[-1]["status"] == "switching" and pointer == history[-1]["previous"]:
            _record(root, history[-1], "cancelled")
            status = "not_switched"
        if not pointer:
            require(not any(r["status"] == "active" for r in history), "Active pointer missing")
            return {"outcome": "uninitialized", "sequenceHighWater": high, "ready": False}
        latest = next((r for r in reversed(history) if r["status"] != "cancelled"), None)
        if latest is None and "candidateDigest" not in pointer:
            legacy = load_active_artifact_manifest(root)
            return {"outcome": "legacy_pending_import", "ready": False,
                    "sequenceHighWater": max(high, legacy["activationSequence"]), **baseline(legacy)}
        require(latest and latest["pointer"] == pointer, "No matching maintenance transaction")
        try:
            candidate = _verify(root, config, latest["receipt"])
            require(load_active_artifact_manifest(root) == pointer, "Active manifest changed")
        except (ValueError, OSError, KeyError) as error:
            manager.fail_closed_activation()
            _record(root, latest, "failed", str(error))
            for row in reversed(history):
                if row["status"] != "active":
                    continue
                try:
                    candidate = _verify(root, config, row["receipt"])
                except (ValueError, OSError, KeyError):
                    continue
                with _preload(manager, candidate, row["receipt"]) as prepared:
                    result = _commit(root, history, pointer, f"restore:{high}", "restore",
                                     row["receipt"], candidate, manager, prepared)
                    return {**result, "outcome": "restored", "ready": True}
            raise ValueError("No usable release remains in the transaction history") from error
        with _preload(manager, candidate, latest["receipt"]) as prepared:
            _apply(manager, pointer, prepared)
        if latest["status"] in {"switching", "failed"}:
            _record(root, latest, "active")
        return {"outcome": status, "ready": True, **baseline(pointer), "sequenceHighWater": high}
