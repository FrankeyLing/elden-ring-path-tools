#!/usr/bin/env python3
"""Build the atomic SQLite player-entity read model.

The legacy expanded index is an input compatibility source for derived player
presentation fields, while the normative entity and acquisition registries are
loaded and audited independently.  The server never reads the expanded index.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
import sys
from collections import Counter
from pathlib import Path
from typing import Any

ROOT = Path.cwd().resolve(strict=True)
from cartography.acquisition.identity import physical_instance_id, physical_instance_key  # noqa: E402
from cartography.acquisition.access import combine_player_formal_access  # noqa: E402
from data_maintenance.identity import legacy_endpoint_identity  # noqa: E402
from data_maintenance.routing_bridge import (  # noqa: E402
    endpoint_physical_key,
    formal_endpoint_index,
)
from player_entity_read_model import (  # noqa: E402
    NGRAM_WIDTH,
    SCHEMA,
    SCHEMA_SQL,
    json_text,
    normalize_search,
    player_aliases,
)

DATA = ROOT / "data" / "v1"


def _process_alive(pid: int, started_at: float | None = None) -> bool | None:
    if pid <= 0:
        return False
    if pid == os.getpid() or (hasattr(os, "getppid") and pid == os.getppid()):
        return True
    if sys.platform == "win32":
        import ctypes
        import ctypes.wintypes
        kernel32 = ctypes.windll.kernel32
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            err = kernel32.GetLastError()
            if err == 87:  # ERROR_INVALID_PARAMETER (process definitely does not exist)
                return False
            # ERROR_ACCESS_DENIED (5) or others: ambiguous / cannot verify without elevation -> unknown
            return None
        try:
            creation = ctypes.wintypes.FILETIME()
            exit_t = ctypes.wintypes.FILETIME()
            kernel_t = ctypes.wintypes.FILETIME()
            user_t = ctypes.wintypes.FILETIME()
            if not kernel32.GetProcessTimes(handle, ctypes.byref(creation), ctypes.byref(exit_t),
                                            ctypes.byref(kernel_t), ctypes.byref(user_t)):
                return None
            t_val = (creation.dwHighDateTime << 32) + creation.dwLowDateTime
            unix_ts = (t_val - 116444736000000000) / 10000000
            # If process was created after the file was modified, PID was recycled by a newer process
            if started_at is not None:
                if unix_ts > (started_at + 10.0):
                    return False
                if unix_ts < (started_at - 86400 * 7):
                    # Long-lived daemon created long before file; not the short-lived build process
                    return False
            has_exited = (exit_t.dwLowDateTime != 0 or exit_t.dwHighDateTime != 0)
            if has_exited:
                return False
            code = ctypes.wintypes.DWORD()
            if kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return code.value == STILL_ACTIVE
            return None
        finally:
            kernel32.CloseHandle(handle)
    proc_stat = Path(f"/proc/{pid}")
    if not proc_stat.exists():
        return False
    return True


def reclaim_stale_temp_builds(out: Path) -> list[str]:
    """Remove staged build files left behind by a build that was killed.

    The build writes to ``<out>.tmp-<pid>`` and renames it into place, cleaning
    the staging file in an ``except`` block.  A SIGTERM/SIGKILL (a capacity
    stop, an interrupted test, a killed shell) never reaches that handler, so the
    partially written ``.tmp-<pid>`` and its ``-journal`` were left on disk.  In
    this lane that accumulated roughly 1.8 GiB of dead staging files next to the
    live database.

    Only files that match this builder's own naming pattern AND whose owning pid
    is gone are removed, so a concurrent live build is never disturbed.  Returns
    the names removed so the caller can report them.
    """
    removed: list[str] = []
    parent = out.parent
    if not parent.is_dir():
        return removed
    for candidate in sorted(parent.glob(f"{out.name}.tmp-*")):
        stem = candidate.name
        # Accept "<out>.tmp-<pid>" and "<out>.tmp-<pid>-journal" only.
        tail = stem[len(f"{out.name}.tmp-"):]
        # Accept EXACTLY the two forms this builder creates: "<out>.tmp-<pid>" and
        # "<out>.tmp-<pid>-journal".  A looser "starts with a dead pid" test also matched
        # "<out>.tmp-<pid>-anything", which is not a file this builder ever writes and could belong to
        # something else - reclamation must stay inside the smallest possible blast radius.
        pid_text, separator, suffix = tail.partition("-")
        if not pid_text.isdigit() or (separator and suffix != "journal"):
            continue
        try:
            file_mtime = candidate.stat().st_mtime
        except OSError:
            continue
        alive = _process_alive(int(pid_text), started_at=file_mtime)
        if alive is not False:
            continue
        try:
            size = candidate.stat().st_size
            candidate.unlink()
        except OSError:
            continue
        removed.append(f"{candidate.name} ({size} bytes)")
    return removed


def stripped_relation(relation: dict[str, Any]) -> dict[str, Any]:
    value = dict(relation)
    value.pop("endpointInstances", None)
    return value


def map_id(endpoint: dict[str, Any]) -> str | None:
    value = str(endpoint.get("map") or "")
    for suffix in (".msb.dcx", "_msb_dcx"):
        if value.endswith(suffix):
            value = value[: -len(suffix)]
    return value or None


def canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def merge_relation_variants(rows: list[dict[str, Any]]) -> tuple[dict[str, Any], list[tuple[int, str, str, str]]]:
    """Merge duplicate registry rows without losing their distinct item facts.

    The acquisition registry historically used one relation id for a boss and
    emitted one row per reward.  The read model has a relation-id primary key,
    so the canonical row unions list-valued facts and keeps every original row
    in relation_variants for an auditable migration trail.
    """
    ordered = sorted(rows, key=canonical_json)
    merged = dict(ordered[0])
    for key in ("items", "endpointInstances", "evidence"):
        values: list[Any] = []
        seen: set[str] = set()
        for row in ordered:
            for value in row.get(key, []) or []:
                encoded = canonical_json(value)
                if encoded not in seen:
                    seen.add(encoded)
                    values.append(value)
        if values:
            merged[key] = sorted(values, key=canonical_json)
    variants = []
    for index, row in enumerate(ordered):
        encoded = canonical_json(row)
        variants.append((index, hashlib.sha256(encoded.encode("utf-8")).hexdigest(), encoded, "canonical" if index == 0 else "merged_duplicate"))
    return merged, variants


def build(
    out: Path,
    *,
    data: Path,
    legacy_index: Path | None = None,
    entity_registry: Path | None = None,
    acquisition_registry: Path | None = None,
) -> dict[str, int | str]:
    entities = data / "entities"
    inputs = {
        "entityRegistry": entity_registry or entities / "entity-registry.json",
        "acquisitionRegistry": acquisition_registry or entities / "acquisition-registry.json",
        "formalAccessBindings": entities / "formal-acquisition-access-bindings.json",
        "formalComposableRoutesV5": entities / "formal-composable-acquisition-routes-v5.json",
        "legacyIndex": legacy_index or entities / "player-entity-index.json",
        "graph": data / "graph-v1.json",
        "occurrenceEvidence": entities / "formal-occurrence-route-evidence.json",
    }
    review = data / "central-integration" / "adjudications.json"
    if review.is_file():
        inputs["adjudications"] = review
    # Hash the exact bytes parsed for each input, including route withdrawals.
    # 每份输入都按实际解析的字节计算摘要，撤回记录也纳入版本。
    input_hashes = {}

    def read(name: str) -> dict:
        raw = inputs[name].read_bytes()
        input_hashes[name] = hashlib.sha256(raw).hexdigest()
        return json.loads(raw)

    entity_payload = read("entityRegistry")
    acquisition_payload = read("acquisitionRegistry")
    formal_routes_payload = read("formalComposableRoutesV5")
    formal_routes_by_physical_key = formal_endpoint_index(formal_routes_payload)
    graph_payload = read("graph")
    formal_access_payload = combine_player_formal_access(
        read("formalAccessBindings"), formal_routes_payload, graph_payload,
        read("adjudications") if "adjudications" in inputs else {},
    )
    formal_route_evidence = read("occurrenceEvidence")
    legacy_payload = read("legacyIndex")
    invalid_entity_rows = [
        (index, "entity row must have a non-empty string id")
        for index, row in enumerate(entity_payload.get("entities", []))
        if not isinstance(row, dict) or not isinstance(row.get("id"), str) or not row.get("id")
    ]
    registry_entities = {
        row["id"]: row for row in entity_payload.get("entities", [])
        if isinstance(row, dict) and isinstance(row.get("id"), str)
    }
    legacy_entities = {
        row["id"]: row for row in legacy_payload.get("entities", [])
        if isinstance(row, dict) and isinstance(row.get("id"), str)
    }
    missing_registry_entities = sorted(set(registry_entities) - set(legacy_entities))
    for entity_id in missing_registry_entities:
        base = registry_entities[entity_id]
        legacy_entities[entity_id] = {
            **base,
            "aliases": base.get("aliases", []),
            "sources": [],
            "properties": base.get("properties", {}),
            "topology": {},
            "acquisitions": [],
            "reinforcementOutgoing": [],
            "reinforcementIncoming": [],
            "setMembership": [],
            "counts": {},
        }

    graph_edges_by_id = {
        str(edge.get("id")): edge
        for edge in graph_payload.get("edges", [])
        if edge.get("id")
    }
    formal_route_condition_ids = {}
    for route in formal_route_evidence.get("routes", []):
        formal_route_condition_ids[str(route.get("routeId"))] = sorted({
            str(condition_id)
            for edge_id in route.get("pathEdgeIds", [])
            for condition_id in (graph_edges_by_id.get(str(edge_id), {}).get("requires") or [])
        })

    formal_access_by_endpoint: dict[tuple[str, int], dict[str, set[str]]] = {}
    for binding in formal_access_payload.get("records", []):
        relation_id = binding.get("relationId")
        endpoint_index = binding.get("endpointIndex")
        route_node_id = binding.get("routeNodeId")
        if (
            not isinstance(relation_id, str)
            or not relation_id
            or not isinstance(endpoint_index, int)
            or endpoint_index < 0
            or not isinstance(route_node_id, str)
            or not route_node_id
        ):
            raise ValueError("formal acquisition access binding has an invalid endpoint key")
        by_node = formal_access_by_endpoint.setdefault((relation_id, endpoint_index), {})
        by_node.setdefault(route_node_id, set()).update(
            formal_route_condition_ids.get(str(binding.get("routeId")), [])
        )

    out.parent.mkdir(parents=True, exist_ok=True)
    # Reclaim staging files from earlier builds that were killed before their
    # cleanup handler could run.  Only this builder's own naming pattern with a
    # dead owning pid is touched, so a live concurrent build is never disturbed.
    reclaimed = reclaim_stale_temp_builds(out)
    if reclaimed:
        print(
            "reclaimed stale temporary read-model builds: " + ", ".join(reclaimed),
            file=sys.stderr,
        )
    temporary = out.with_name(f"{out.name}.tmp-{os.getpid()}")
    if temporary.exists():
        temporary.unlink()
    connection = sqlite3.connect(temporary)
    try:
        connection.executescript(SCHEMA_SQL)
        # The database is built off to the side and atomically renamed only
        # after commit.  DELETE journaling keeps an interrupted build from
        # accumulating a second, often larger, WAL copy of the snapshot.
        connection.execute("PRAGMA journal_mode=DELETE")
        connection.execute("PRAGMA synchronous=NORMAL")
        entity_rows = []
        term_rows = []
        alias_rows = []
        for entity_id in sorted(legacy_entities):
            row = legacy_entities[entity_id]
            entity_rows.append((
                entity_id,
                row.get("kind"),
                row.get("category"),
                json_text(row.get("name", {})),
                json_text(player_aliases(row.get("aliases", []))),
                json_text(row.get("sources", [])),
                json_text(row.get("properties", {})),
                json_text(row.get("topology", {})),
                json_text(row.get("counts", {})),
                json_text(row.get("reinforcementOutgoing", [])),
                json_text(row.get("reinforcementIncoming", [])),
                json_text(row.get("setMembership", [])),
                json_text(row.get("occurrences", [])),
                json_text(row.get("verificationStates", [])),
                json_text(row.get("acquisitionTargets", [])),
                json_text(row.get("members", [])),
                json_text(row.get("shopSales", [])),
                json_text({
                    "registry": registry_entities.get(entity_id),
                    "legacyIndex": legacy_payload.get("schema"),
                }),
                # Materialised so the default search can index it: 1 when
                # properties.technicalNode is truthy, else 0. Kept in lockstep with the
                # JSON it is derived from, in the same tuple, so they cannot diverge.
                1 if (row.get("properties") or {}).get("technicalNode") else 0,
            ))
            terms = {
                (normalize_search(entity_id), "id"),
                (normalize_search(row.get("kind")), "kind"),
                (normalize_search(row.get("category")), "category"),
            }
            for value in (row.get("name") or {}).values():
                terms.add((normalize_search(value), "name"))
            for alias in player_aliases(row.get("aliases", [])):
                alias_norm = normalize_search(alias)
                if alias_norm:
                    terms.add((alias_norm, "alias"))
                    alias_rows.append((alias_norm, entity_id, str(alias)))
            for value in (row.get("properties", {}).get("familySearchAliases") or []):
                terms.add((normalize_search(value), "family"))
            # ``terms`` is a set, so its iteration order depends on Python's
            # per-process hash seed.  Sorting before the insert keeps the
            # physical row order (and therefore the file bytes) identical
            # across rebuilds.  The logical content is unchanged: the set of
            # (entity_id, term, term_type) rows is exactly the same.
            term_rows.extend(
                (entity_id, term, term_type)
                for term, term_type in sorted(terms)
                if term
            )
        for alias, canonical_id in (legacy_payload.get("entityAliases") or {}).items():
            if canonical_id in legacy_entities and player_aliases([alias]) and normalize_search(alias):
                alias_rows.append((normalize_search(alias), canonical_id, str(alias)))
        connection.executemany(
            "INSERT INTO entities VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, "
            "?, ?, ?)",
            entity_rows,
        )
        connection.executemany("INSERT OR IGNORE INTO entity_terms VALUES (?, ?, ?)", term_rows)
        # Overlapping bigram postings so a substring search can seek an index
        # instead of scanning all 78187 term rows.  (ngram, entity_id) is the
        # primary key, so OR IGNORE de-duplicates terms that share a bigram.
        # Generated deterministically from the sorted term_rows.
        ngram_rows = []
        seen_ngrams: set[tuple[str, str]] = set()
        # Distinct single characters per entity, so a one-character query can use
        # an index instead of scanning every term row.  Note this is per ENTITY,
        # not per term: the posting (c, E) means "some term of E contains c",
        # which is exactly the one-character query predicate.
        char_rows = []
        seen_chars: set[tuple[str, str]] = set()
        for entity_id, term, _term_type in term_rows:
            for index in range(len(term) - NGRAM_WIDTH + 1):
                gram = term[index:index + NGRAM_WIDTH]
                if not gram:
                    continue
                key = (gram, entity_id)
                if key in seen_ngrams:
                    continue
                seen_ngrams.add(key)
                ngram_rows.append(key)
            # ``set(term)`` iteration order depends on Python's per-process hash seed, and
            # entity_terms_char1 is a ROWID table, so an unsorted walk stores the same rows in a
            # different physical order and changes the file bytes across rebuilds.  Sort it, exactly as
            # ``term_rows`` is already sorted above.  Logical content is unchanged: the set of
            # (character, entity_id) postings is identical.
            for character in sorted(set(term)):
                if not character:
                    continue
                key = (character, entity_id)
                if key in seen_chars:
                    continue
                seen_chars.add(key)
                char_rows.append(key)
        connection.executemany(
            "INSERT OR IGNORE INTO entity_terms_ngram2 VALUES (?, ?)", ngram_rows
        )
        connection.executemany(
            "INSERT OR IGNORE INTO entity_terms_char1 VALUES (?, ?)", char_rows
        )
        connection.executemany("INSERT OR IGNORE INTO entity_aliases VALUES (?, ?, ?)", alias_rows)

        invalid_relation_rows = [
            (index, "relation row must have a non-empty string id")
            for index, row in enumerate(acquisition_payload.get("relations", []))
            if not isinstance(row, dict) or not isinstance(row.get("id"), str) or not row.get("id")
        ]
        relations = [
            row for row in acquisition_payload.get("relations", [])
            if isinstance(row, dict) and isinstance(row.get("id"), str) and row.get("id")
        ]
        normative_relation_ids = {row["id"] for row in relations}
        # A small compatibility layer preserves source-only and historical
        # relations that intentionally are not promoted into the normative
        # acquisition registry.  They remain visibly audited as imported
        # compatibility facts; they are not allowed to replace registry rows.
        legacy_relation_rows: dict[str, list[dict[str, Any]]] = {}
        legacy_relation_overlays: dict[str, dict[str, Any]] = {}
        for legacy_entity_id, legacy_entity in legacy_entities.items():
            for legacy_relation in legacy_entity.get("acquisitions", []) or []:
                relation_id = legacy_relation.get("id") if isinstance(legacy_relation, dict) else None
                if not isinstance(relation_id, str) or relation_id in normative_relation_ids:
                    continue
                relation_copy = dict(legacy_relation)
                migrated_items = []
                for item in relation_copy.get("items", []) or []:
                    if not isinstance(item, dict):
                        continue
                    item_copy = dict(item)
                    if not item_copy.get("item"):
                        item_copy["item"] = legacy_entity_id
                    migrated_items.append(item_copy)
                relation_copy["items"] = migrated_items
                relation_copy["_migrationSource"] = "legacy-index-compatibility"
                legacy_relation_rows.setdefault(relation_id, []).append(relation_copy)
                legacy_relation_overlays[relation_id] = relation_copy
        for legacy_entity in legacy_entities.values():
            for legacy_relation in legacy_entity.get("acquisitions", []) or []:
                if isinstance(legacy_relation, dict) and isinstance(legacy_relation.get("id"), str):
                    legacy_relation_overlays.setdefault(legacy_relation["id"], legacy_relation)
        for relation_id, rows in sorted(legacy_relation_rows.items()):
            relations.extend(rows)
        relation_rows = []
        item_rows = []
        relation_entity_rows = []
        endpoint_rows = []
        physical_rows: dict[str, tuple] = {}
        topology_rows = []
        evidence_rows = []
        relation_variant_rows = []
        quarantine_rows = [
            ("entity-registry", str(index), "entity", reason, "malformed input row isolated")
            for index, reason in invalid_entity_rows
        ] + [
            ("acquisition-registry", str(index), "relation", reason, "malformed input row isolated")
            for index, reason in invalid_relation_rows
        ]
        grouped_relations: dict[str, list[dict[str, Any]]] = {}
        for relation in relations:
            grouped_relations.setdefault(relation["id"], []).append(relation)
        merged_relations = []
        for relation_id in sorted(grouped_relations):
            merged, variants = merge_relation_variants(grouped_relations[relation_id])
            overlay = legacy_relation_overlays.get(relation_id)
            if overlay is not None:
                # The normative registry owns acquisition identity and item
                # facts.  Older projection-only aggregate topology/status
                # fields are retained when the registry intentionally stores
                # those bindings at endpoint level.
                for key in (
                    "topologyBinding", "sourceGapStatus", "sourceCoverageGapId",
                    "acquisitionCondition",
                ):
                    if key not in merged and key in overlay:
                        merged[key] = overlay[key]
            merged_relations.append(merged)
            relation_variant_rows.extend(
                (relation_id, index, variant_hash, variant_json, merge_status)
                for index, variant_hash, variant_json, merge_status in variants
            )
        for relation in merged_relations:
            relation_id = relation["id"]
            formal_relation_conditions: dict[str, set[str]] = {}
            for (bound_relation_id, _endpoint_index), by_node in formal_access_by_endpoint.items():
                if bound_relation_id != relation_id:
                    continue
                for node_id, condition_ids in by_node.items():
                    formal_relation_conditions.setdefault(str(node_id), set()).update(condition_ids)
            if formal_relation_conditions:
                existing_relation_binding = relation.get("topologyBinding") or {}
                relation["topologyBinding"] = {
                    **existing_relation_binding,
                    "status": "routeable_anchor",
                    "routeNodeIds": sorted(
                        set(existing_relation_binding.get("routeNodeIds", []))
                        | set(formal_relation_conditions)
                    ),
                    "semanticNodeIds": sorted(
                        set(existing_relation_binding.get("semanticNodeIds", []))
                        | set(formal_relation_conditions)
                    ),
                    "reason": "正式 occurrence route access binding",
                }
                relation["topologyBinding"]["routeConditionIdsByNode"] = {
                    node_id: sorted(condition_ids)
                    for node_id, condition_ids in sorted(formal_relation_conditions.items())
                    if condition_ids
                }
            condition = relation.get("acquisitionCondition")
            relation_rows.append((
                relation_id,
                relation.get("method"),
                relation.get("from"),
                json_text(stripped_relation(relation)),
                json_text(condition) if condition is not None else None,
            ))
            seen_entities = set()
            for item_index, item in enumerate(relation.get("items", [])):
                entity_id = item.get("item") if isinstance(item, dict) else None
                if not isinstance(entity_id, str) or not entity_id:
                    continue
                item_rows.append((relation_id, entity_id, item_index, json_text(item)))
                if entity_id in legacy_entities and entity_id not in seen_entities:
                    relation_entity_rows.append((entity_id, relation_id, item_index))
                    seen_entities.add(entity_id)
            endpoint_records = relation.get("endpointInstances", [])
            identity_rows: list[tuple[str | None, str | None]] = []
            physical_keys: list[str | None] = []
            for endpoint in endpoint_records:
                if not isinstance(endpoint, dict):
                    identity_rows.append((None, None))
                    physical_keys.append(None)
                    continue
                try:
                    identity_rows.append(legacy_endpoint_identity(
                        dict(endpoint), {"id": relation_id},
                        source_revision="read-model-endpoint-identity-v1",
                    ))
                except (TypeError, ValueError, KeyError):
                    identity_rows.append((None, None))
                physical_keys.append(endpoint_physical_key(endpoint))
            identity_counts = Counter(
                endpoint_id for endpoint_id, _basis in identity_rows if endpoint_id
            )
            physical_key_counts = Counter(key for key in physical_keys if key)
            relation_entity_ids = {
                item.get("item")
                for item in relation.get("items", [])
                if isinstance(item, dict) and isinstance(item.get("item"), str)
            }
            for value in (relation.get("entityId"), relation.get("from")):
                if isinstance(value, str) and value:
                    relation_entity_ids.add(value)
            for endpoint_index, endpoint in enumerate(endpoint_records):
                if not isinstance(endpoint, dict):
                    quarantine_rows.append((
                        "acquisition-registry",
                        f"{relation_id}#endpoint-{endpoint_index}",
                        "endpoint",
                        "endpoint row must be an object",
                        "malformed endpoint isolated while relation remains usable",
                    ))
                    continue
                endpoint_value = dict(endpoint)
                endpoint_id, identity_basis = identity_rows[endpoint_index]
                physical_key = physical_keys[endpoint_index]
                if endpoint_id and identity_counts[endpoint_id] == 1:
                    endpoint_value["endpointId"] = endpoint_id
                    endpoint_value["endpointIdentityBasis"] = identity_basis
                    endpoint_value["endpointIdentityStatus"] = "registered"
                elif endpoint_id:
                    endpoint_value["endpointIdentityStatus"] = "ambiguous"
                else:
                    endpoint_value["endpointIdentityStatus"] = "unavailable"
                if physical_key:
                    endpoint_value["endpointPhysicalKey"] = physical_key
                    formal_binding = formal_routes_by_physical_key.get(
                        (relation_id, physical_key)
                    )
                    if (
                        physical_key_counts[physical_key] == 1
                        and formal_binding
                        and not formal_binding.get("ambiguous")
                        and bool(
                            relation_entity_ids
                            & set(formal_binding.get("entityIds", []))
                        )
                        and identity_counts.get(endpoint_id, 0) == 1
                    ):
                        endpoint_value["formalRouteId"] = formal_binding.get("routeId")
                        endpoint_value["plannableRouteNodeId"] = formal_binding.get(
                            "endpointNodeId"
                        )
                formal_route_conditions = formal_access_by_endpoint.get(
                    (relation_id, endpoint_index), {}
                )
                formal_route_nodes = sorted(formal_route_conditions)
                if formal_route_nodes:
                    existing_binding = endpoint_value.get("topologyBinding") or {}
                    route_conditions_by_node = {
                        str(node_id): set(values or [])
                        for node_id, values in (
                            existing_binding.get("routeConditionIdsByNode") or {}
                        ).items()
                    }
                    for node_id, values in formal_route_conditions.items():
                        route_conditions_by_node.setdefault(node_id, set()).update(values)
                    endpoint_value["topologyBinding"] = {
                        **existing_binding,
                        "status": "routeable_anchor",
                        "routeNodeIds": sorted(
                            set(existing_binding.get("routeNodeIds", []))
                            | set(formal_route_nodes)
                        ),
                        "semanticNodeIds": sorted(
                            set(existing_binding.get("semanticNodeIds", []))
                            | set(formal_route_nodes)
                        ),
                        "reason": "正式 occurrence route access binding",
                    }
                    if route_conditions_by_node:
                        endpoint_value["topologyBinding"]["routeConditionIdsByNode"] = {
                            node_id: sorted(values)
                            for node_id, values in sorted(route_conditions_by_node.items())
                            if values
                        }
                instance_id = physical_instance_id(endpoint)
                key_json = json_text(physical_instance_key(endpoint))
                position = endpoint_value.get("position")
                physical_rows.setdefault(instance_id, (
                    instance_id,
                    key_json,
                    json_text(endpoint_value),
                    map_id(endpoint_value),
                    json_text(position) if position is not None else None,
                ))
                endpoint_rows.append((relation_id, endpoint_index, instance_id, json_text(endpoint_value)))
                binding = endpoint_value.get("topologyBinding")
                if binding is not None:
                    topology_rows.append((relation_id, endpoint_index, json_text(binding)))
            for evidence_index, evidence in enumerate(relation.get("evidence", [])):
                evidence_rows.append((relation_id, evidence_index, json_text(evidence)))
        connection.executemany("INSERT INTO relations VALUES (?, ?, ?, ?, ?)", relation_rows)
        connection.executemany("INSERT INTO relation_variants VALUES (?, ?, ?, ?, ?)", relation_variant_rows)
        connection.executemany("INSERT INTO relation_items VALUES (?, ?, ?, ?)", item_rows)
        connection.executemany("INSERT OR IGNORE INTO entity_relations VALUES (?, ?, ?)", relation_entity_rows)
        connection.executemany("INSERT INTO physical_instances VALUES (?, ?, ?, ?, ?)", physical_rows.values())
        connection.executemany("INSERT INTO relation_endpoints VALUES (?, ?, ?, ?)", endpoint_rows)
        connection.executemany("INSERT INTO topology_bindings VALUES (?, ?, ?)", topology_rows)
        connection.executemany("INSERT INTO relation_evidence VALUES (?, ?, ?)", evidence_rows)

        snapshot_id = hashlib.sha256(json_text(input_hashes).encode("utf-8")).hexdigest()
        metadata = {
            "schema": SCHEMA,
            "snapshot_id": snapshot_id,
            "input_hashes": input_hashes,
            "entity_count": len(entity_rows),
            "registry_entity_count": len(registry_entities),
            "missing_registry_entity_count": len(missing_registry_entities),
            "relation_count": len(relation_rows),
            "relation_variant_count": len(relation_variant_rows),
            "duplicate_relation_count": sum(1 for values in grouped_relations.values() if len(values) > 1),
            "quarantine_count": len(quarantine_rows),
            "entity_relation_count": len(relation_entity_rows),
            "endpoint_count": len(endpoint_rows),
            "physical_instance_count": len(physical_rows),
            "read_model_source": "entity-registry + acquisition-registry + legacy presentation fields",
            "formal_access_binding_count": len(formal_access_payload.get("records", [])),
            # These are bounded quality/provenance summaries, not the legacy
            # expanded entity graph.  Keeping them in metadata lets the UI
            # retain its coverage denominator without reopening the old JSON.
            "quality_stats": legacy_payload.get("stats", {}),
            "quality_coverage_gaps": legacy_payload.get("coverageGaps", []),
            "quality_online_source_gaps": legacy_payload.get("onlineSourceGaps", []),
            "quality_verified_no_drop_facts": legacy_payload.get("verifiedNoDropFacts", []),
            "quality_verified_unused_map_lot_facts": legacy_payload.get("verifiedUnusedMapLotFacts", []),
            "quality_seller_unresolved_records": legacy_payload.get("sellerUnresolvedRecords", []),
            "quality_service_menu_records": legacy_payload.get("serviceMenuRecords", []),
            "quality_test_shop_row_records": legacy_payload.get("testShopRowRecords", []),
        }
        connection.executemany(
            "INSERT INTO metadata(key, value) VALUES (?, ?)",
            [(key, json_text(value) if isinstance(value, (dict, list)) else str(value)) for key, value in metadata.items()],
        )
        audit_rows = [
            ("entity-registry", entity_id, "entities", entity_id, "migrated", "normative entity identity")
            for entity_id in sorted(registry_entities)
        ]
        audit_rows.extend(
            (
                "acquisition-registry" if relation["id"] in normative_relation_ids else "legacy-index-compatibility",
                relation["id"],
                "relations",
                relation["id"],
                "migrated" if relation["id"] in normative_relation_ids else "compatibility_imported",
                "relation and endpoint split" if relation["id"] in normative_relation_ids else "legacy-only relation retained outside normative registry",
            )
            for relation in merged_relations
        )
        audit_rows.extend(
            (
                "acquisition-registry" if relation_id in normative_relation_ids else "legacy-index-compatibility",
                f"{relation_id}#variant-{index}",
                "relation_variants",
                f"{relation_id}#{index}",
                merge_status,
                "duplicate relation row preserved during canonical merge",
            )
            for relation_id, index, _hash, _json, merge_status in relation_variant_rows
        )
        connection.executemany("INSERT INTO migration_audit VALUES (?, ?, ?, ?, ?, ?)", audit_rows)
        connection.executemany("INSERT INTO quarantine_records VALUES (?, ?, ?, ?, ?)", quarantine_rows)
        connection.commit()
        connection.close()
        os.replace(temporary, out)
    except Exception:
        # Best-effort cleanup: a failure here must not mask the original error,
        # and an extra safety net exists because the next build reclaims any
        # staging file whose owning pid is gone.
        try:
            connection.close()
        except sqlite3.Error:
            pass
        for leftover in (temporary, temporary.with_name(f"{temporary.name}-journal")):
            try:
                leftover.unlink()
            except OSError:
                pass
        raise
    return {
        "schema": SCHEMA,
        "snapshotId": snapshot_id,
        "entities": len(entity_rows),
        "registryEntities": len(registry_entities),
        "relations": len(relation_rows),
        "relationVariants": len(relation_variant_rows),
        "entityRelations": len(relation_entity_rows),
        "endpoints": len(endpoint_rows),
        "physicalInstances": len(physical_rows),
        "quarantined": len(quarantine_rows),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--data-root", type=Path, default=DATA)
    parser.add_argument("--legacy-index", type=Path)
    parser.add_argument("--entity-registry", type=Path)
    parser.add_argument("--acquisition-registry", type=Path)
    args = parser.parse_args()
    result = build(
        args.out, data=args.data_root, legacy_index=args.legacy_index,
        entity_registry=args.entity_registry, acquisition_registry=args.acquisition_registry,
    )
    print("PASS player entity read model: " + " ".join(f"{key}={value}" for key, value in result.items()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
