#!/usr/bin/env python3
"""Record-level dependencies, impact scoping, build ordering and cache keys.

Domain E of the "backend formal routing and data add/remove maintenance"
programme.  The defect this module exists to remove is the recorded one:

  《开发文档》3.3-1 —— "候选目录、共享道路、中央来源清单和审核文件**以整份内容摘要
  进入公共依赖**；公共依赖变化会使**全部**路线进入受影响集合。"

So dependencies are held **per business object** (:func:`build_record_dependencies`)
and the impact set is computed through the **reverse dependency graph restricted by
the declarative matrix in** `data/maintenance/impact-rules.json`
(:func:`impacted_objects`).  File-level content digests are kept in a separate
bucket (`fileDigests`) and are never mixed into business-object digests — 9.1:
"记录文件变化与业务对象变化分开统计".

Two graphs that must never be confused (9.1):

* the **build dependency graph** — a DAG over maintenance/generation units, used for
  execution order (:func:`build_order`).  A true cycle here is an error
  (``build_dependency_cycle``).
* the **game road graph** — a directed graph that *legitimately contains cycles*.
  It is not consulted by :func:`build_order`, so ``A -> B -> A`` road edges can never
  be misreported as a build cycle.

Import direction (IMPLEMENTATION-CONTRACT §1 / §6.4): standard library plus
``scripts/acquisition_execution.py`` only.  No ``routing.*``, no ``server.py``,
no ``research-*``.
"""
from __future__ import annotations

import heapq
import json
from collections import deque
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence

from scripts import acquisition_execution as ax

# ---------------------------------------------------------------------------
# Schemas and frozen constants
# ---------------------------------------------------------------------------

RECORD_DEPENDENCIES_SCHEMA = "record-dependencies@1"
DEPENDENCY_IMPACT_SCHEMA = "dependency-impact@1"
DIGEST_COMPARISON_SCHEMA = "dependency-digest-comparison@1"
INCREMENTAL_COMPARISON_SCHEMA = "incremental-vs-full-comparison@1"


#: Error code raised when the *build* dependency graph contains a real cycle.
BUILD_DEPENDENCY_CYCLE = "build_dependency_cycle"

#: `reasons[o].via` is a diagnosis aid, not a proof obligation: paths are capped so
#: a pathological chain cannot make the impact report unbounded.
MAX_VIA = 16
#: Bound on the number of structural differences reported by the T27 comparator.
MAX_DIFFERENCES = 500
#: Bound on nodes visited by the comparator (defensive; inputs are trusted but large).
MAX_COMPARISON_NODES = 200_000
#: Bounded recursion depth for the metadata normalisers (fail closed, never exhaust the stack).
MAX_NORMALISE_DEPTH = 64

#: Fields whose list order carries no business meaning: sorted and de-duplicated by the
#: default comparison normaliser (9.4: "对象和集合先规范化，不依赖字段顺序").
#: Deliberately *not* included: `nodes`, `edges`, `steps`, `path`, … — for a route the step
#: order is business meaning, so reordering them must stay a real difference.
SET_LIKE_FIELD_KEYS: tuple[str, ...] = (
    "aliases", "requires", "conditionRefs", "conditions", "bindingIds", "provenanceRefs",
    "activatedGraceIds", "knownEntityIds", "graceIds", "sourceIds", "sourceFiles",
    "sourceFileIds", "evidenceRefs", "objectIds", "recordIds", "directDeps", "reverseDeps",
    "fieldClasses", "recordTypes", "impactedObjects", "unaffectedObjects", "retiredEndpoints",
    "tags", "labels", "ids", "gaps", "warnings",
)

GLOBAL_SCOPE = "global"
RECORD_SCOPE = "record"

#: Conservative fallback used when a change matches no declarative rule.  It never
#: shrinks the reverse closure, because an unrecognised change cannot be proven safe
#: to shrink (9.2 last row: 不得为提高缓存命中率跳过检查).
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
    """Raised by :func:`build_order` for a real cycle in the *build* dependency graph."""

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
    """Raised for structurally unusable dependency input (never silently repaired)."""


# ---------------------------------------------------------------------------
# Small deterministic helpers
# ---------------------------------------------------------------------------

def _text(value: Any) -> str:
    return value if isinstance(value, str) else ("" if value is None else str(value))


def _token(value: Any) -> str:
    """Normalise a field-class token so `displayName` == `display_name` == `displayname`."""
    return "".join(ch for ch in _text(value).lower() if ch.isalnum())


#: Token form of :data:`SET_LIKE_FIELD_KEYS` (defined here because it needs :func:`_token`).
SET_LIKE_FIELD_TOKENS: frozenset[str] = frozenset(_token(key) for key in SET_LIKE_FIELD_KEYS)


def _sorted_unique(values: Iterable[Any]) -> list[str]:
    return sorted({_text(item) for item in values if _text(item)})


def _normalise_json(value: Any, _depth: int = 0) -> Any:
    """Deep, order-independent normalisation (keys sorted; sets -> sorted lists).

    Never leaves a Python `set` behind, so the result is always JSON-serialisable and
    therefore hashable by :func:`acquisition_execution.canonical`.  Recursion is
    explicitly bounded (:data:`MAX_NORMALISE_DEPTH`) and fails closed with
    :class:`DependencyInputError` rather than exhausting the interpreter stack.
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
    """Total, type-safe ordering key for mixed collections (avoids TypeError on mixed types)."""
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
    except (TypeError, ValueError):  # pragma: no cover - default=str keeps this reachable only for exotic types
        return repr(value)


def _lookup(mapping: Mapping[Any, Any]) -> dict[str, Any]:
    """String-keyed view of a mapping, so non-string keys are still addressable."""
    return {_text(key): mapping[key] for key in mapping}


def _normalise_target(value: Any, _depth: int = 0) -> Any:
    """`resolved_target` keeps mapping/sequence shape but treats binding sets as sets."""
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
    """`None` means "unknown collection" and must stay distinct from `[]` (= confirmed empty)."""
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
    """Accept either a `record-dependencies@1` report or a plain `{objectId: record}` map.

    Record types come from the report's additive ``recordTypes`` side table, or from an
    optional ``recordType`` key on an individual record.  The frozen
    :func:`dependency_record` shape deliberately has **no** ``recordType``; a caller that
    builds records by hand and wants rule gating must therefore either pass the
    ``record-dependencies@1`` report produced by :func:`build_record_dependencies` or add
    ``recordType`` itself.  When the type is unknown, rule gating is skipped for that object
    and the full reverse closure is rechecked — conservative, never silently narrower.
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
    """Union of declared `reverseDeps` and reverse edges derived from `directDeps`."""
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


# ---------------------------------------------------------------------------
# 1. Record-level dependency records
# ---------------------------------------------------------------------------

def dependency_record(
    *,
    object_id: str,
    field_classes: Iterable[str],
    content_digest: str,
    rule_version: str,
    direct_deps: Iterable[str] = (),
    reverse_deps: Iterable[str] = (),
) -> dict[str, Any]:
    """One record-level dependency entry (契约 §6.4, frozen shape).

    ``direct_deps`` are the objects this object *reads* (its prerequisites);
    ``reverse_deps`` are the objects that *read this object*.  Both are sorted and
    de-duplicated so the record is byte-identical for equivalent input.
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
    """Build record-level dependencies for a batch of business objects.

    ``objects``: iterable of ``{"objectId", "recordType", "fields": {...}, "directDeps": [...]}``.
    A **dependency-source bundle** may be passed instead — a mapping with ``records`` (the
    object list) plus optional ``files`` (``[{"fileId","relativePath"/"path","digest"}]``)
    and ``ruleVersion``.  That is the shape the maintenance tooling already produces, and
    ``rule_version`` may then be omitted because the bundle carries it.

    Optional per-object extras that are honoured, never invented:

    * ``fieldClasses``  — explicit field *categories* (defaults to the sorted keys of ``fields``);
    * ``reverseDeps``   — explicitly declared dependents (merged with the derived reverse index);
    * ``contentDigest`` — a pre-computed object digest (the tool's own digest is authoritative);
    * ``fileDigests``   — file-level digests this object was derived from;
    * ``sourcePath`` / ``textPointer`` — a pointer resolved through ``text_reader``.

    ``text_reader(pointer) -> str | None`` reads the *file* text referenced by an object.
    Its digest lands in ``fileDigests`` — **separate** from business-object digests (9.1).

    A game **road graph** may be carried on an object (``roadGraph`` / ``roadEdges``); it is
    hashed into that object's own content digest but is **never** turned into a build
    dependency edge, so road cycles cannot pollute :func:`build_order`.

    A ``directDeps`` entry with no dependency record is **reported** (``missingDependencyIds``),
    never silently dropped: 9.2's last row forbids shrinking a check to improve the cache hit
    rate, and an unregistered prerequisite is exactly a case where silence would be unsafe.

    Returns ``{"schema","ruleVersion","records","fileDigests","recordTypes","counts","warnings"}``.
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

        # A road graph, if present, is content of this object only.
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
        content_digest = _text(declared_digest) if _text(declared_digest) else ax.canonical(content_source)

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
                    file_digests[pointer] = ax.canonical({"pointer": pointer, "text": _text(text)})

        staged[object_id] = {
            "objectId": object_id,
            "recordType": record_type,
            "fieldClasses": field_classes,
            "contentDigest": content_digest,
            "directDeps": _sorted_unique(raw.get("directDeps") or ()),
            "declaredReverseDeps": _sorted_unique(raw.get("reverseDeps") or ()),
        }
        observed_types[object_id] = record_type

    # Derive the reverse index from the union of all direct dependencies.
    derived_reverse: dict[str, set[str]] = {object_id: set() for object_id in staged}
    for object_id in sorted(staged):
        for dependency in staged[object_id]["directDeps"]:
            derived_reverse.setdefault(dependency, set()).add(object_id)

    # A declared prerequisite with no dependency record is a gap in the graph, not a
    # licence to shrink the check (9.2 last row).  Report it loudly and name the referrers.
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

    # File-level digests: declared by the bundle, then overridden by anything the objects
    # themselves declared.  Never merged into the object digests above (9.1).
    for name in declared_file_digests:
        file_digests.setdefault(name, declared_file_digests[name])

    return {
        "schema": RECORD_DEPENDENCIES_SCHEMA,
        "ruleVersion": _text(rule_version),
        "records": records,
        # 9.1: file-level digests are accounted separately from business objects.
        "fileDigests": {key: file_digests[key] for key in sorted(file_digests)},
        # Side table: the frozen `dependency_record` shape has no recordType, and impact
        # gating needs it.  Extra keys are additive; every frozen key is present above.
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
        payload = ax.read_json(Path(source))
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
    """Normalise any accepted ``impact_rules`` argument into a list of rule mappings."""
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
    """Deterministic change list; `changedFields` falls back to the record's fieldClasses.

    Returns ``(changes, warnings, global_declared)``.  ``global_declared`` is ``True`` when a
    change declares ``scope="global"``.  Such a change need not name one object — a whole
    rule-table change (``{"kind":"rule_version_change","scope":"global"}``) has no single
    ``objectId`` — so it is recorded here rather than dropped for lacking one.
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
                # A global rule change is not scoped to one object; the caller has told us
                # everything needed.  Not a gap, so no warning.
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
    """Deterministic rule match for one change (see impact-rules.json `notes`).

    A rule matches when:

    * it demands an explicit declaration (``requiresChangeKind`` — the global row) and the
      change declares that ``changeKind``; or
    * the change's ``changeKind`` equals the rule's ``changeKind``; or
    * the rule is not type-scoped (``recordTypes`` contains ``"*"``) or the object's
      ``recordType`` is listed, **and** the rule is not field-scoped or one of its
      ``changedFields`` tokens matches one of the change's field classes.

    Conservative by construction: an object whose record type is unknown and is not covered
    by ``"*"`` falls through to :data:`_FALLBACK_RULE`, which never shrinks the reverse
    closure.  Guessing a narrower rule here would be "improving the cache hit rate by
    skipping checks", which 9.2 forbids.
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
            # The global row must be *declared*, never inferred, or it would swallow every change.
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
                continue  # a field-scoped rule cannot be proven to apply without field categories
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
        return  # first writer wins; iteration order is deterministic, so this is stable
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
    """Compute the affected set from the record-level dependency graph (9.2 matrix).

    ``changes``: ``[{"objectId","recordType","changedFields":[<字段类别>]}, ...]``.
    An optional ``changeKind`` on a change selects a matrix row explicitly; without it the
    row is matched by record type plus field class.

    This is **record-level, not file-level**: a change to one object only pulls in the
    objects that actually reach it through ``directDeps``/``reverseDeps`` and that the
    matched rule allows to be rechecked.  A ``scope: "global"`` rule keeps the documented
    full-impact escape hatch and is counted truthfully (``checksSkipped`` stays ``0``).

    A change may declare globality either by naming the matrix row
    (``changeKind="global_condition_rule_change"``) or by carrying ``scope="global"`` /
    ``{"kind":"rule_version_change","scope":"global"}"``.  Either way it is **declared**, not
    inferred, so the global row can never swallow the record-scoped rows.

    An empty dependency set cannot answer "nothing is affected" (T26 ③): if the caller has
    no usable records, the result is reported as unresolved rather than as an empty impact set.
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
        # Declared whole-scope change: no dependency records are needed to answer, but the
        # answer must still be "everything", never "nothing" (9.2 last row).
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

    # ---- global-scope rules: full impact, truthfully counted, nothing skipped --------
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

    # An empty dependency graph cannot answer "nothing else is affected": with no records at
    # all there is no way to prove the changed objects have no dependents, so the input is
    # rejected as unusable rather than answered with the changed objects alone (T26 ③).
    # §9.2: 无法安全缩小时按全量处理，不得为提高缓存命中率跳过检查 —— an empty input is the
    # least safe case, not a free pass.
    #
    # The test is `not records`, deliberately NOT `not universe`: `universe` always contains
    # the directly changed ids, so `not universe` is only reachable when no change carries an
    # id at all.  Testing `universe` left this guard dead for the case that actually matters —
    # a caller passing `{}` alongside a real change would have been answered with a 1-element
    # set that silently omitted every dependent (e.g. a route-edge change returning just the
    # edge, dropping graph_index/bindings/plan caches).
    if not records and (normalised_changes or global_declared):
        raise DependencyInputError(
            "impacted_objects: no usable dependency records for the supplied changes; "
            "refusing to report a partial impact set (§9.2: 无法安全缩小时按全量处理，"
            "不得为提高缓存命中率跳过检查). Supply the record-dependencies@1 report built "
            "by build_record_dependencies."
        )

    # A changed object with no dependency record is legitimate for a newly added object (no
    # prior dependents exist), so it is reported rather than rejected.  It is still surfaced,
    # because "the change refers to something the graph does not know" must never be silent.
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
        # --- additive diagnostics (frozen keys above are unchanged) -------------------
        "impactedCount": len(impacted),
        "transitivelyImpacted": sorted(impacted - set(directly_changed)),
        "matchedRules": {key: matched_rules[key] for key in sorted(matched_rules)},
        "ruleIdsByObject": {key: sorted(rule_ids_by_object[key]) for key in sorted(rule_ids_by_object)},
        "globalScope": bool(global_rule_ids),
        "globalRuleIds": sorted(set(global_rule_ids)),
        # 9.2 last row: a global rule change must not skip checks.
        "checksSkipped": 0,
        "notRedone": sorted(not_redone),
        "notRedoneByRule": {key: not_redone[key] for key in sorted(not_redone)},
        "granularity": "record",
        # Unresolved dependency references are surfaced, never dressed up as "no work needed".
        "unresolved": False,
        # Changed objects the dependency graph does not know: legitimate for a brand-new
        # object, but reported so "changed something with no known dependents" is visible.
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
    """Reference implementation of the **pre-change (3.3-1) behaviour**, for comparison only.

    Whole-file content digests live in the public dependency set, so *any* change makes
    *every* object affected.  It exists so a test can print the two numbers side by side;
    it must never be used to decide real work.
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


# ---------------------------------------------------------------------------
# 2. Build order over the *build* dependency graph (9.1)
# ---------------------------------------------------------------------------

def build_order(dependencies: Any) -> list[str]:
    """Topological order of the **build** dependency graph (never the road graph).

    9.1: "构建依赖与游戏道路不是同一张图：道路允许环路；生成任务的先后依赖必须能确定
    执行顺序，不能把道路有环误判为构建循环。"  Only ``directDeps`` is consulted, so cyclic
    road edges carried alongside an object are irrelevant here.

    Deterministic (lexicographic tie-break) and iterative — no recursion, so a large
    graph cannot exhaust the stack.  A genuine cycle raises
    :class:`BuildDependencyCycleError` (``code == "build_dependency_cycle"``) instead of
    looping forever.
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
    """Iterative colour DFS that returns one concrete cycle for the error message."""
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


# ---------------------------------------------------------------------------
# 3. File digests vs business-object digests (9.1 / T27)
# ---------------------------------------------------------------------------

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
    """Build a ``record-dependencies@1``-shaped report from raw objects + files.

    The acceptance suite (T27 ③) passes the two collections directly --
    ``file_digest_vs_object_digest(objects, files)`` or
    ``file_digest_vs_object_digest(objects=..., files=...)`` -- because 9.1's
    requirement is that file-level and object-level digests are counted
    *separately*, not that the caller already assembled a full report.  This
    adapter keeps that call shape working while the report form stays the
    canonical internal representation.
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
    """Summarise **record-file changes** and **business-object changes** separately.

    Accepts either a single ``record-dependencies@1`` report (``mode="single"``) or a
    before/after pair — ``{"previous": <report>, "current": <report>}`` (also ``before``/
    ``after``) — in which case the two sides are compared independently and the report
    additionally exposes where they disagree:

    * ``recordsUnchangedButFileChanged`` — a file digest moved while no object digest did
      (exactly the coarse accounting 3.3-1 complained about, now visible);
    * ``recordsChangedButFileUnchanged`` — an object's own content moved with no file digest
      movement (declared-content change).

    The two buckets are never merged into one number.

    Call shapes accepted (T27 ③):
    - ``file_digest_vs_object_digest(report)``
    - ``file_digest_vs_object_digest(objects, files)``
    - ``file_digest_vs_object_digest(files, objects)``   (order detected by shape)
    - ``file_digest_vs_object_digest(objects=..., files=...)``
    """
    # -- adapter: raw (objects, files) pair -------------------------------
    # Positional order is the documented one: ``(objects, files)``.  Do NOT try
    # to guess a swap: two plain mappings are indistinguishable by shape, and a
    # "helpful" heuristic silently exchanged the two buckets, which is exactly
    # the file/object conflation 9.1 forbids.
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
    # Explicit typed maps for the CURRENT side: exactly one file-level map and
    # one object-level map, never merged into a single number (《开发文档》9.1).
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
        # NOTE: the two typed maps carry the plain names a consumer counts
        # (fileDigests / objectDigests).  Their change-analysis siblings below
        # therefore avoid the word "digest" in their own key names, so a
        # name-matching consumer cannot count the same collection twice.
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


# ---------------------------------------------------------------------------
# 4. Incremental vs clean full comparison (9.3 / T27)
# ---------------------------------------------------------------------------

def _deep_normalise(value: Any, _depth: int = 0, _key: str | None = None) -> Any:
    """Default comparison normalisation for :func:`compare_incremental_vs_full`.

    * mapping keys are sorted, so field insertion order never matters;
    * `set`/`frozenset` become sorted lists;
    * **set-like list fields are sorted and de-duplicated** (:data:`SET_LIKE_FIELD_KEYS`:
      ``aliases``, ``requires``, ``bindingIds``, ``conditionRefs``, …), because their order
      carries no meaning — 9.4 requires exactly this kind of normalisation;
    * **every other sequence keeps its order**, because for a route the step order *is*
      business meaning: reordering steps is a different result, not an equivalent one.

    Bounded (:data:`MAX_NORMALISE_DEPTH`) so a pathological document cannot exhaust the stack.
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
    """Best-effort JSON view for difference reporting; never raises."""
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
    """Bounded, deterministic structural diff (explicit stack, no recursion).

    Only the mismatch *path* and the two offending values are reported; every reported
    value goes through :func:`_jsonable` so the comparison report is always serialisable.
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
    """Compare the **normalised business result** of an incremental and a clean full build.

    9.3 / T27: "比较器不能只比数量".  The comparison is structural over the normalised
    documents, so two results that carry the same counts but different content are
    reported as unequal (``equivalent: False``) while ``countComparison.countsMatch``
    stays ``True`` — which is precisely the failure mode a count-only comparator hides.

    Everything the two documents contain is compared, so a caller that passes both
    accounting levels — ``{"objects": {...}, "files": {...}}`` — gets **both** checked
    (T27 ③: object digests identical but file digests drifted must still be unequal).
    Neither bucket is privileged and neither is ignored.

    ``normalise`` is injectable (e.g. to strip timings/run ids).  The default is
    :func:`_deep_normalise`: mapping keys sorted and set-like fields
    (:data:`SET_LIKE_FIELD_KEYS`) sorted, while every other sequence keeps its order —
    because for a route the step order **is** business meaning.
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
        # Hard-coded False: this comparator never decides equivalence from counts alone.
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
            "incremental": ax.canonical(incremental_normalised),
            "full": ax.canonical(full_normalised),
        },
        "comparedNodes": visited,
        "reason": None if equivalent else "normalised business results differ",
    }


# ---------------------------------------------------------------------------
# 5. Player route result cache key (9.4)
# ---------------------------------------------------------------------------

# Accepted spellings for each logical cache-key input.  The field names in
# 《开发文档》7.2/9.4 are camelCase JSON; the Python callers and the acceptance
# suite each picked a different snake_case rendering.  Normalising here keeps a
# single canonical key instead of letting the caller's spelling change it.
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
    """Merge positional/keyword cache-key inputs into the canonical field names.

    Accepted shapes (all documented by the acceptance suite T26):
    - ``route_cache_key(**fields)``
    - ``route_cache_key(fields)``                      # one positional mapping
    - ``route_cache_key(fields, rules_version)``       # mapping + explicit rule version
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
            # Explicit second positional wins over the mapping's own value.
            merged["rules_version"] = args[1]
    elif kwargs and not any(
        name in kwargs for aliases in _CACHE_KEY_ALIASES.values() for name in aliases
    ):
        # A bare single mapping passed by keyword is not an accepted shape.
        raise DependencyInputError("route_cache_key: no cache-key fields were supplied")
    merged.update(kwargs)

    resolved: dict[str, Any] = {}
    for canonical, aliases in _CACHE_KEY_ALIASES.items():
        found = [merged[name] for name in aliases if name in merged]
        if not found:
            raise DependencyInputError(
                f"route_cache_key: missing required field {canonical!r} "
                f"(accepted spellings: {', '.join(aliases)})")
        # Prefer the canonical spelling when several aliases are present so an
        # inconsistent caller cannot silently produce a different key.
        for name in aliases:
            if name in merged:
                resolved[canonical] = merged[name]
                break
    return resolved


def route_cache_key(*args: Any, **kwargs: Any) -> str:
    """Cache key for one **player route result** (《开发文档》9.4, class 3 of 3).

    9.4 red lines, reproduced because they constrain every use of this key:

    * **"在没有独立正确性证明前，禁止跨图版本复用路线结果"** —— therefore the *complete*
      runtime triple ``(snapshotId, rulesVersion, activationSequence)`` is part of the key.
      Data-identical re-activation still gets a new sequence, and a rules change with
      unchanged data must not collide either (T31).
    * **"无路结果同样受新增连接影响，不能长期保留。"** —— a negative (unreachable/unknown)
      result is keyed exactly like a positive one and expires with its version; it must not
      be retained as a durable fact.
    * New shortcuts, new bridges and lifted condition restrictions can invalidate an old
      optimum on roads that were not themselves edited, so the key is scoped to one graph
      version only — never shared across versions.

    Objects and collections are normalised first (keys sorted, id collections sorted and
    de-duplicated, ``set`` accepted) so the key does **not** depend on field insertion
    order or on the order a caller happened to pass a collection in.  ``knownEntityIds``
    keeps the 7.2 distinction: ``None`` (= unknown) is different from ``[]`` (= confirmed
    empty) and produces a different key.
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
    return "route-cache-" + ax.canonical(payload)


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
