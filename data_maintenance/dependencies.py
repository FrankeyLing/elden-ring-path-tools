#!/usr/bin/env python3
"""Trace dependencies between records, order the build and compare its output. Only the build graph must be acyclic.
按记录追踪依赖、安排构建顺序并核对结果。构建任务之间不能循环依赖，游戏道路允许形成环路。
"""
from __future__ import annotations

import heapq
import json
from collections import deque
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence

from scripts.acquisition_execution import read_json
from scripts.snapshot_reader import content_digest as record_digest


RECORD_DEPENDENCIES_SCHEMA = "record-dependencies@1"
DEPENDENCY_IMPACT_SCHEMA = "dependency-impact@1"
DIGEST_COMPARISON_SCHEMA = "dependency-digest-comparison@1"
INCREMENTAL_COMPARISON_SCHEMA = "incremental-vs-full-comparison@1"


BUILD_DEPENDENCY_CYCLE = "build_dependency_cycle"

# Cap diagnostic paths without limiting the dependency traversal.
# 只限制报告中显示的路径长度，依赖检查会继续遍历。
MAX_VIA = 16
MAX_DIFFERENCES = 500
MAX_COMPARISON_NODES = 200_000
# Reject deeply nested metadata before exhausting the call stack.
# 元数据嵌套过深时提前拒绝，避免耗尽调用栈。
MAX_NORMALISE_DEPTH = 64

# Sort only declared sets because route steps must retain their order.
# 只对声明为集合的字段排序，避免改动路线步骤的先后顺序。
SET_LIKE_FIELD_KEYS: tuple[str, ...] = (
    "aliases", "requires", "conditionRefs", "conditions", "bindingIds", "provenanceRefs",
    "activatedGraceIds", "knownEntityIds", "graceIds", "sourceIds", "sourceFiles",
    "sourceFileIds", "evidenceRefs", "objectIds", "recordIds", "directDeps", "reverseDeps",
    "fieldClasses", "recordTypes", "impactedObjects", "unaffectedObjects", "retiredEndpoints",
    "tags", "labels", "ids", "gaps", "warnings",
)

GLOBAL_SCOPE = "global"
RECORD_SCOPE = "record"

# Unknown changes must include every transitive dependent.
# 遇到未知变更时，必须检查所有直接和间接依赖该记录的对象。
FALLBACK_RULE_ID = "impact.unknown_change_conservative"
_FALLBACK_RULE: dict[str, Any] = {
    "ruleId": FALLBACK_RULE_ID,
    "matrixRow": 999,
    "changeKind": "unknown_change",
    "recordTypes": ["*"],
    "changedFields": ["*"],
    "mustRecheck": ["all_dependents_of_changed_object"],
    "recheckRecordTypes": ["*"],
    "mustNotRedo": [],
    "notRedoRecordTypes": [],
    "scope": RECORD_SCOPE,
    "synthetic": True,
    "rationale": (
        "变更未匹配到 9.2 矩阵的任何一行：无法证明可以安全缩小范围，因此对该对象的全部"
        "反向依赖做完整闭包重查；不做对象类型门控，也不跳过检查。"
    ),
}


class BuildDependencyCycleError(RuntimeError):
    """Build tasks depend on one another in a cycle.
    构建任务之间出现了循环依赖。
    """

    code = BUILD_DEPENDENCY_CYCLE

    def __init__(self, cycle: Sequence[str], remaining: Sequence[str]) -> None:
        self.cycle = [str(item) for item in cycle]
        self.remaining = [str(item) for item in remaining]
        detail = " -> ".join(self.cycle) if self.cycle else ", ".join(self.remaining[:8])
        super().__init__(
            f"{BUILD_DEPENDENCY_CYCLE}: build dependency graph contains a cycle ({detail}). "
            "Acyclic ordering is impossible; this is the build graph, not the road graph."
        )


class DependencyInputError(ValueError):
    """The supplied dependency records have an invalid structure.
    传入的依赖记录结构无效。
    """


def _text(value: Any) -> str:
    return value if isinstance(value, str) else ("" if value is None else str(value))


def _token(value: Any) -> str:
    """Match field categories across naming conventions.
    统一字段类别的写法，便于匹配同名字段。
    """
    return "".join(ch for ch in _text(value).lower() if ch.isalnum())


SET_LIKE_FIELD_TOKENS: frozenset[str] = frozenset(_token(key) for key in SET_LIKE_FIELD_KEYS)


def _sorted_unique(values: Iterable[Any]) -> list[str]:
    return sorted({_text(item) for item in values if _text(item)})


def _normalise_json(value: Any, _depth: int = 0) -> Any:
    """Canonicalize nested mappings and sets while preserving sequence order.
    统一嵌套映射和集合的表示，并保留序列的原始顺序。
    """
    if _depth > MAX_NORMALISE_DEPTH:
        raise DependencyInputError(f"value nesting exceeds MAX_NORMALISE_DEPTH={MAX_NORMALISE_DEPTH}")
    if isinstance(value, Mapping):
        return {
            _text(key): _normalise_json(value[key], _depth + 1)
            for key in sorted((_text(key) for key in value))
        }
    if isinstance(value, (set, frozenset)):
        return sorted((_normalise_json(item, _depth + 1) for item in value), key=_stable_sort_key)
    if isinstance(value, (list, tuple)):
        return [_normalise_json(item, _depth + 1) for item in value]
    return value


def _stable_sort_key(value: Any) -> str:
    """Order mixed types without comparing their values directly.
    为不同类型的值生成统一排序键，避免直接比较异类值。
    """
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
    except (TypeError, ValueError):  # pragma: no cover - default=str keeps this reachable only for exotic types
        return repr(value)


def _lookup(mapping: Mapping[Any, Any]) -> dict[str, Any]:
    """Make non-string keys addressable by their string representation.
    用字符串形式查找非字符串键。
    """
    return {_text(key): mapping[key] for key in mapping}


def _normalise_target(value: Any, _depth: int = 0) -> Any:
    """Canonicalize target bindings as sets without reordering the target sequence.
    按集合整理目标绑定，同时保留目标顺序。
    """
    if _depth > MAX_NORMALISE_DEPTH:
        raise DependencyInputError(f"resolved_target nesting exceeds MAX_NORMALISE_DEPTH={MAX_NORMALISE_DEPTH}")
    if isinstance(value, Mapping):
        flat = _lookup(value)
        out: dict[str, Any] = {}
        for key in sorted(flat):
            item = flat[key]
            if key in ("bindingIds", "conditionRefs", "provenanceRefs") and isinstance(item, (list, tuple, set, frozenset)):
                out[key] = sorted({_text(entry) for entry in item})
            else:
                out[key] = _normalise_target(item, _depth + 1)
        return out
    if isinstance(value, (set, frozenset)):
        return sorted((_normalise_target(item, _depth + 1) for item in value), key=_stable_sort_key)
    if isinstance(value, (list, tuple)):
        return [_normalise_target(item, _depth + 1) for item in value]
    return value


def _normalise_mapping(value: Any) -> dict[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        raise DependencyInputError(f"expected a mapping, got {type(value).__name__}")
    flat = _lookup(value)
    return {key: _normalise_json(flat[key]) for key in sorted(flat)}


def _normalise_id_collection(value: Any) -> list[str] | None:
    """Keep unknown ownership distinct from a confirmed empty collection.
    区分持有情况未知与已确认没有持有记录。
    """
    if value is None:
        return None
    if isinstance(value, (str, bytes)):
        raise DependencyInputError("expected a collection of ids, got a scalar string")
    if isinstance(value, Mapping):
        raise DependencyInputError("expected a collection of ids, got a mapping")
    if not isinstance(value, Iterable):
        raise DependencyInputError(f"expected a collection of ids, got {type(value).__name__}")
    return sorted({_text(item) for item in value if _text(item)})


def _records_of(dependencies: Any) -> tuple[dict[str, dict[str, Any]], dict[str, str]]:
    """Read records and their types from a dependency report or a keyed mapping.
    从依赖报告或按编号索引的映射中读取记录和类型。
    """
    if dependencies is None:
        return {}, {}
    if not isinstance(dependencies, Mapping):
        raise DependencyInputError(f"dependencies must be a mapping, got {type(dependencies).__name__}")
    report = dependencies.get("records")
    if isinstance(report, Mapping):
        records = {
            _text(key): dict(value)
            for key, value in report.items()
            if isinstance(value, Mapping)
        }
        declared = dependencies.get("recordTypes")
        types = {
            _text(key): _text(value)
            for key, value in (declared.items() if isinstance(declared, Mapping) else ())
        }
    else:
        records = {
            _text(key): dict(value)
            for key, value in dependencies.items()
            if isinstance(value, Mapping) and not _text(key).startswith("_")
        }
        types = {}
    for object_id, record in records.items():
        declared_type = record.get("recordType")
        if isinstance(declared_type, str) and declared_type:
            types.setdefault(object_id, declared_type)
    return records, types


def _dependents_index(records: Mapping[str, Mapping[str, Any]]) -> dict[str, set[str]]:
    """Combine declared reverse links with those inferred from direct dependencies.
    合并显式反向引用和从直接依赖推导的反向引用。
    """
    index: dict[str, set[str]] = {}
    for object_id, record in records.items():
        for dependent in record.get("reverseDeps") or ():
            name = _text(dependent)
            if name:
                index.setdefault(object_id, set()).add(name)
        for dependency in record.get("directDeps") or ():
            name = _text(dependency)
            if name:
                index.setdefault(name, set()).add(object_id)
        index.setdefault(object_id, set())
    return index


def dependency_record(
    *,
    object_id: str,
    field_classes: Iterable[str],
    content_digest: str,
    rule_version: str,
    direct_deps: Iterable[str] = (),
    reverse_deps: Iterable[str] = (),
) -> dict[str, Any]:
    """Record prerequisites and dependents separately for each object.
    每个对象分别记录它引用的对象和引用它的对象。
    """
    if not _text(object_id):
        raise DependencyInputError("objectId must be a non-empty string")
    return {
        "objectId": _text(object_id),
        "fieldClasses": _sorted_unique(field_classes),
        "contentDigest": _text(content_digest),
        "ruleVersion": _text(rule_version),
        "directDeps": _sorted_unique(direct_deps),
        "reverseDeps": _sorted_unique(reverse_deps),
    }


def build_record_dependencies(
    objects: Iterable[Mapping[str, Any]] | Mapping[str, Any],
    *,
    rule_version: str | None = None,
    text_reader: Callable[[str], Any] | None = None,
) -> dict[str, Any]:
    """Index dependencies by object and record file digests separately. Report missing prerequisites so a partial graph stays visible.
    按对象建立依赖索引，另行记录文件摘要。报告会列出缺失的前置记录，便于检查依赖图是否完整。
    """
    bundle = None
    if isinstance(objects, Mapping):
        if not isinstance(objects.get("records"), (list, tuple)):
            raise DependencyInputError(
                "build_record_dependencies: a mapping input must be a dependency-source bundle "
                "with a 'records' list"
            )
        bundle = objects
        objects = bundle.get("records") or []
        if rule_version is None:
            rule_version = _text(bundle.get("ruleVersion")) or None
    if not _text(rule_version):
        raise DependencyInputError("ruleVersion must be a non-empty string")

    staged: dict[str, dict[str, Any]] = {}
    observed_types: dict[str, str] = {}
    file_digests: dict[str, str] = {}
    declared_file_digests: dict[str, str] = {}
    warnings: list[str] = []
    skipped = 0
    duplicates: list[str] = []

    if bundle is not None:
        for entry in bundle.get("files") or ():
            if not isinstance(entry, Mapping):
                warnings.append("skipped non-object file entry")
                continue
            name = (
                _text(entry.get("fileId"))
                or _text(entry.get("relativePath"))
                or _text(entry.get("path"))
            )
            if not name:
                warnings.append("skipped file entry without a usable id/path")
                continue
            declared_file_digests[name] = _text(entry.get("digest") or entry.get("contentDigest"))

    for raw in objects or ():
        if not isinstance(raw, Mapping):
            skipped += 1
            warnings.append(f"skipped non-object entry of type {type(raw).__name__}")
            continue
        object_id = _text(raw.get("objectId"))
        if not object_id:
            skipped += 1
            warnings.append("skipped entry without objectId")
            continue
        if object_id in staged:
            duplicates.append(object_id)
            warnings.append(f"duplicate objectId {object_id!r}: last declaration wins")
        record_type = _text(raw.get("recordType")) or "unknown"
        fields = raw.get("fields")
        if fields is not None and not isinstance(fields, Mapping):
            skipped += 1
            warnings.append(f"{object_id}: fields must be a mapping, entry skipped")
            continue
        fields = dict(fields or {})
        declared_classes = raw.get("fieldClasses")
        if isinstance(declared_classes, (list, tuple, set, frozenset)):
            field_classes = _sorted_unique(declared_classes)
        elif fields:
            field_classes = sorted({_text(key) for key in fields})
        else:
            field_classes = []

        # Road edges are content within one record, so they impose no build order.
        # 道路连接属于记录内容，不参与构建排序。
        content_source = {
            "recordType": record_type,
            "fields": _normalise_json(fields),
        }
        road_edges = raw.get("roadEdges")
        if road_edges is not None:
            content_source["roadEdges"] = _normalise_json(road_edges)
        road_graph = raw.get("roadGraph")
        if road_graph is not None:
            content_source["roadGraph"] = _normalise_json(road_graph)

        declared_digest = raw.get("contentDigest")
        content_digest = _text(declared_digest) if _text(declared_digest) else record_digest(content_source)

        declared_files = raw.get("fileDigests")
        if isinstance(declared_files, Mapping):
            for path, digest in declared_files.items():
                file_digests[_text(path)] = _text(digest)
        for source_file_id in raw.get("sourceFileIds") or raw.get("sourceFiles") or ():
            name = _text(source_file_id)
            if name:
                file_digests.setdefault(name, declared_file_digests.get(name, ""))

        pointer = _text(raw.get("sourcePath")) or _text(raw.get("textPointer"))
        if pointer:
            if text_reader is None:
                warnings.append(f"{object_id}: source pointer {pointer!r} not read (no text_reader)")
            else:
                text = text_reader(pointer)
                if text is None:
                    warnings.append(f"{object_id}: text_reader returned no text for {pointer!r}")
                else:
                    file_digests[pointer] = record_digest({"pointer": pointer, "text": _text(text)})

        staged[object_id] = {
            "objectId": object_id,
            "recordType": record_type,
            "fieldClasses": field_classes,
            "contentDigest": content_digest,
            "directDeps": _sorted_unique(raw.get("directDeps") or ()),
            "declaredReverseDeps": _sorted_unique(raw.get("reverseDeps") or ()),
        }
        observed_types[object_id] = record_type

    derived_reverse: dict[str, set[str]] = {object_id: set() for object_id in staged}
    for object_id in sorted(staged):
        for dependency in staged[object_id]["directDeps"]:
            derived_reverse.setdefault(dependency, set()).add(object_id)

    # Preserve missing references for the impact report.
    # 保留缺失的引用，以便在影响报告中列出。
    missing_dependencies: dict[str, list[str]] = {}
    for object_id in sorted(staged):
        for dependency in staged[object_id]["directDeps"]:
            if dependency not in staged:
                missing_dependencies.setdefault(dependency, []).append(object_id)
    for dependency_id, referrers in sorted(missing_dependencies.items()):
        warnings.append(
            f"missing dependency record {dependency_id!r}: referenced by "
            f"{', '.join(sorted(set(referrers)))}; the dependency is unresolved and its "
            "consumers must not reuse old qualification"
        )

    records: dict[str, dict[str, Any]] = {}
    for object_id in sorted(staged):
        entry = staged[object_id]
        reverse = set(entry["declaredReverseDeps"]) | derived_reverse.get(object_id, set())
        records[object_id] = dependency_record(
            object_id=object_id,
            field_classes=entry["fieldClasses"],
            content_digest=entry["contentDigest"],
            rule_version=rule_version,
            direct_deps=entry["directDeps"],
            reverse_deps=reverse,
        )

    # A file digest declared by its object takes precedence over the bundle value.
    # 对象自己声明的文件摘要优先于整包提供的值。
    for name in declared_file_digests:
        file_digests.setdefault(name, declared_file_digests[name])

    return {
        "schema": RECORD_DEPENDENCIES_SCHEMA,
        "ruleVersion": _text(rule_version),
        "records": records,
        "fileDigests": {key: file_digests[key] for key in sorted(file_digests)},
        # Keep type information outside the fixed record format.
        # 在固定格式的记录之外保存类型，供规则匹配使用。
        "recordTypes": {key: observed_types[key] for key in sorted(observed_types)},
        "missingDependencyIds": sorted(missing_dependencies),
        "missingDependencies": {key: sorted(set(value)) for key, value in sorted(missing_dependencies.items())},
        "counts": {
            "inputObjects": len(staged),
            "recordDependencies": len(records),
            "fileDigests": len(file_digests),
            "skippedObjects": skipped,
            "duplicateObjectIds": len(sorted(set(duplicates))),
            "missingDependencyIds": len(missing_dependencies),
        },
        "warnings": sorted(warnings),
    }


def load_impact_rules(source: Any = None) -> dict[str, Any]:
    """Load the explicitly supplied rule document. 读取调用方指定的规则文档。"""
    if source is None:
        raise DependencyInputError("supply the impact rules associated with this installation")
    elif isinstance(source, (str, Path)):
        payload = read_json(Path(source))
    elif isinstance(source, Mapping):
        payload = dict(source)
    else:
        raise DependencyInputError(f"unsupported impact rule source: {type(source).__name__}")
    rules = payload.get("rules")
    if not isinstance(rules, list) or not all(isinstance(rule, Mapping) for rule in rules):
        raise DependencyInputError("impact rules must contain a 'rules' list of objects")
    if not rules:
        raise DependencyInputError("impact rules table is empty")
    return payload


def _coerce_rules(impact_rules: Any) -> list[dict[str, Any]]:
    """Convert supported rule documents into a list of rules.
    将支持的规则文档统一为规则列表。
    """
    if impact_rules is None:
        document = load_impact_rules()
    elif isinstance(impact_rules, Mapping):
        document = dict(impact_rules)
    elif isinstance(impact_rules, (list, tuple)):
        document = {"schema": "impact-rules@1", "rules": list(impact_rules)}
    elif isinstance(impact_rules, (str, Path)):
        document = load_impact_rules(impact_rules)
    else:
        raise DependencyInputError(f"unsupported impact_rules: {type(impact_rules).__name__}")
    rules = document.get("rules")
    if not isinstance(rules, list) or not all(isinstance(rule, Mapping) for rule in rules):
        raise DependencyInputError("impact_rules must contain a 'rules' list of objects")
    if not rules:
        raise DependencyInputError("impact_rules table is empty")
    return [dict(rule) for rule in rules]


def _rule_sort_key(rule: Mapping[str, Any]) -> tuple[int, str]:
    row = rule.get("matrixRow")
    row_number = row if isinstance(row, int) else 999
    return (row_number, _text(rule.get("ruleId")))


def _normalise_changes(
    changes: Iterable[Mapping[str, Any]],
    records: Mapping[str, Mapping[str, Any]],
    record_types: Mapping[str, str],
) -> tuple[list[dict[str, Any]], list[str], bool]:
    """Order changes consistently and infer missing field categories from each record.
    统一变更顺序，并从对应记录补齐缺失的字段类别。
    """
    merged: dict[str, dict[str, Any]] = {}
    warnings: list[str] = []
    global_declared = False
    for raw in changes or ():
        if not isinstance(raw, Mapping):
            warnings.append(f"skipped non-object change of type {type(raw).__name__}")
            continue
        declared_scope = _text(raw.get("scope") or raw.get("impactScope")).lower()
        entry_global = declared_scope == GLOBAL_SCOPE
        if entry_global:
            global_declared = True
        object_id = _text(raw.get("objectId")) or _text(raw.get("recordId"))
        if not object_id:
            if entry_global:
                # A declared global rule has no individual record to look up.
                # 显式声明的全局规则不绑定单条记录。
                continue
            warnings.append("skipped change without objectId")
            continue
        record_type = _text(raw.get("recordType")) or record_types.get(object_id, "unknown")
        declared = raw.get("changedFields")
        if isinstance(declared, (list, tuple, set, frozenset)):
            changed_fields = _sorted_unique(declared)
        else:
            changed_fields = []
        change_kind = _text(raw.get("changeKind")) or _text(raw.get("kind")) or None
        entry = merged.setdefault(
            object_id,
            {
                "objectId": object_id,
                "recordType": record_type,
                "changedFields": set(),
                "changeKinds": set(),
                "globalScope": False,
            },
        )
        entry["changedFields"].update(changed_fields)
        if change_kind:
            entry["changeKinds"].add(change_kind)
        if entry_global:
            entry["globalScope"] = True
        if record_type != "unknown":
            entry["recordType"] = record_type

    normalised: list[dict[str, Any]] = []
    for object_id in sorted(merged):
        entry = merged[object_id]
        changed_fields = sorted(entry["changedFields"])
        if not changed_fields:
            changed_fields = list(records.get(object_id, {}).get("fieldClasses") or [])
        change_kinds = sorted(entry["changeKinds"])
        normalised.append(
            {
                "objectId": object_id,
                "recordType": entry["recordType"],
                "changedFields": changed_fields,
                "changeKind": change_kinds[0] if change_kinds else None,
                "changeKinds": change_kinds,
                "globalScope": entry["globalScope"],
            }
        )
    return normalised, warnings, global_declared


def _match_rules(change: Mapping[str, Any], rules: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Match declared change kinds or the record type and field categories. Unmatched changes retain the full reverse dependency chain.
    按声明的变更种类或记录类型与字段类别匹配规则。没有匹配项时保留全部反向依赖。
    """
    matched: list[dict[str, Any]] = []
    change_kind = change.get("changeKind")
    declared_kinds = set(change.get("changeKinds") or ())
    changed_fields = {_token(item) for item in change.get("changedFields") or ()}
    record_type = _text(change.get("recordType"))
    for rule in sorted(rules, key=_rule_sort_key):
        rule_id = _text(rule.get("ruleId"))
        if not rule_id:
            continue
        rule_kind = _text(rule.get("changeKind"))
        if rule.get("requiresChangeKind"):
            # Require an explicit declaration before expanding to every record.
            # 只有明确声明全局变更时才按全局规则检查。
            if rule_kind in declared_kinds:
                matched.append(dict(rule))
            continue
        if change_kind and rule_kind and change_kind == rule_kind:
            matched.append(dict(rule))
            continue
        if rule_kind and rule_kind in declared_kinds:
            matched.append(dict(rule))
            continue
        rule_types = [_text(item) for item in rule.get("recordTypes") or ()]
        if "*" not in rule_types and record_type not in rule_types:
            continue
        rule_fields = [_token(item) for item in rule.get("changedFields") or ()]
        if rule_fields and "*" not in rule_fields:
            if not changed_fields:
                # A field-specific rule requires a known field category.
                # 缺少字段类别时无法确认字段规则是否适用。
                continue
            if not (changed_fields & set(rule_fields)):
                continue
        matched.append(dict(rule))
    if not matched:
        matched.append(dict(_FALLBACK_RULE))
    return matched


def _append_reason(
    reasons: dict[str, dict[str, Any]],
    rule_ids_by_object: dict[str, set[str]],
    object_id: str,
    rule_id: str,
    via: Sequence[str],
    reason: str,
) -> None:
    rule_ids_by_object.setdefault(object_id, set()).add(rule_id)
    if object_id in reasons:
        # Stable traversal preserves the first explanation for each object.
        # 按固定顺序遍历，保留每个对象首次匹配的原因。
        return
    trimmed = list(via)
    if len(trimmed) > MAX_VIA:
        trimmed = trimmed[:MAX_VIA] + [f"...(+{len(via) - MAX_VIA})"]
    reasons[object_id] = {"ruleId": rule_id, "via": trimmed, "reason": reason}


def impacted_objects(
    changes: Iterable[Mapping[str, Any]],
    dependencies: Any,
    *,
    impact_rules: Any = None,
) -> dict[str, Any]:
    """Follow reverse dependencies from each change and explain why each record needs checking.
    从每项变更沿反向依赖逐层追踪，列出各条记录需要复核的原因。
    """
    records, record_types = _records_of(dependencies)
    rules = _coerce_rules(impact_rules)
    normalised_changes, warnings, global_declared = _normalise_changes(changes, records, record_types)
    dependents = _dependents_index(records)

    directly_changed = sorted({change["objectId"] for change in normalised_changes})
    universe = sorted(set(records) | set(directly_changed))

    reasons: dict[str, dict[str, Any]] = {}
    rule_ids_by_object: dict[str, set[str]] = {}
    matched_rules: dict[str, list[str]] = {}
    impacted: set[str] = set(directly_changed)
    not_redone: dict[str, str] = {}
    global_rule_ids: list[str] = []

    if global_declared:
        # A global change includes the entire known set.
        # 全局变更覆盖所有已知对象。
        for rule in sorted(rules, key=_rule_sort_key):
            if _text(rule.get("scope")) == GLOBAL_SCOPE:
                global_rule_ids.append(_text(rule.get("ruleId")))

    for change in normalised_changes:
        object_id = change["objectId"]
        matched = _match_rules(change, rules)
        matched_rules[object_id] = sorted({_text(rule.get("ruleId")) for rule in matched})
        global_matches = [rule for rule in matched if _text(rule.get("scope")) == GLOBAL_SCOPE]
        if global_matches:
            global_rule_ids.extend(_text(rule.get("ruleId")) for rule in global_matches)
            continue

        _append_reason(
            reasons,
            rule_ids_by_object,
            object_id,
            matched[0]["ruleId"],
            [object_id],
            "直接修改的对象：" + _text(matched[0].get("rationale")),
        )

        for rule in matched:
            rule_id = _text(rule.get("ruleId"))
            allowed = {_text(item) for item in rule.get("recheckRecordTypes") or ()}
            denied = {_text(item) for item in rule.get("notRedoRecordTypes") or ()}
            gated = bool(allowed) and "*" not in allowed

            queue: deque[tuple[str, list[str]]] = deque([(object_id, [object_id])])
            visited: set[str] = {object_id}
            while queue:
                node, path = queue.popleft()
                for dependent in sorted(dependents.get(node, ())):
                    if dependent in visited:
                        continue
                    visited.add(dependent)
                    dependent_type = record_types.get(dependent, "unknown")
                    if dependent_type in denied:
                        not_redone.setdefault(dependent, rule_id)
                        continue
                    if gated and dependent_type not in allowed:
                        not_redone.setdefault(dependent, rule_id)
                        continue
                    impacted.add(dependent)
                    _append_reason(
                        reasons,
                        rule_ids_by_object,
                        dependent,
                        rule_id,
                        path + [dependent],
                        f"经由依赖链 {node} <- {dependent} 受 {object_id} 的变更影响（规则 {rule_id}）",
                    )
                    queue.append((dependent, (path + [dependent])[:MAX_VIA]))

    if global_rule_ids:
        global_rule_id = sorted(set(global_rule_ids))[0]
        impacted = set(universe)
        reasons = {}
        rule_ids_by_object = {}
        for object_id in universe:
            if object_id in set(directly_changed):
                reason = (
                    f"全局条件解释规则改变（规则 {global_rule_id}），且该对象本批被直接修改；"
                    "按全量重查。"
                )
            else:
                reason = (
                    f"全局条件解释规则改变（规则 {global_rule_id}）：受该规则影响的全部数据都必须重查；"
                    "无法安全缩小时按全量处理；不得为提高缓存命中率跳过检查。"
                )
            _append_reason(reasons, rule_ids_by_object, object_id, global_rule_id, [object_id], reason)
        not_redone = {}

    # A change supplies its own identifier even when the dependency graph is empty.
    # 即使依赖图为空，变更本身也会提供对象编号。
    # Check for actual records before accepting a partial impact set.
    # 必须先确认依赖图中有记录，才能采信局部检查范围。
    if not records and (normalised_changes or global_declared):
        raise DependencyInputError(
            "impacted_objects: no usable dependency records for the supplied changes; "
            "refusing to report a partial impact set (§9.2: 无法安全缩小时按全量处理，"
            "不得为提高缓存命中率跳过检查). Supply the record-dependencies@1 report built "
            "by build_record_dependencies."
        )

    # New records may have no prior dependencies. List them separately.
    # 新记录可能没有既往依赖，因此单独列出。
    changed_without_records = sorted(set(directly_changed) - set(records))

    unaffected = [object_id for object_id in universe if object_id not in impacted]
    return {
        "schema": DEPENDENCY_IMPACT_SCHEMA,
        "ruleVersion": (dependencies or {}).get("ruleVersion") if isinstance(dependencies, Mapping) else None,
        "directlyChanged": directly_changed,
        "impacted": sorted(impacted),
        "unaffected": unaffected,
        "reasons": {key: reasons[key] for key in sorted(reasons)},
        "counts": {
            "inputObjects": len(universe),
            "changedObjects": len(directly_changed),
            "impactedObjects": len(impacted),
        },
        "impactedCount": len(impacted),
        "transitivelyImpacted": sorted(impacted - set(directly_changed)),
        "matchedRules": {key: matched_rules[key] for key in sorted(matched_rules)},
        "ruleIdsByObject": {key: sorted(rule_ids_by_object[key]) for key in sorted(rule_ids_by_object)},
        "globalScope": bool(global_rule_ids),
        "globalRuleIds": sorted(set(global_rule_ids)),
        "checksSkipped": 0,
        "notRedone": sorted(not_redone),
        "notRedoneByRule": {key: not_redone[key] for key in sorted(not_redone)},
        "granularity": "record",
        "unresolved": False,
        "changedWithoutRecords": changed_without_records,
        "missingDependencyIds": (
            list(dependencies.get("missingDependencyIds") or [])
            if isinstance(dependencies, Mapping)
            else []
        ),
        "warnings": sorted(warnings),
    }


def file_level_impact_baseline(
    changes: Iterable[Mapping[str, Any]],
    dependencies: Any = None,
) -> dict[str, Any]:
    """Estimate the former file-wide impact for comparison in tests only.
    估算按整份文件重查时的范围，仅供测试对照。
    """
    records, _ = _records_of(dependencies)
    declared = [_text(item.get("objectId")) for item in changes or () if isinstance(item, Mapping)]
    directly_changed = sorted({item for item in declared if item})
    universe = sorted(set(records) | set(directly_changed))
    impacted = list(universe) if directly_changed or changes else []
    legacy_reason = (
        "旧行为（《开发文档》3.3-1）：候选目录/共享道路/中央来源清单/审核文件以整份内容摘要进入"
        "公共依赖，公共依赖变化使全部路线进入受影响集合。"
    )
    return {
        "schema": DEPENDENCY_IMPACT_SCHEMA,
        "ruleVersion": None,
        "directlyChanged": directly_changed,
        "impacted": impacted,
        "unaffected": [object_id for object_id in universe if object_id not in set(impacted)],
        "reasons": {
            object_id: {"ruleId": "legacy.file_digest_public_dependency", "via": [], "reason": legacy_reason}
            for object_id in impacted
        },
        "counts": {
            "inputObjects": len(universe),
            "changedObjects": len(directly_changed),
            "impactedObjects": len(impacted),
        },
        "granularity": "file",
        "legacyBehaviour": "file_digest_public_dependency",
        "referenceOnly": True,
        "note": legacy_reason,
    }


def build_order(dependencies: Any) -> list[str]:
    """Order build tasks by prerequisites. Report a concrete dependency cycle if no complete order exists.
    按前置依赖排列构建任务。如果无法排出完整顺序，就给出一条实际的循环依赖路径。
    """
    records, _ = _records_of(dependencies)
    nodes = sorted(records)

    deps_of: dict[str, list[str]] = {}
    dependents: dict[str, list[str]] = {node: [] for node in nodes}
    for node in nodes:
        declared = _sorted_unique(records[node].get("directDeps") or ())
        known = [item for item in declared if item in records]
        deps_of[node] = known
    for node in nodes:
        for dependency in deps_of[node]:
            dependents[dependency].append(node)
    for node in nodes:
        dependents[node] = sorted(dependents[node])

    indegree = {node: len(deps_of[node]) for node in nodes}
    ready = [node for node in nodes if indegree[node] == 0]
    heapq.heapify(ready)
    order: list[str] = []
    while ready:
        node = heapq.heappop(ready)
        order.append(node)
        for dependent in dependents[node]:
            indegree[dependent] -= 1
            if indegree[dependent] == 0:
                heapq.heappush(ready, dependent)

    if len(order) != len(nodes):
        placed = set(order)
        remaining = sorted(node for node in nodes if node not in placed)
        raise BuildDependencyCycleError(_find_build_cycle(deps_of, remaining), remaining)
    return order


def _find_build_cycle(deps_of: Mapping[str, Sequence[str]], candidates: Sequence[str]) -> list[str]:
    """Find a cycle using an explicit traversal stack.
    用显式遍历栈找出一条循环路径。
    """
    candidate_set = set(candidates)
    white, grey, black = 0, 1, 2
    colour = {node: white for node in candidates}
    for start in sorted(candidates):
        if colour[start] != white:
            continue
        stack: list[tuple[str, int]] = [(start, 0)]
        path: list[str] = []
        on_path: set[str] = set()
        colour[start] = grey
        path.append(start)
        on_path.add(start)
        while stack:
            node, index = stack[-1]
            neighbours = [item for item in deps_of.get(node, ()) if item in candidate_set]
            if index < len(neighbours):
                stack[-1] = (node, index + 1)
                neighbour = neighbours[index]
                state = colour.get(neighbour, white)
                if state == grey and neighbour in on_path:
                    return path[path.index(neighbour):] + [neighbour]
                if state == white:
                    colour[neighbour] = grey
                    path.append(neighbour)
                    on_path.add(neighbour)
                    stack.append((neighbour, 0))
            else:
                colour[node] = black
                stack.pop()
                if path and path[-1] == node:
                    path.pop()
                on_path.discard(node)
    return list(candidates[:1])


def _digest_change(previous: Mapping[str, Any], current: Mapping[str, Any]) -> dict[str, Any]:
    changed = sorted(key for key in set(previous) | set(current) if previous.get(key) != current.get(key))
    added = sorted(key for key in current if key not in previous)
    removed = sorted(key for key in previous if key not in current)
    return {
        "changed": changed,
        "added": added,
        "removed": removed,
        "changedCount": len(changed),
        "addedCount": len(added),
        "removedCount": len(removed),
        "unchangedCount": len([key for key in set(previous) & set(current) if previous.get(key) == current.get(key)]),
        "total": len(set(previous) | set(current)),
    }


def _coerce_digest_report(objects: Any, files: Any) -> dict[str, Any]:
    """Convert raw object and file collections into one dependency report.
    将对象与文件集合整理为统一的依赖报告。
    """
    if not isinstance(objects, (list, tuple)) and not isinstance(objects, Mapping):
        raise DependencyInputError(
            f"objects must be a list or mapping, got {type(objects).__name__}")
    if not isinstance(files, (list, tuple)) and not isinstance(files, Mapping):
        raise DependencyInputError(
            f"files must be a list or mapping, got {type(files).__name__}")

    records: dict[str, Any] = {}
    if isinstance(objects, Mapping):
        for key, value in objects.items():
            if isinstance(value, Mapping):
                record = dict(value)
            else:
                record = {"contentDigest": value}
            record.setdefault("objectId", str(key))
            records[str(key)] = record
    else:
        for index, item in enumerate(objects):
            if not isinstance(item, Mapping):
                raise DependencyInputError(f"objects[{index}] must be a mapping")
            record = dict(item)
            object_id = record.get("objectId") or record.get("id") or str(index)
            record.setdefault("objectId", str(object_id))
            records[str(object_id)] = record

    file_digests: dict[str, Any] = {}
    if isinstance(files, Mapping):
        for key, value in files.items():
            if isinstance(value, Mapping):
                digest = value.get("digest") or value.get("contentDigest")
                file_digests[str(key)] = digest if digest is not None else value
            else:
                file_digests[str(key)] = value
    else:
        for index, item in enumerate(files):
            if not isinstance(item, Mapping):
                raise DependencyInputError(f"files[{index}] must be a mapping")
            file_id = item.get("fileId") or item.get("path") or item.get("relativePath") or str(index)
            digest = item.get("digest") or item.get("contentDigest")
            file_digests[str(file_id)] = digest if digest is not None else item

    return {"records": records, "fileDigests": file_digests}


def file_digest_vs_object_digest(report: Any = None, files: Any = None, **kwargs: Any) -> dict[str, Any]:
    """Report file and object digests separately, with changes when a baseline is supplied.
    分别列出文件与对象摘要。提供基准版本后，报告会列出两类摘要的变化。
    """
    # Keep the declared argument order because either collection may contain records.
    # 两组输入都可能包含记录，因此按约定顺序读取对象和文件。
    objects = kwargs.pop("objects", None)
    if objects is None and files is not None:
        objects = report
        report = None
    if objects is not None:
        report = _coerce_digest_report(objects, files)

    if not isinstance(report, Mapping):
        raise DependencyInputError(f"report must be a mapping, got {type(report).__name__}")
    previous_raw = report.get("previous", report.get("before"))
    current_raw = report.get("current", report.get("after"))
    mode = "comparison" if current_raw is not None else "single"
    if mode == "single":
        previous_raw, current_raw = {"records": {}, "fileDigests": {}}, report
    if not isinstance(current_raw, Mapping):
        raise DependencyInputError("current report must be a mapping")
    previous_raw = previous_raw if isinstance(previous_raw, Mapping) else {}

    previous_records, _ = _records_of(previous_raw)
    current_records, _ = _records_of(current_raw)
    previous_files = previous_raw.get("fileDigests") or {}
    current_files = current_raw.get("fileDigests") or {}
    if not isinstance(previous_files, Mapping) or not isinstance(current_files, Mapping):
        raise DependencyInputError("fileDigests must be a mapping")

    def _digest_of(records: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
        return {key: _text(value.get("contentDigest")) for key, value in records.items()}

    file_change = _digest_change(
        {_text(k): _text(v) for k, v in previous_files.items()},
        {_text(k): _text(v) for k, v in current_files.items()},
    )
    object_change = _digest_change(_digest_of(previous_records), _digest_of(current_records))

    changed_objects = set(object_change["changed"]) | set(object_change["added"]) | set(object_change["removed"])
    current_object_digests = _digest_of(current_records)
    current_file_digests = {_text(k): _text(v) for k, v in current_files.items()}
    return {
        "schema": DIGEST_COMPARISON_SCHEMA,
        "mode": mode,
        "ruleVersion": {
            "previous": previous_raw.get("ruleVersion"),
            "current": current_raw.get("ruleVersion"),
        },
        "separateAccounting": True,
        # Give changes their own keys so the current digest tables remain directly countable.
        # 当前摘要表和变化明细分开保存，调用方可直接统计表中条目。
        "fileDigests": current_file_digests,
        "objectDigests": current_object_digests,
        "fileChanges": file_change,
        "objectChanges": object_change,
        "counts": {
            "files": len(current_file_digests),
            "objects": len(current_object_digests),
        },
        "recordsUnchangedButFileChanged": (
            file_change["changed"] if (file_change["changed"] and not changed_objects) else []
        ),
        "recordsChangedButFileUnchanged": (
            object_change["changed"] if (object_change["changed"] and not file_change["changed"]) else []
        ),
        "note": (
            "《开发文档》9.1：记录文件变化与业务对象变化分开统计。"
            "fileDigests 仅表示被读取记录的文件的摘要，不进入业务对象依赖。"
        ),
    }


def _deep_normalise(value: Any, _depth: int = 0, _key: str | None = None) -> Any:
    """Normalize set-like fields and mapping keys while preserving ordered route steps.
    统一集合字段与映射键的顺序，保留路线步骤顺序。
    """
    if _depth > MAX_NORMALISE_DEPTH:
        raise DependencyInputError(
            f"comparison input nesting exceeds MAX_NORMALISE_DEPTH={MAX_NORMALISE_DEPTH}"
        )
    if isinstance(value, Mapping):
        flat = _lookup(value)
        return {
            key: _deep_normalise(flat[key], _depth + 1, key)
            for key in sorted(flat)
        }
    if isinstance(value, (set, frozenset)):
        return sorted((_deep_normalise(item, _depth + 1, _key) for item in value), key=_stable_sort_key)
    if isinstance(value, (list, tuple)):
        items = [_deep_normalise(item, _depth + 1, _key) for item in value]
        if _key is not None and _token(_key) in SET_LIKE_FIELD_TOKENS:
            return sorted(
                {_stable_sort_key(item): item for item in items}.values(),
                key=_stable_sort_key,
            )
        return items
    return value


def _jsonable(value: Any, _depth: int = 0) -> Any:
    """Make mismatched values readable in a difference report.
    将不匹配的值转换成便于查看的形式。
    """
    if _depth > MAX_NORMALISE_DEPTH:
        return "<depth-limit>"
    if isinstance(value, Mapping):
        return {_text(key): _jsonable(value[key], _depth + 1) for key in value}
    if isinstance(value, (list, tuple)):
        return [_jsonable(item, _depth + 1) for item in value]
    if isinstance(value, (set, frozenset)):
        return sorted((_jsonable(item, _depth + 1) for item in value), key=_stable_sort_key)
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return _text(value)


def _count_summary(value: Any) -> dict[str, int]:
    if not isinstance(value, Mapping):
        return {}
    summary: dict[str, int] = {}
    for key in sorted((_text(key) for key in value)):
        item = value.get(key)
        if isinstance(item, (list, tuple, set, frozenset, Mapping)):
            summary[key] = len(item)
    return summary


def _structural_differences(left: Any, right: Any) -> tuple[list[dict[str, Any]], bool, int]:
    """Compare structures iteratively and bound the number of reported paths.
    逐层比较结构，限制报告中的差异路径数量。
    """
    differences: list[dict[str, Any]] = []
    truncated = False
    visited = 0
    stack: list[tuple[str, Any, Any]] = [("$", left, right)]
    while stack:
        if len(differences) >= MAX_DIFFERENCES or visited > MAX_COMPARISON_NODES:
            truncated = True
            break
        path, lhs, rhs = stack.pop()
        visited += 1
        if isinstance(lhs, Mapping) and isinstance(rhs, Mapping):
            for key in sorted(set(lhs) | set(rhs), reverse=True):
                if key not in lhs or key not in rhs:
                    differences.append(
                        {
                            "path": f"{path}.{key}",
                            "kind": "missing_in_incremental" if key not in lhs else "missing_in_full",
                            "incremental": _jsonable(lhs.get(key)),
                            "full": _jsonable(rhs.get(key)),
                        }
                    )
                else:
                    stack.append((f"{path}.{key}", lhs[key], rhs[key]))
            continue
        if isinstance(lhs, list) and isinstance(rhs, list):
            if len(lhs) != len(rhs):
                differences.append(
                    {
                        "path": path,
                        "kind": "length_mismatch",
                        "incremental": len(lhs),
                        "full": len(rhs),
                    }
                )
            for index in range(min(len(lhs), len(rhs)) - 1, -1, -1):
                stack.append((f"{path}[{index}]", lhs[index], rhs[index]))
            continue
        if type(lhs) is not type(rhs) or lhs != rhs:
            differences.append(
                {
                    "path": path,
                    "kind": "value_mismatch",
                    "incremental": _jsonable(lhs),
                    "full": _jsonable(rhs),
                }
            )
    return differences[:MAX_DIFFERENCES], truncated, visited


def compare_incremental_vs_full(
    incremental_result: Any,
    full_result: Any,
    *,
    normalise: Callable[[Any], Any] | None = None,
) -> dict[str, Any]:
    """Compare normalized results field by field. Matching counts alone can hide reordered steps and changed file digests.
    逐字段对比增量构建与全量构建的规范化结果。即使数量相同，也可以识别步骤换序和文件摘要变化。
    """
    normaliser = normalise or _deep_normalise
    incremental_normalised = normaliser(incremental_result)
    full_normalised = normaliser(full_result)

    differences, truncated, visited = _structural_differences(incremental_normalised, full_normalised)
    equivalent = not differences

    count_incremental = _count_summary(incremental_normalised)
    count_full = _count_summary(full_normalised)
    return {
        "schema": INCREMENTAL_COMPARISON_SCHEMA,
        "equivalent": equivalent,
        "differences": differences,
        "differencesTruncated": truncated,
        "differenceCount": len(differences),
        "countsOnly": False,
        "comparisonMode": "canonical_structural",
        "countComparison": {
            "incremental": count_incremental,
            "full": count_full,
            "countsMatch": count_incremental == count_full,
            "note": (
                "数量一致不代表结果一致；equivalent 只由规范化业务结果的结构比较决定。"
            ),
        },
        "normalisedDigest": {
            "incremental": record_digest(incremental_normalised),
            "full": record_digest(full_normalised),
        },
        "comparedNodes": visited,
        "reason": None if equivalent else "normalised business results differ",
    }


# Accept both serialized field names and their Python aliases.
# 兼容序列化字段名及其在 Python 中的别名。
_CACHE_KEY_ALIASES: dict[str, tuple[str, ...]] = {
    "snapshot_id": ("snapshot_id", "snapshotId"),
    "rules_version": ("rules_version", "rulesVersion"),
    "activation_sequence": ("activation_sequence", "activationSequence"),
    "origin": ("origin", "origin_node_id", "originNodeId"),
    "resolved_target": ("resolved_target", "resolvedTarget", "target"),
    "facts": ("facts",),
    "phases": ("phases",),
    "known_entity_ids": ("known_entity_ids", "knownEntityIds"),
    "activated_grace_ids": ("activated_grace_ids", "activatedGraceIds"),
    "preference_id": ("preference_id", "preferenceId"),
    "simulated": ("simulated", "simulate_all_graces", "simulateAllGraces"),
}


def _pick_cache_key_inputs(args: tuple[Any, ...], kwargs: dict[str, Any]) -> dict[str, Any]:
    """Convert positional and named arguments to canonical cache fields.
    将位置参数和具名参数转换成统一的缓存字段。
    """
    merged: dict[str, Any] = {}
    if args:
        first = args[0]
        if isinstance(first, Mapping):
            merged.update(first)
        else:
            raise DependencyInputError(
                "route_cache_key: first positional argument must be a mapping of "
                f"cache-key fields, got {type(first).__name__}")
        if len(args) > 1:
            if len(args) > 2:
                raise DependencyInputError(
                    "route_cache_key: at most 2 positional arguments are accepted")
            # The second argument overrides the value in the mapping.
            # 第二个位置参数优先于映射中的同名值。
            merged["rules_version"] = args[1]
    elif kwargs and not any(
        name in kwargs for aliases in _CACHE_KEY_ALIASES.values() for name in aliases
    ):
        raise DependencyInputError("route_cache_key: no cache-key fields were supplied")
    merged.update(kwargs)

    resolved: dict[str, Any] = {}
    for canonical, aliases in _CACHE_KEY_ALIASES.items():
        found = [merged[name] for name in aliases if name in merged]
        if not found:
            raise DependencyInputError(
                f"route_cache_key: missing required field {canonical!r} "
                f"(accepted spellings: {', '.join(aliases)})")
        # Prefer the canonical spelling when several aliases coexist.
        # 同一字段有多种写法时优先使用标准名称。
        for name in aliases:
            if name in merged:
                resolved[canonical] = merged[name]
                break
    return resolved


def route_cache_key(*args: Any, **kwargs: Any) -> str:
    """Bind the route result to its version, resolved target and player state. Keep simulations separate from ordinary requests.
    路线结果按版本、具体目标和玩家状态区分。模拟请求与普通请求分别缓存。
    """
    fields = _pick_cache_key_inputs(args, kwargs)
    payload = {
        "snapshotId": _text(fields["snapshot_id"]),
        "rulesVersion": _text(fields["rules_version"]),
        "activationSequence": fields["activation_sequence"],
        "origin": _text(fields["origin"]),
        "resolvedTarget": _normalise_target(fields["resolved_target"]),
        "facts": _normalise_mapping(fields["facts"]),
        "phases": _normalise_mapping(fields["phases"]),
        "knownEntityIds": _normalise_id_collection(fields["known_entity_ids"]),
        "activatedGraceIds": _normalise_id_collection(fields["activated_grace_ids"]),
        "preferenceId": _text(fields["preference_id"]),
        "simulated": bool(fields["simulated"]),
    }
    return "route-cache-" + record_digest(payload)


__all__ = [
    "BUILD_DEPENDENCY_CYCLE",
    "BuildDependencyCycleError",
    "DEPENDENCY_IMPACT_SCHEMA",
    "DIGEST_COMPARISON_SCHEMA",
    "DependencyInputError",
    "FALLBACK_RULE_ID",
    "INCREMENTAL_COMPARISON_SCHEMA",
    "RECORD_DEPENDENCIES_SCHEMA",
    "build_order",
    "build_record_dependencies",
    "compare_incremental_vs_full",
    "dependency_record",
    "file_digest_vs_object_digest",
    "file_level_impact_baseline",
    "impacted_objects",
    "load_impact_rules",
    "route_cache_key",
]
