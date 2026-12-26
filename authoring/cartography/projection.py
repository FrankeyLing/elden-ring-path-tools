#!/usr/bin/env python3
"""Join route batches by canonical local endpoint to rebuild the route registry, graph, player
catalog and map.
按本地终点的正式标识关联各批路线，重建路线登记表、路网、玩家目录和地图。
"""
from __future__ import annotations

import copy
import hashlib
from importlib.util import find_spec
import inspect
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from cartography.geometry.shared import (  # noqa: E402
    SharedTopologyError,
    edge_key as shared_edge_key,
    isolate_document as validate_shared_topology,
)
from scripts.artifact_snapshot import ArtifactSnapshotPublisher
from cartography.evidence import review as validator
from cartography.geometry import display
from cartography.geometry.calibration import display_calibrations, project_pixel
from cartography.inputs import failpoint
from scripts.snapshot_reader import (
    CANDIDATE_NAME, canonical_relative, content_digest, sha256_file, snapshot_content_id,
)
from cartography.inputs import game_snapshot_root
from scripts.acquisition_execution import (  # noqa: E402
    ExecutionMetrics,
    QUALIFICATION_LOGIC_VERSION,
    build_dependency_manifest,
    incremental_plan,
    read_json,
    write_json_atomic,
)

ROOT = Path.cwd().resolve(strict=True)
from data_maintenance.routing_bridge import build_routing_context_artifact  # noqa: E402

ENTITIES = ROOT / "data" / "v1" / "entities"
BATCH_DIR = ENTITIES / "route-batches-v5"
ACQUISITIONS = ENTITIES / "acquisition-registry.json"
ENTITY_REGISTRY = ENTITIES / "entity-registry.json"
CANDIDATES = ENTITIES / "acquisition-endpoint-candidates.json"
MATERIAL_SHOP_BATCH = ENTITIES / "material-shop-batch.json"
SOURCES = ENTITIES / "formal-occurrence-route-sources.json"
BLOCK_MANIFEST = ENTITIES / "formal-route-source-block-manifest-v5.json"
DISPOSITIONS = ENTITIES / "formal-composable-route-v5-dispositions.json"
REVIEW = ENTITIES / "v5-semantic-repair-review.json"
FROZEN_FACTS = ENTITIES / "v5-semantic-repair-audit-facts.json"
REGISTRY = ENTITIES / "formal-composable-acquisition-routes-v5.json"
FORMAL = ENTITIES / "formal-navigable-acquisition-registry.json"
ROUTING_CONTEXT = ROOT / ".local-work" / "read-model" / "acquisition-routing-context.json"
GRAPH = ROOT / "data" / "v1" / "graph-v1.json"
ANCHORS = ENTITIES / "route-map-anchor-bindings.json"
SHARED_TOPOLOGY = ENTITIES / "shared-topology-v1.json"
SEMANTIC_REVIEWS = ENTITIES / "formal-occurrence-route-semantic-reviews.json"
OCCURRENCE_EVIDENCE = ENTITIES / "formal-occurrence-route-evidence.json"
#: Expected nodes that have no verifiable position remain explicitly missing.
#: 预期存在但无法核实位置的节点会明确标为缺失。
MISSING_ANCHORS_RECORDED: list[str] = []
#: Recompute rounded positions from tile calibration so reviewers can reproduce them.
#: 按图块校准值重算取整过的位置，便于复核像素坐标。
ANCHOR_PIXELS_REDERIVED: list[str] = []
#: Report anchors dropped when none of their reviewed routes retain valid evidence.
#: 若某个锚点关联的路线经复核均缺少有效证据，就撤下锚点并记入报告。
ANCHORS_DROPPED_BY_REVIEW: list[str] = []
#: Keep conflicting coordinates visible for review even when the input claims an exact anchor.
#: 即使输入标明锚点精确，坐标来源互相矛盾时也须列出冲突供复核。
ANCHOR_CARRIER_CONFLICTS: list[str] = []
V5_STATUS = "composable_route_v5_verified"
V5_GRAPH_STATUS = "composable_traversal_v5_verified"
V5_TAG = "composable_traversal_v5"
SHARED_TAG = "shared_topology_v1"


BUILD_METRICS: ExecutionMetrics | None = None
QUALIFICATION_CACHE = ROOT / ".local-work" / "acquisition-workbench" / "v5-qualification-cache.json"
DEPENDENCY_MANIFEST = ROOT / ".local-work" / "acquisition-workbench" / "v5-dependency-manifest.json"
EXECUTION_METRICS = ROOT / ".local-work" / "acquisition-workbench" / "v5-execution-metrics.json"
PROJECTION_CACHE = ROOT / ".local-work" / "acquisition-workbench" / "v5-projection-cache.json"

def fold_text(text: str) -> str:
    """Normalize case, punctuation and whitespace on both sides of an evidence match.
    匹配证据时，对引文和原文统一处理大小写、排印符号与空白。
    """
    text = text.replace("\u2019", "'").replace("\u2018", "'")
    text = text.replace("\u201c", '"').replace("\u201d", '"')
    text = text.replace("\u2013", "-").replace("\u2014", "-")
    text = text.replace("\u00a0", " ").replace("\u2026", "...")
    return re.sub(r"\s+", " ", text).strip().lower()


class SourceBlockLookup(dict[tuple[str, str], dict[str, Any]]):
    """Keep normalized spans separate so ordinary iteration returns only original, readable blocks.
    标准化的跨段文本单独存放，常规遍历只返回可读的原始文本块。
    """

    def __init__(self) -> None:
        super().__init__()
        self.failures: dict[str, list[str]] = {}
        #: Preserve both forms so the first pass can still prefer a literal quotation.
        #: 同时保留原文和标准化文本，首轮匹配才能优先采用逐字引文。
        self.folded: dict[str, list[tuple[str, str, dict[str, Any]]]] = {}

    def record_failure(self, source_id: str, message: str) -> None:
        self.failures.setdefault(source_id, []).append(message)

    def add_folded(self, source_id: str, text: str, row: dict[str, Any]) -> None:
        self.folded.setdefault(source_id, []).append((text, fold_text(text), row))

    def match_folded(self, source_id: str, needle: str) -> dict[str, Any] | None:
        """Find the first supporting block. Try normalized text only if no literal match exists.
        找出最早支持引文的文本块。逐字匹配落空后再尝试标准化文本。
        """
        folded_needle = fold_text(needle)
        if not folded_needle:
            return None
        candidates = self.folded.get(source_id) or []
        exact = [(raw, row) for raw, _folded, row in candidates if needle in raw]
        chosen = exact or [(raw, row) for raw, folded, row in candidates
                           if folded_needle in folded]
        if not chosen:
            return None
        # Break ties by source order, then span length and block identifier.
        # 依次按原文顺序、跨度和文本块编号选取匹配项。
        return sorted(
            chosen,
            key=lambda pair: (pair[1].get("ordinal", 0),
                              len(pair[0]),
                              str(pair[1].get("blockId", ""))),
        )[0][1]


def runtime_snapshot_targets() -> list[str]:
    """Return the complete set of projections produced for this edition.
    返回本次构建产生的完整投影集合。
    """
    targets = [
        "data/v1/graph.json",
        "data/v1/graph-v1.json",
        "data/v1/entities/formal-composable-acquisition-routes-v5.json",
        "data/v1/entities/formal-navigable-acquisition-registry.json",
        "data/v1/entities/route-map-anchor-bindings.json",
        "data/v1/entities/route-display-geometry-v1.json",
        "data/v1/entities/formal-map-anchor-index.json",
        "data/v1/entities/abstract-origin-bindings.json",
        "data/v1/entities/abstract-topology-route-graph.json",
        "data/v1/entities/abstract-map-duty-classification.json",
        "data/v1/entities/acquisition-topology-bridge.json",
        "data/v1/entities/acquisition-contains-bindings.json",
        "data/v1/packages/manifest.json",
        "data/v1/route-profiles.json",
        ".local-work/read-model/player-entity-read-model.sqlite3",
        ".local-work/read-model/acquisition-routing-context.json",
    ]
    # A partial directory glob used to hide missing packages.
    # 逐项核对清单，避免目录缺少分包时误把剩余文件当成完整输入。
    packages = read_json(ROOT / "data/v1/packages/manifest.json")["packages"]
    if not packages:
        raise ValueError("empty package manifest")
    for package in packages:
        path = canonical_relative(package["path"])
        if not re.fullmatch(r"data/v1/packages/[a-z0-9-]+\.jsonl", path):
            raise ValueError(f"unexpected package path: {path}")
        targets.append(path)
    return targets


def refresh_route_display_geometry() -> dict[str, Any]:
    """Rebuild display lines from this edition's published edges and exact anchors to avoid stale
    geometry.
    用本版已发布的路线边和精确锚点重建显示线，避免沿用旧版几何数据。
    """
    payload = display.build()
    display.write_output(payload)
    return dict(payload.get("summary") or {})


def emit_runtime_snapshot(program_version: str, tool_version: str) -> dict[str, Any]:
    """Seal one candidate after projections are complete. 所有投影完成后再封存候选版本。"""
    failpoint("before-candidate-stage")
    database = ROOT / ".local-work" / "read-model" / "player-entity-read-model.sqlite3"
    if not database.is_file() or not REGISTRY.is_file():
        raise RuntimeError("routing context inputs are missing; refusing an incomplete snapshot")
    display_summary = refresh_route_display_geometry()
    if BUILD_METRICS is not None:
        # Attribute line generation to the projection stage in the build metrics.
        # 构建计时将路线绘制数据的生成归入投影阶段。
        BUILD_METRICS.add("projection", detail=json.dumps(
            {"unit": "route_display_geometry",
             "roads": display_summary.get("roadCount"),
             "blockedRoutes": display_summary.get("blockedRouteCount")}, ensure_ascii=False))
    v5_sha256 = hashlib.sha256(REGISTRY.read_bytes()).hexdigest()
    routing_context = build_routing_context_artifact(
        database, read_json(REGISTRY), v5_sha256=v5_sha256
    )
    write_json_atomic(ROUTING_CONTEXT, routing_context)
    rules = read_json(ROOT / "data/maintenance/impact-rules.json")
    return ArtifactSnapshotPublisher(ROOT).stage(
        runtime_snapshot_targets(), label="composable-route-v5",
        program_version=program_version, tool_version=tool_version,
        rules_version=rules.get("ruleVersion") or rules.get("rulesVersion"),
    )


def write(path: Path, value: Any) -> None:
    started = time.perf_counter()
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    if BUILD_METRICS is not None:
        BUILD_METRICS.add("container_write", seconds=time.perf_counter() - started, detail=str(path.relative_to(ROOT)))


def normal_map_id(value: Any) -> str:
    text = str(value or "")
    for suffix in (".msb.dcx", "_msb_dcx"):
        if text.endswith(suffix):
            return text[: -len(suffix)]
    return text


def position(value: Any) -> dict[str, float] | None:
    if not isinstance(value, dict):
        return None
    try:
        return {axis: float(value[axis]) for axis in ("x", "y", "z")}
    except (KeyError, TypeError, ValueError):
        return None


def physical_identity(endpoint: dict[str, Any]) -> dict[str, Any]:
    identity: dict[str, Any] = {
        "kind": endpoint.get("kind"),
        "map": normal_map_id(endpoint.get("map")),
        "position": (
            {axis: round(float(endpoint["position"][axis]), 6) for axis in ("x", "y", "z")}
            if position(endpoint.get("position")) is not None
            else None
        ),
    }
    for key in (
        "part", "instanceId", "entityId", "npcParamId", "talkId",
        "mapStudioLayer", "sourceLotRow", "sourcePositionIndex",
    ):
        if endpoint.get(key) is not None:
            identity[key] = endpoint[key]
    return identity


def source_identity(relation: dict[str, Any], endpoint: dict[str, Any]) -> dict[str, Any]:
    result: dict[str, Any] = {
        "relationId": relation.get("id"),
        "method": relation.get("method"),
        "physicalEndpoint": physical_identity(endpoint),
    }
    lot = relation.get("lot")
    if isinstance(lot, dict):
        result["lot"] = {"param": lot.get("param"), "rowId": lot.get("rowId")}
    if relation.get("lineupRow") is not None:
        result["lineupRow"] = relation.get("lineupRow")
    shop = relation.get("merchantShopBinding")
    if isinstance(shop, dict):
        result["merchantShop"] = {
            key: shop.get(key)
            for key in ("rowId", "talkId", "npcParamId", "part", "instanceId", "entityId")
            if shop.get(key) is not None
        }
    reward = relation.get("questRewardBinding")
    if isinstance(reward, dict):
        result["questReward"] = {
            key: reward.get(key)
            for key in ("id", "eventRewardBindingId", "npcEntityId")
            if reward.get(key) is not None
        }
    return result


def iter_routes(*, report: Path | None = None) -> list[dict[str, Any]]:
    grouped: dict[str, list[tuple[str, dict]]] = {}
    isolation = []
    for path in sorted(BATCH_DIR.glob("*.json")):
        try:
            batch = read_json(path)
            if not isinstance(batch, dict) or batch.get("schema") not in {
                "elden-ring-route-batch-v5@1", "elden-ring-composable-route-batch@1",
            }:
                raise ValueError("unsupported V5 batch schema")
            if not isinstance(batch.get("routes"), list):
                raise ValueError("routes must be a list")
            for index, route in enumerate(batch["routes"]):
                key = route.get("routeId") if isinstance(route, dict) else None
                if not isinstance(key, str) or not key.strip():
                    isolation.append({"path": path.name, "index": index, "reason": "invalid route identity"})
                    continue
                grouped.setdefault(route["routeId"], []).append((path.name, route))
        except (OSError, ValueError, TypeError) as exc:
            isolation.append({"path": path.name, "reason": str(exc)})
    routes = []
    for route_id, variants in sorted(grouped.items()):
        digests = {content_digest(r) for _, r in variants}
        route = dict(variants[0][1])
        if len(digests) > 1:
            route["_integrationConflict"] = "same routeId has distinct frozen declarations"
            isolation.append({"routeId": route_id, "reason": route["_integrationConflict"],
                              "variants": [{"path": name, "sha256": content_digest(r)} for name, r in variants]})
        routes.append(route)
    if report is not None:
        write_json_atomic(report, {"records": isolation})
    return routes


# Group cached text by manifest digest. Size and modification time describe the last
# verified read of each block.
# 按清单摘要划分文本缓存。文件大小和修改时间记录每个文本块上次核验时的状态。
_BLOCK_TEXT_CACHE = ROOT / ".local-work" / "acquisition-workbench" / "v5-block-text-cache.json"


def _block_cache_key() -> str:
    """Identify the source manifest that owns a cached set of text blocks.
    用摘要标识这组缓存文本所属的来源清单。
    """
    return content_digest(read_json(BLOCK_MANIFEST))


def _load_block_text_cache(key: str) -> dict[str, dict[str, Any]]:
    try:
        payload = read_json(_BLOCK_TEXT_CACHE)
    except (OSError, TypeError, ValueError, json.JSONDecodeError):
        return {}
    if not isinstance(payload, dict) or payload.get("schema") != "elden-ring-v5-block-text-cache@1":
        return {}
    if payload.get("manifestDigest") != key:
        return {}
    entries = payload.get("blocks")
    return entries if isinstance(entries, dict) else {}


def _save_block_text_cache(key: str, entries: dict[str, dict[str, Any]]) -> None:
    write_json_atomic(_BLOCK_TEXT_CACHE, {
        "schema": "elden-ring-v5-block-text-cache@1",
        "manifestDigest": key,
        "blocks": {name: entries[name] for name in sorted(entries)},
    })


def block_lookup(metrics: ExecutionMetrics | None = None, *, persist_cache: bool = True) -> SourceBlockLookup:
    manifest = read_json(BLOCK_MANIFEST)
    rows = manifest.get("blocks", [])
    cache_key = _block_cache_key()
    cache = _load_block_text_cache(cache_key)
    fresh: dict[str, dict[str, Any]] = {}
    sources = read_json(SOURCES).get("sources", [])
    source_by_id = {row.get("sourceId"): row for row in sources}
    lookup = SourceBlockLookup()
    folded_rows: dict[str, list[tuple[Any, str, dict[str, Any]]]] = {}
    for row in rows:
        if not isinstance(row, dict):
            lookup.record_failure("<invalid-block-row>", "block manifest row is not an object")
            continue
        source_id = row.get("sourceId")
        block_path = ROOT / str(row.get("articleBlockPath") or "")
        block_id = row.get("blockId") or "<missing-block-id>"
        if not isinstance(source_id, str) or not source_id:
            lookup.record_failure("<invalid-source-id>", f"block {block_id!r} has no sourceId")
            continue
        if source_id not in source_by_id:
            lookup.record_failure(source_id, f"block {block_id!r} has no source manifest row")
            continue
        source = source_by_id[source_id]
        if source.get('revoked') is True or source.get('status') in {'revoked', 'withdrawn'}:
            lookup.record_failure(source_id, 'source explicitly revoked')
            continue
        if not block_path.is_file():
            lookup.record_failure(source_id, f"block {block_id!r} is missing: {block_path}")
            continue
        # Read and verify every file. Its bytes can change without changing its length or
        # modification time.
        # 每次都要读取文件并校验摘要，因为内容改变后文件长度和修改时间可能保持不变。
        try:
            started = time.perf_counter()
            raw = block_path.read_bytes()
            if hashlib.sha256(raw).hexdigest() != row.get("sha256"):
                lookup.record_failure(source_id, f"block {block_id!r} digest mismatch")
                continue
            stat = block_path.stat()
            marker = {"size": len(raw), "mtimeNs": stat.st_mtime_ns}
            text = raw.decode("utf-8")
            if metrics is not None:
                metrics.add("source_read", seconds=time.perf_counter() - started, detail=source_id)
        except (OSError, UnicodeError) as exc:
            lookup.record_failure(source_id, f"block {block_id!r} is unreadable: {exc}")
            continue
        fresh[block_id] = {
            "size": marker["size"],
            "mtimeNs": marker["mtimeNs"],
            "sha256": row.get("sha256"),
            "text": text,
        }
        lookup[(source_id, text.rstrip("\n"))] = row
        # Group lines by source so a quotation can span blocks without crossing into another
        # article.
        # 按来源整理各行，引文可以跨越相邻文本块，但不得跨到其他文章。
        folded_rows.setdefault(source_id, []).append((row.get("ordinal", 0), text, row))
    # Bound the number of adjacent blocks joined at each starting line.
    # 限制每个起点可拼接的相邻文本块数，避免长文产生过多组合。
    for source_id, rows in folded_rows.items():
        rows.sort(key=lambda item: (item[0], str(item[2].get("blockId", ""))))
        for index, (_ordinal, text, row) in enumerate(rows):
            lookup.add_folded(source_id, text, row)
            for span in (2, 3, 4):
                window = rows[index:index + span]
                if len(window) < 2:
                    break
                joined = " ".join(item[1] for item in window)
                lookup.add_folded(source_id, joined, row)
    if persist_cache:
        _save_block_text_cache(cache_key, fresh)
    return lookup


def atom_block(atom: dict[str, Any], lookup: dict[tuple[str, str], dict[str, Any]]) -> dict[str, Any]:
    source_id = atom.get("sourceId")
    needle = atom.get("needle")
    if not isinstance(source_id, str) or not isinstance(needle, str):
        raise ValueError("V5 proof atom requires sourceId and needle")
    failures = getattr(lookup, "failures", {})
    if source_id in failures:
        detail = "; ".join(failures[source_id])
        raise ValueError(f"source partition unavailable {source_id}: {detail}")
    matches = [row for (sid, line), row in lookup.items() if sid == source_id and needle in line]
    if not matches:
        # A literal miss can still be a case difference or a quotation split across lines.
        # 逐字匹配失败时，继续核对大小写差异和跨行引文。
        folded_match = getattr(lookup, "match_folded", None)
        if callable(folded_match):
            found = folded_match(source_id, needle)
            if found is not None:
                return found
        raise ValueError(f"proof atom has no generated block: {source_id}: {needle!r}")
    return sorted(matches, key=lambda row: (row.get("ordinal", 0), row.get("blockId", "")))[0]


def candidate_by_key() -> dict[tuple[str, int], dict[str, Any]]:
    result: dict[tuple[str, int], dict[str, Any]] = {}
    for row in read_json(CANDIDATES).get("records", []):
        key = (row.get("relationId"), row.get("endpointIndex"))
        result.setdefault(key, row)
    return result


def semantic_review() -> dict[str, dict[str, Any]]:
    """Require an explicit decision in the review ledger before granting access.
    开放路线前须在复核台账中查到明确的批准记录。
    """
    if not REVIEW.is_file():
        raise ValueError(f"missing explicit V5 semantic review: {REVIEW}")
    payload = read_json(REVIEW)
    rows = payload.get("routes", [])
    if not isinstance(rows, list):
        raise ValueError("V5 semantic repair review routes must be a list")
    result: dict[str, dict[str, Any]] = {}
    for row in rows:
        route_id = row.get("routeId")
        if not isinstance(route_id, str) or not route_id:
            raise ValueError("V5 semantic repair review contains a route without routeId")
        if route_id in result:
            raise ValueError(f"duplicate V5 semantic repair review route: {route_id}")
        result[route_id] = row
    return result


def qualify_formal_routes(
    routes: list[dict[str, Any]],
    review_rows: dict[str, dict[str, Any]],
    acquisitions: dict[str, dict[str, Any]],
    *,
    metrics: ExecutionMetrics | None = None,
    dependency_manifest: dict[str, Any] | None = None,
    dependency_plan: dict[str, Any] | None = None,
    persist_cache: bool = True,
) -> tuple[list[dict[str, Any]], list[str], dict[str, str]]:
    """Recheck frozen evidence before projection. Return stale routes to candidate status
    individually and honor persist_cache when writing results.
    生成投影前复核冻结证据。证据过期的路线逐条退回候选，是否写入缓存按 persist_cache 控制。
    """
    if not FROZEN_FACTS.is_file():
        raise ValueError(f"missing frozen review facts: {FROZEN_FACTS}")
    payload = read_json(FROZEN_FACTS)
    if payload.get("schema") != "elden-ring-v5-semantic-repair-facts@1":
        raise ValueError(f"unexpected frozen review facts schema: {payload.get('schema')!r}")
    facts = {
        row.get("routeId"): row
        for row in payload.get("routes", [])
        if isinstance(row, dict) and isinstance(row.get("routeId"), str)
    }
    previous_cache: dict[str, dict[str, Any]] = {}
    if QUALIFICATION_CACHE.is_file():
        try:
            cache_payload = read_json(QUALIFICATION_CACHE)
            if cache_payload.get("schema") == "elden-ring-v5-qualification-cache@1":
                previous_cache = cache_payload.get("routes", {})
        except (OSError, TypeError, ValueError, json.JSONDecodeError):
            previous_cache = {}
    cache_updates: dict[str, dict[str, Any]] = {}
    affected_route_ids = set((dependency_plan or {}).get("changedRouteIds", []))
    dependency_routes = (dependency_manifest or {}).get("routes", {})
    snapshot_root = game_snapshot_root()
    formal_routes = []
    revoked: list[str] = []
    errors: dict[str, str] = {}
    for route in routes:
        if not isinstance(route, dict):
            # Defer malformed candidates to route-level quarantine so unrelated routes can still
            # qualify.
            # 格式异常的候选交给单条路线的隔离检查，其他路线可继续核验。
            continue
        route_id = route.get("routeId")
        review = review_rows.get(route_id, {})
        if review.get("status") not in {"verified", "repaired"}:
            dependency = dependency_routes.get(route_id, {})
            cache_updates[route_id] = {
                "digest": dependency.get("digest"),
                "logicVersion": effective_logic_version(),
                "status": "candidate",
            }
            continue
        dependency = dependency_routes.get(route_id, {})
        cached = previous_cache.get(route_id, {})
        cache_valid = (
            route_id not in affected_route_ids
            and cached.get("digest")
            and cached.get("digest") == dependency.get("digest")
            and cached.get("logicVersion") == effective_logic_version()
            and (cached.get("status") == "formal" or (
                cached.get("status") == "candidate" and cached.get("error") and not cached.get("sourceError")
            ))
        )
        started = time.perf_counter()
        fact = facts.get(route_id)
        # A reused refusal must retain its reason. Files behind a frozen receipt may still change.
        # 复用撤回结论时必须保留原因。即使凭据没变，也要重验凭据所指的文件。
        message = cached.get("error") if cache_valid else None
        checking_source = False
        if not message:
            try:
                if fact is None or fact.get("status") not in {"verified", "repaired"}:
                    raise ValueError("no verified frozen audit fact is available")
                if not cache_valid:
                    relation, endpoint = relation_endpoint(acquisitions, route)
                    validator.validate_frozen_route(route, fact, relation, endpoint)
                checking_source = True
                validator.validate_frozen_source_refs(fact.get("reviewedSourceRefs"), snapshot_root, route_id)
            except (KeyError, IndexError, TypeError, ValueError, OSError) as exc:
                message = str(exc) or type(exc).__name__
                for root_prefix in (str(snapshot_root), str(ROOT)):
                    message = message.replace(root_prefix, "<evidence>")
                message = message.replace("\\", "/")
                cache_valid = False
        if metrics is not None:
            if cache_valid:
                metrics.cache_hits += 1
            else:
                metrics.cache_misses += 1
                metrics.add("qualification", seconds=time.perf_counter() - started, detail=route_id)
        entry = {"digest": dependency.get("digest"), "logicVersion": effective_logic_version()}
        if not message:
            formal_routes.append(route)
            cache_updates[route_id] = {**entry, "status": "formal"}
            continue
        revoked.append(route_id)
        errors[route_id] = message
        review_rows[route_id] = {
            **review,
            "status": "candidate",
            "reason": f"Frozen formal qualification failed; revoked locally: {message}",
            "missingEvidence": ["fresh route-specific frozen review after the input change"],
        }
        cache_updates[route_id] = {
            **entry, "status": "candidate", "error": message, "sourceError": checking_source,
        }
    if persist_cache:
        write_json_atomic(
            QUALIFICATION_CACHE,
            {
                "schema": "elden-ring-v5-qualification-cache@1",
                "logicVersion": effective_logic_version(),
                "routes": {key: cache_updates[key] for key in sorted(cache_updates)},
            },
        )
    return formal_routes, revoked, errors


# Match movement, origin and transition terms in the claim text or in the ordered context of a
# complete leg.
# 单项证据查自身引文，整段路线按原文顺序核对移动、起点和换图用语。
_SOURCE_MANIFEST_CACHE: dict[str, dict[str, Any]] | None = None

# Match “southeast” as a complete direction. The adjective “southeastern” may only describe a
# place.
# “southeast”是完整方向词，“southeastern”可能只是方位形容词，应用词界区分。
_COMPOUND_DIRECTIONS = (
    "northeast", "northwest", "southeast", "southwest",
    "northward", "southward", "eastward", "westward",
    "northeastern", "northwestern", "southeastern", "southwestern",
)


# This list documents the checks. Cache invalidation uses the full module digest below.
# 此表列出主要核验规则。缓存失效检查采用下方完整模块的摘要。
_RULE_FUNCTIONS = (
    "justification_errors_for_edge",
    "_term_present",
    "_contains_any",
    "_mechanism_term_present",
    "_compound_direction_present",
    "_is_place_name_mention",
    "cross_instance_mechanism_errors",
    "_host_diversity_errors",
    "_source_host",
    # A drop-table row can describe a reward without implying movement.
    # 掉落表中的奖励信息不能单独证明玩家移动过。
    "_is_enemy_drop_row",
    "movement_context_of",
    # The ordered traversal text must name the declared mechanism.
    # 路线声明的通行机制须在有序行路文本中有对应描述。
    "declared_mechanism_errors",
    # Each mechanism claim also needs support in its own quotation.
    # 每项机制结论也须由自身的引文支持。
    "mechanism_claim_positive_evidence_errors",
    # Compare each condition label with the conditions it describes.
    # 逐项比对条件标签与实际限制。
    "condition_label_consistency_errors",
)


# Terms and patterns affect verdicts even when the functions using them stay unchanged.
# 即使调用函数不变，修改词表或匹配规则也可能改变核验结果。
_RULE_DATA = (
    "_JUSTIFY_MOVEMENT_TERMS",
    "_JUSTIFY_TRANSITION_TERMS",
    "_COMPOUND_DIRECTIONS",
    "_PLACE_NAME_CONTEXT",
    "_FORCED_MECHANISM_TERMS",
    "_WORD_BOUNDED_MECHANISM_TERMS",
    "_FAST_TRAVEL_PATTERNS",
    # Compass words inside proper names cannot establish a movement direction.
    # 专名中出现的方位词不能单独证明行进方向。
    "_PROPER_NAME_COMPASS_RE",
    "_ENEMY_ROW_NUMBER_RE",
    "_WIKI_UI_RE",
    "_MAP_NAME_COMPASS_RE",
    "_MAP_AS_ITEM_NAME_RE",
)


def rule_implementation_digest() -> str:
    """Hash whole rule modules so edits to helpers or term lists invalidate cached reviews
    automatically.
    对规则模块全文计算摘要，改动辅助函数或词表后就会自动使旧复核缓存失效。
    """
    return _module_content_digest()


# Fingerprint installed modules, including the shared runtime contract.
# 所有摘要均来自已安装的依赖和制作模块，包含程序包中的公共契约。
_RULE_MODULES = (
    "cartography.projection", "cartography.inputs",
    "cartography.evidence.native", "cartography.evidence.review",
    "cartography.geometry.shared", "cartography.geometry.packages", "cartography.geometry.display",
    "cartography.geometry.calibration",
    "cartography.acquisition.access", "cartography.acquisition.catalog", "cartography.acquisition.database",
    "cartography.acquisition.identity", "cartography.acquisition.maps",
    "scripts.artifact_snapshot", "scripts.snapshot_reader", "scripts.acquisition_execution",
    "player_entity_read_model", "condition_contract", "data_maintenance.routing_bridge",
)


def _rule_source_paths():
    for name in _RULE_MODULES:
        module = find_spec(name)
        if module is None or not module.origin:
            raise ImportError(name)
        yield Path(module.origin)


_MODULE_CONTENT_DIGEST_CACHE: str | None = None


def _module_content_digest() -> str:
    """Compute one process-local digest over all installed rule modules and their declared
    dependencies.
    对已安装的规则模块及列明的依赖计算统一摘要，每个进程只需计算一次。
    """
    global _MODULE_CONTENT_DIGEST_CACHE
    if _MODULE_CONTENT_DIGEST_CACHE is not None:
        return _MODULE_CONTENT_DIGEST_CACHE
    digest = hashlib.sha256()
    for path in _rule_source_paths():
        payload = path.read_bytes()
        # Frame each contribution with its file name and byte length so renamed modules change the
        # digest.
        # 给每段内容加上文件名和字节数，模块改名后摘要也会变化。
        digest.update(path.name.encode("utf-8"))
        digest.update(b"\x00")
        digest.update(str(len(payload)).encode("ascii"))
        digest.update(b"\x00")
        digest.update(hashlib.sha256(payload).hexdigest().encode("ascii"))
        digest.update(b"\x00")
    _MODULE_CONTENT_DIGEST_CACHE = digest.hexdigest()
    return _MODULE_CONTENT_DIGEST_CACHE


def _stable_rule_data(value: Any) -> str:
    """Render nested rule collections deterministically, sorting unordered sets before
    serialization.
    序列化嵌套的规则集合前先对无序集合排序，确保输出稳定。
    """
    def render(node: Any) -> Any:
        if isinstance(node, dict):
            return {str(key): render(node[key]) for key in sorted(node, key=str)}
        if isinstance(node, (set, frozenset)):
            return sorted(render(item) for item in node)
        if isinstance(node, (list, tuple)):
            return [render(item) for item in node]
        if isinstance(node, (str, int, float, bool)) or node is None:
            return node
        return repr(node)

    return json.dumps(render(value), ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"))


def effective_logic_version() -> str:
    """Combine the declared version and the digest of the installed rules.
    把声明的版本号与已安装规则的摘要合并为实际版本号。
    """
    return f"{QUALIFICATION_LOGIC_VERSION}+rules:{rule_implementation_digest()[:16]}"


# Read the digest after module initialization so all dependencies are available.
# 在模块初始化完成后读取摘要，确保所需依赖已就绪。



def _compound_direction_present(text: str) -> bool:
    """Match compound directions such as north-northeast across hyphens and slashes.
    匹配复合方向词时统一处理连字符和斜线，例如 north-northeast。
    """
    flattened = re.sub(r"[-/]", " ", text)
    return _contains_any(flattened, _COMPOUND_DIRECTIONS)


def _term_present(term: str, text: str) -> bool:
    """Require word boundaries so “leftover” cannot supply a turn to the left.
    按完整词匹配，避免把 leftover 中的 left 误判为左转。
    """
    if not term:
        return False
    if re.search(r"[\u4e00-\u9fff]", term):
        return term in text
    if term.endswith((" ", "-")):
        pattern = re.compile(r"(?<![a-z0-9-])" + re.escape(term))
    else:
        # Keep hyphens inside ordinary words so “Cat-headed” does not imply movement.
        # 普通词内部的连字符不算词界，避免把 Cat-headed 中的 head 当作移动指令。
        pattern = re.compile(
            r"(?<![a-z0-9-])" + re.escape(term) + r"(?:s|es|ed|ing)?(?![a-z0-9-])")
    return bool(pattern.search(text))

# Exclude “from” alone. It can identify the enemy that dropped an item.
# from 也可以引出掉落物品的敌人，因此不能单凭这个词判定移动。
_JUSTIFY_MOVEMENT_TERMS = (
    "go ", "walk", "head", "travel", "follow", "turn", "exit", "enter",
    "take ", "climb", "jump", "drop down", "drop onto", "drop to", "continue",
    "proceed", "ride", "north", "south", "east", "west", "up ", "down ",
    "left", "right", "through", "across", "towards", "toward", "past ",
    "descend", "ascend", "approach", "leave", "return", "back to",
)
_JUSTIFY_TRANSITION_TERMS = (
    "grace", "site of grace", "teleport", "portal", "waygate", "lift",
    "elevator", "enter", "exit", "through", "across", "door", "gate",
    "map", "reach", "arrive", "travel", "go to", "head to",
)


def _contains_any(text: str, terms: tuple[str, ...]) -> bool:
    """Check the vocabulary with the shared word-boundary rules.
    按统一的词界规则查找词表中的任一条目。
    """
    return any(_term_present(term, text) for term in terms)


# A drop row can include names such as “Octopus Head”, where “Head” describes loot.
# 掉落表可能出现 Octopus Head 这样的物品名，其中的 Head 指掉落物的一部分。
#
# Require a number, a comma-separated list and a trailing dash to avoid discarding travel prose.
# 只有数字、逗号分隔的列表和末尾短横线同时存在时才识别为掉落行，以免漏掉行路说明。
_ENEMY_ROW_NUMBER_RE = re.compile(r"\b\d{1,6}\b")


def _is_enemy_drop_row(text: str) -> bool:
    """Recognize enemy drop rows before searching for traversal evidence.
    查找移动证据前先识别敌人掉落表中的行。
    """
    value = text.strip()
    if not value.endswith("-"):
        return False
    if " , " not in value:
        return False
    return bool(_ENEMY_ROW_NUMBER_RE.search(value))


# In “West Capital Rampart”, West belongs to the destination name.
# West Capital Rampart 中的 West 属于地名，不能据此推断行进方向。
#
# Match two consecutive capitalized words so instructions such as “head west” survive.
# 要求连续两个词都以大写字母开头，保留 head west 等小写指令。
_PROPER_NAME_COMPASS_RE = re.compile(
    r"\b(?:North|South|East|West|Northern|Southern|Eastern|Western)\s+(?=[A-Z][a-z])")

# A “Map Link” label points readers to a website. It gives no evidence of a map change.
# Map Link 是网页上的链接文字，不能据此判定玩家切换了地图。
#
# Keep relative descriptions such as “north of” for the location checks.
# 保留 north of 等相对方位，供后续位置核查使用。
_WIKI_UI_RE = re.compile(
    r"(?:\bMap\s+Link\b|\bSee the below gif[^.]*|\bgif for a quick guide[^.]*)", re.I)

# Map titles such as “Liurnia, North’s Map” may contain a direction word.
# 地图道具名称可能带有方向词，例如 Liurnia, North’s Map 中的 North。
#
# Remove only the direction here. A separate rule evaluates the meaning of “Map”.
# 这里只去掉方向词，将 Map 留给专门的换图规则判断。
_MAP_NAME_COMPASS_RE = re.compile(
    r"\b(?:North|South|East|West)(?=(?:'s|s')\s+Map\b)")


def _strip_wiki_ui(text: str) -> str:
    """Strip link labels and media instructions from the source text.
    去除原文中的链接标签与查看图片的提示。
    """
    return _WIKI_UI_RE.sub(" ", str(text or ""))


# Exclude map titles from transition evidence to avoid confusing the item with a change of area.
# 核对换图证据时排除地图道具名称，避免误判为跨区域移动。
#
# Retain the original wording for identity and relative-location checks.
# 核对物品身份和相对位置时仍使用原文。
_MAP_AS_ITEM_NAME_RE = re.compile(
    # Match “Mt. Gelmir's Map”, “Map (Altus Plateau)”, “Map: Limgrave, West” and “Elden Ring Map”.
    # 依次匹配所有格地名、括号地名、冒号后的地名和游戏地图标签。
    r"(?:[\w’'\-]*'s\s+Map\b"
    r"|\bMap\s*\([^)]*\)"
    r"|\bMap:\s*[\w,'’\- ]*"
    r"|\b(?:Elden Ring|Shadow of the Erdtree)\s+Map\b)",
    re.I)


def _strip_item_name_map(text: str) -> str:
    """Remove item titles and site labels before looking for map transitions.
    判断换图动作前，先滤掉地图道具名称和网页标签。
    """
    return _MAP_AS_ITEM_NAME_RE.sub(" ", str(text or ""))


def movement_context_of(atom_texts: list[str]) -> str:
    """Extract possible movement instructions per quotation, excluding drops and compass words in
    names.
    逐条引文提取可能的移动指令，排除掉落表和专名中的方位词。
    """
    kept = []
    for raw in atom_texts:
        text = physical_only_text(str(raw or ""))
        if not text.strip():
            continue
        text = _strip_wiki_ui(text)
        if _is_enemy_drop_row(text):
            continue
        text = _MAP_NAME_COMPASS_RE.sub(" ", text)
        kept.append(_PROPER_NAME_COMPASS_RE.sub(" ", text))
    return " ".join(kept).lower()


_FORCED_MECHANISM_TERMS = {
    "spirit_spring": ("spirit spring", "spiritspring", "spirit-spring", "灵泉"),
    # The Four Belfries instructions call a portal a “sending gate”.
    # 四钟楼的行路说明用 sending gate 指传送门。
    "portal": ("portal", "waygate", "teleport", "传送", "trap chest",
               "trapped chest", "陷阱箱", "sending gate"),
    "elevator_lift": ("elevator", "shortcut lift", "lift", "电梯", "升降"),
    "ladder": ("ladder", "梯子", "下梯"),
    # “Jumping off” a staircase also describes a downward jump.
    # 楼梯旁的 jumping off 也表示向下跳。
    "jump_down": ("drop down", "jump down", "descend", "跳下", "落下",
                  "jumping off", "jump off"),
    "coffin": ("coffin", "棺材"),
    # Fast travel requires a menu action. A cross-area walk cannot silently rely on it.
    # 快速旅行需要操作菜单，跨区步行路线若依赖传送就必须明确标出。
    "fast_travel": ("fast travel", "fast-travel", "fasttravel", "quick travel"),
    # Match stairs, sealed chests and locked doors against the wording in their own evidence.
    # 楼梯、封印宝箱和上锁的门都要用对应引文中的实际措辞核对。
    "stairs": ("stairs", "staircase", "stairway"),
    "sealed_chest": ("sealed", "seal", "unlock"),
    "locked_door": ("locked door", "locked", "stonesword key", "imp seal", "imp statue"),
    "illusory_wall": ("illusory", "hidden wall", "reveal a room"),
}

# Require word boundaries around “lift” to avoid matching “uplift” or “liftside”.
# 用词界限制 lift 的匹配范围，避免把 uplift 或 liftside 误认作升降机。
_WORD_BOUNDED_MECHANISM_TERMS = frozenset({
    "lift", "elevator", "portal", "ladder", "coffin", "descend", "ladder down",
})


def _mechanism_term_present(term: str, context: str) -> bool:
    """Apply the same word rules to mechanism names and movement, allowing simple inflections.
    通行机制和移动指令共用词界规则，并保留常见词形变化。
    """
    return _term_present(term, context)


# These phrases can make a mechanism word part of a place name.
# 这些固定搭配里的机制词可能是地名的一部分。
_PLACE_NAME_CONTEXT = (
    "site of grace", "abandoned coffin", "coffin site", "coffin grace",
    "church", "catacomb", "ruins", "cave", "tunnel", "village", "manor",
)


def _is_place_name_mention(mechanism: str, context: str) -> bool:
    """Distinguish a ride in a coffin from a reference to the Abandoned Coffin grace.
    区分乘坐石棺移动的动作和对“弃置棺材”赐福的引用。
    """
    if mechanism != "coffin":
        return False
    index = context.find("coffin")
    if index < 0:
        return False
    window = context[max(0, index - 40):index + 40]
        # Look for a nearby action verb before treating the coffin as transport.
        # 附近出现对应的移动动词时，才能把石棺认作交通工具。
    travel_verbs = ("ride", "climb", "enter", "get in", "get inside", "inside the",
                    "take the", "drop into", "descend", "travel in")
    if any(verb in window for verb in travel_verbs):
        return False
    return any(phrase in window for phrase in _PLACE_NAME_CONTEXT)


def declared_mechanism_errors(
    edge: dict[str, Any],
    atoms: list[dict[str, Any]],
) -> list[str]:
    """Check that the ordered evidence for an edge names its declared mechanism.
    逐段核对行路证据是否提到了该段路线声明的通行机制。
    """
    mechanism = str(edge.get("mechanism") or "")
    terms = _FORCED_MECHANISM_TERMS.get(mechanism)
    if not terms or not atoms:
        return []
    context = " ".join(str(atom.get("needle") or "") for atom in atoms).lower()
    if any(_mechanism_term_present(term, context) for term in terms):
        return []
    return [
        f"edge declares the {mechanism} mechanism but its ordered context names none of "
        f"{list(terms)} - a declared mechanism must be supported by its own evidence"
    ]


def mechanism_claim_positive_evidence_errors(
    edge: dict[str, Any],
    atoms: list[dict[str, Any]],
) -> list[str]:
    """A quotation claiming a mechanism must contain the supporting wording itself.
    某条引文若用于证明通行机制，依据必须出现在这条引文自身。
    """
    mechanism = str(edge.get("mechanism") or "")
    if mechanism not in _FORCED_MECHANISM_TERMS:
        # Ordinary walking has no mechanism vocabulary and cannot support this claim.
        # 普通步行没有对应的机制词表，不能用于证明特殊通行机制。
        return []
    terms = _FORCED_MECHANISM_TERMS[mechanism]
    claiming = [atom for atom in atoms if "mechanism" in (atom.get("supports") or [])]
    if not claiming:
        return []
    for atom in claiming:
        text = str(atom.get("needle") or "").lower()
        if any(_mechanism_term_present(term, text) for term in terms):
            return []
    return [
        f"{len(claiming)} atom(s) claim `mechanism` support for the {mechanism} mechanism but NONE names it - "
        "a mechanism claim must be supported by the atom's own text"
    ]


def condition_label_consistency_errors(edge: dict[str, Any]) -> list[str]:
    """Reject a condition label that contradicts the actual requirement list.
    条件标签与实际限制列表矛盾时，拒绝该声明。
    """
    status = str(edge.get("conditionStatus") or "")
    requires = edge.get("requires") or []
    if status == "required" and not requires:
        return ["conditionStatus is `required` but the requires list is EMPTY - the label contradicts the edge's "
                "own conditions"]
    if status == "none_required" and requires:
        return [f"conditionStatus is `none_required` but the requires list has {len(requires)} entr(ies) - the "
                "label contradicts the edge's own conditions"]
    return []


def _map_area(map_id: str) -> str:
    """Extract the area prefix to distinguish a tile boundary from a change of map instance.
    提取区域前缀，用来区分同一区域内的图块边界与地图实例切换。
    """
    return str(map_id or "").split("_")[0]


def cross_instance_mechanism_errors(
    edge: dict[str, Any],
    atoms: list[dict[str, Any]],
) -> list[str]:
    """Check that a change of map area has a supported mechanism. Ordinary tile boundaries allow
    walking.
    跨地图区域时须核对传送门、升降机等通行机制。同一区域内跨图块可以按步行处理。
    """
    from_area = _map_area(str(edge.get("fromMapId") or ""))
    to_area = _map_area(str(edge.get("toMapId") or ""))
    if not from_area or not to_area or from_area == to_area:
        # Missing or matching prefixes do not establish a change of area.
        # 前缀缺失或相同时无法确认跨区。
        return []
    if str(edge.get("mechanism") or "") != "walk":
        # Check explicit mechanisms separately against their supporting text.
        # 已经声明的机制由单独的引文核对规则检查。
        return []
    context = " ".join(str(atom.get("needle") or "") for atom in atoms).lower()
    for mechanism, terms in _FORCED_MECHANISM_TERMS.items():
        if not any(_mechanism_term_present(term, context) for term in terms):
            continue
        if _is_place_name_mention(mechanism, context):
            # The Abandoned Coffin grace shares its name with a means of transport.
            # “弃置棺材”是赐福名，不能仅凭地名推断玩家乘坐了石棺。
            continue
        return [
            "cross-map-instance edge declared as plain walk but its ordered "
            f"context names the {mechanism} mechanism"]
    return []


def _source_host(source_id: str) -> str:
    """Identify the publisher by network host, returning an empty string for offline sources.
    按网络主机识别发布方，离线来源返回空字符串。
    """
    sources = _source_manifest()
    url = str((sources.get(source_id) or {}).get("url") or "")
    if not url:
        return ""
    try:
        return urlparse(url).netloc.lower()
    except ValueError:
        return ""


def _source_manifest() -> dict[str, dict[str, Any]]:
    global _SOURCE_MANIFEST_CACHE
    if _SOURCE_MANIFEST_CACHE is None:
        try:
            payload = read_json(SOURCES)
            _SOURCE_MANIFEST_CACHE = {
                str(row.get("sourceId")): row
                for row in payload.get("sources", [])
                if isinstance(row, dict) and row.get("sourceId")
            }
        except (OSError, TypeError, ValueError, json.JSONDecodeError):
            _SOURCE_MANIFEST_CACHE = {}
    return _SOURCE_MANIFEST_CACHE


def _host_diversity_errors(atoms: list[dict[str, Any]]) -> list[str]:
    """Treat references from the same host as one publisher when checking independent traversal
    evidence.
    核对通行证据是否相互独立时，同一主机下的多个来源按一个发布方计算。
    """
    hosts: dict[str, set] = {}
    online_ids = []
    for atom in atoms:
        source_id = str(atom.get("sourceId") or "")
        host = _source_host(source_id)
        if not host:
            continue
        hosts.setdefault(host, set()).add(source_id)
        online_ids.append(source_id)
    errors = []
    for host, ids in hosts.items():
        if len(ids) > 1:
            errors.append(
                "two 'independent' sources share one network host "
                f"{host}: {sorted(ids)} - not independent spatial evidence")
    return errors


# Fast travel is NOT physical traversal.  The routing contract ("物理拓扑 / 禁止快速
# 旅行") forbids turning a fast-travel step into a walk, so an atom whose text
# commands fast travel cannot supply `directed_movement` even though it contains
# movement words ("back to", "return", "travel").  Reproduced on a published formal
# route whose ONLY origin-naming atom reads
# "Fast Travel back to the Forest-Spanning Greatbridge ...".
_FAST_TRAVEL_PATTERNS = (
    "fast travel", "fast-travel", "fasttravel", "quick travel", "teleport to",
)


def _is_fast_travel(text: str) -> bool:
    """Identify instructions that use the fast-travel menu.
    识别要求玩家通过菜单快速旅行的指令。
    """
    lowered = text.lower()
    return any(pattern in lowered for pattern in _FAST_TRAVEL_PATTERNS)


def physical_only_text(text: str) -> str:
    """Remove fast-travel clauses while preserving walking instructions in the same quotation.
    去除快速旅行的分句，保留同一引文内的步行指令。
    """
    if not _is_fast_travel(text):
        return text
    # A comma before “then” can separate a fast-travel command from the walk that follows.
    # then 前的逗号也可能把传送指令和后续步行分开。
    sentences = re.split(
        r"(?<=[.!?;])\s+|,\s*(?=(?:then|and then|afterwards?|next)\b)",
        text, flags=re.IGNORECASE)
    kept = [sentence for sentence in sentences
            if sentence.strip() and not _is_fast_travel(sentence)]
    return " ".join(kept)


def justification_errors_for_edge(
    edge: dict[str, Any],
    route: dict[str, Any],
    atoms: list[dict[str, Any]],
) -> list[str]:
    """Verify each claim against its own quotation and each leg against the evidence in traversal
    order.
    用各自的引文核对每项结论，再按行进顺序验证整段路线的证据。
    """
    # Combine quotations in declaration order so a destination alone cannot establish a whole leg.
    # 按声明顺序汇合引文，避免只凭终点描述认定整段路线。
    context = " ".join(str(atom.get("needle") or "") for atom in atoms).lower()
    # Remove menu travel per clause to preserve a physical walk described in the same evidence.
    # 按分句排除菜单传送，保留这段证据中描述的实际行走过程。
    physical_context = " ".join(
        _MAP_NAME_COMPASS_RE.sub(
            " ", _strip_item_name_map(_strip_wiki_ui(physical_only_text(str(atom.get("needle") or "")))))
        for atom in atoms
    ).lower()
    # Reject loot rows before checking movement verbs such as “head”.
    # 识别 head 等行进动词前先剔除掉落表行，以免误读物品名。
    movement_context = movement_context_of([str(atom.get("needle") or "") for atom in atoms])
    errors_pre = _host_diversity_errors(atoms)
    errors_pre.extend(cross_instance_mechanism_errors(edge, atoms))
    errors_pre.extend(declared_mechanism_errors(edge, atoms))
    errors_pre.extend(mechanism_claim_positive_evidence_errors(edge, atoms))
    errors_pre.extend(condition_label_consistency_errors(edge))
    origin_name = str(route.get("originName") or "").strip().lower()
    errors: list[str] = list(errors_pre)
    for atom in atoms:
        needle = str(atom.get("needle") or "").lower()
        supports = {str(value) for value in (atom.get("supports") or [])}
        if "directed_movement" in supports and not (
                _contains_any(movement_context, _JUSTIFY_MOVEMENT_TERMS)
                or _compound_direction_present(movement_context)):
            errors.append(
                "directed_movement claimed but the edge's ordered PHYSICAL context "
                "has no movement term (fast-travel text is not traversal evidence; an "
                "enemy DROP TABLE row is not movement evidence) "
                f"({atom.get('atomId')})")
        if "origin_identity" in supports and origin_name:
            # Require every significant part of the grace name in the physical route. A menu
            # destination cannot prove the origin.
            # 起点赐福名中的主要词语都须出现在实际行路说明中，传送菜单里的目的地不能证明出发位置。
            tokens = [t for t in re.split(r"[^a-z0-9]+", origin_name) if len(t) > 3]
            if tokens and not all(token in physical_context for token in tokens):
                missing = [token for token in tokens if token not in physical_context]
                errors.append(
                    "origin_identity claimed but the route origin name "
                    f"{route.get('originName')!r} is not covered by the edge's ordered "
                    f"PHYSICAL context - fast-travel text does not establish a physical "
                    f"origin (missing {missing} in {atom.get('atomId')})")
        if "map_transition" in supports and not _contains_any(
                physical_context, _JUSTIFY_TRANSITION_TERMS):
            # A transfer through a menu cannot establish how a walker crosses a map boundary.
            # 菜单传送记录无法说明玩家如何步行跨越地图边界。
            errors.append(
                "map_transition claimed but the edge's ordered PHYSICAL context has no "
                f"transition term (fast-travel text is not a traversal) "
                f"({atom.get('atomId')})")
    return errors


def relation_endpoint(acquisition_by_id: dict[str, dict[str, Any]], route: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    relation = acquisition_by_id.get(route.get("relationId"))
    if relation is None:
        raise ValueError(f"missing acquisition relation {route.get('relationId')!r}")
    index = route.get("endpointIndex")
    endpoints = relation.get("endpointInstances", [])
    if not isinstance(index, int) or index < 0 or index >= len(endpoints) or not isinstance(endpoints[index], dict):
        raise ValueError(f"invalid endpoint index {route.get('relationId')}:{index}")
    return relation, endpoints[index]


def shared_topology_document() -> dict[str, Any]:
    if not SHARED_TOPOLOGY.is_file():
        raise ValueError(f"missing shared topology adapter: {SHARED_TOPOLOGY}")
    try:
        return validate_shared_topology(read_json(SHARED_TOPOLOGY))
    except SharedTopologyError as exc:
        raise ValueError(f"invalid shared topology adapter: {exc}") from exc


def build_shared_projection(
    document: dict[str, Any],
    acquisitions: dict[str, dict[str, Any]],
    lookup: SourceBlockLookup,
) -> dict[str, Any]:
    """Join local acquisition relations to shared route edges and queries.
    将本地获取关系关联到共用路线边和查询记录。
    """
    scenes: list[dict[str, Any]] = []
    all_edges: dict[str, dict[str, Any]] = {}
    all_proof_bundles: list[dict[str, Any]] = []
    all_bindings: list[dict[str, Any]] = []
    isolation_records: list[dict[str, Any]] = list(document.get("_isolationRecords", []))
    for scene in document["_scenes"]:
        scene_id = scene["sceneId"]
        edges = scene["_edges"]
        scene_edge_ids: list[str] = []
        for edge_id, edge in edges.items():
            try:
                if edge_id in all_edges and shared_edge_key(all_edges[edge_id]) != shared_edge_key(edge):
                    raise ValueError(f"shared edge id has conflicting identity: {edge_id}")
                proof_atoms = edge.get("proofAtoms") or []
                projected_atoms = []
                for atom_index, atom in enumerate(proof_atoms):
                    atom_id = atom.get("atomId") or f"shared-atom-{edge_id}-{atom_index:02d}"
                    block = atom_block(atom, lookup)
                    projected_atoms.append({
                        "atomId": atom_id,
                        "sourceId": atom["sourceId"],
                        "blockId": block["blockId"],
                        "blockSha256": block["sha256"],
                        "needle": atom["needle"],
                        "supports": sorted(set(atom["supports"])),
                    })
            except ValueError as exc:
                isolation_records.append({"sceneId": scene_id, "edgeId": edge_id,
                    "status": "quarantined_candidate", "reason": "edge evidence unavailable",
                    "error": str(exc)})
                continue
            all_edges[edge_id] = {
                key: value for key, value in edge.items() if not key.startswith("_")
            }
            scene_edge_ids.append(edge_id)
            if projected_atoms:
                all_proof_bundles.append({
                    "proofBundleId": f"shared-proof-{edge_id}",
                    "claimType": "traversal",
                    "edgeId": edge_id,
                    "sceneId": scene_id,
                    "atoms": projected_atoms,
                    "joins": [],
                })

        scene_bindings = []
        valid_nodes = []
        endpoint_by_node = {}
        for node in scene.get("nodes", []):
            try:
                _, ep = relation_endpoint(acquisitions, node)
                if node.get("reviewedEndpointSha256") and content_digest(ep) != node["reviewedEndpointSha256"]:
                    raise ValueError("reviewed endpoint changed")
                if node.get("reviewedPhysicalEndpoint") and any(
                    ep.get(k) != v for k, v in node["reviewedPhysicalEndpoint"].items()
                ):
                    raise ValueError("reviewed physical instance changed")
                if position(ep.get("position")) is None:
                    raise ValueError("endpoint has no coordinates")
                endpoint_by_node[node["nodeId"]] = ep
                valid_nodes.append(node)
            except (ValueError, KeyError) as exc:
                isolation_records.append({"sceneId": scene_id, "edgeId": node.get("nodeId", ""),
                    "status": "quarantined_candidate", "reason": "node endpoint unavailable", "error": str(exc)})
        invalid_nodes = {n.get("nodeId") for n in scene.get("nodes", [])} - set(endpoint_by_node)
        for edge_id in list(scene_edge_ids):
            edge = edges[edge_id]
            if {edge["fromNodeId"], edge["toNodeId"]} & invalid_nodes:
                scene_edge_ids.remove(edge_id)
                all_edges.pop(edge_id, None)
        for binding in scene.get("acquisitions", []):
            try:
                relation_id = binding["relationId"]
                relation, endpoint = relation_endpoint(acquisitions, binding)
                if binding["entityId"] not in {i.get("item") for i in relation.get("items", [])}:
                    raise ValueError("entity is not yielded by this relation")
                # Reuse an endpoint only on a complete physical match. Nearby coordinates and
                # identical names can be ambiguous.
                # 只有实物标识完整匹配时才能共用终点，同名或位置接近的物件可能属于不同实例。
                matching = [nid for nid, ep in endpoint_by_node.items()
                            if physical_identity(ep) == physical_identity(endpoint)]
                node_id = binding.get("routeNodeId")
                if node_id is None and len(matching) == 1:
                    node_id = matching[0]
                if node_id not in matching:
                    raise ValueError("binding does not match one exact scene endpoint")
                actual_condition = relation.get("acquisitionCondition")
                actual_mode = "none" if not actual_condition else actual_condition.get("mode")
                expected_mode = (binding.get("conditionExpectation") or {}).get("mode")
                if expected_mode is not None and expected_mode != actual_mode:
                    raise ValueError("acquisition condition mismatch")
                scene_bindings.append({
                    "bindingId": binding["bindingId"], "sceneId": scene_id,
                    "entityId": binding["entityId"], "relationId": relation_id,
                    "endpointIndex": binding["endpointIndex"], "routeNodeId": node_id,
                    "method": binding["method"], "mapId": normal_map_id(endpoint.get("map")),
                    "relationSha256": content_digest(relation), "endpointSha256": content_digest(endpoint),
                    "endpointPhysicalKey": "sha256:" + content_digest(physical_identity(endpoint)),
                    "sourceIdentity": source_identity(relation, endpoint),
                    "conditionState": "satisfied" if actual_mode == "none" else "requires_state",
                })
            except (ValueError, KeyError) as exc:
                isolation_records.append({"sceneId": scene_id, "edgeId": binding.get("bindingId", ""),
                    "status": "quarantined_candidate", "reason": "acquisition binding invalid", "error": str(exc)})

        queries = []
        for query in scene.get("queries", []):
            if not set(query["pathEdgeIds"]) <= set(scene_edge_ids):
                isolation_records.append({"sceneId": scene_id, "edgeId": query["queryId"],
                    "status": "quarantined_candidate", "reason": "query depends on unavailable edge"})
                continue
            if scene.get("acquisitions") and not any(
                b["entityId"] == query.get("entityId") and b["routeNodeId"] == query.get("endNodeId")
                for b in scene_bindings
            ):
                continue
            queries.append({
                key: value for key, value in query.items()
                if not key.startswith("_")
            })
        all_bindings.extend(b for b in scene_bindings if any(
            q.get("entityId") == b["entityId"] and q.get("endNodeId") == b["routeNodeId"]
            for q in queries))
        scenes.append({
            "sceneId": scene_id,
            "kind": scene.get("kind"),
            "title": scene.get("title"),
            "starts": scene.get("starts", []),
            "nodes": valid_nodes,
            "edgeIds": sorted(scene_edge_ids),
            "queries": queries,
            "negativeCases": scene.get("negativeCases", []),
        })
    return {
        "schema": "elden-ring-shared-topology-projection@1",
        "source": "data/v1/entities/shared-topology-v1.json",
        "scenes": scenes,
        "edges": sorted(all_edges.values(), key=lambda row: row["edgeId"]),
        "proofBundles": sorted([b for b in all_proof_bundles if b["edgeId"] in all_edges], key=lambda row: row["proofBundleId"]),
        "acquisitionBindings": sorted(all_bindings, key=lambda row: row["bindingId"]),
        "isolationRecords": sorted(
            isolation_records,
            key=lambda row: (row["sceneId"], row["edgeId"]),
        ),
    }


def build_registry(
    routes: list[dict[str, Any]],
    acquisitions: dict[str, dict[str, Any]],
    lookup: dict[tuple[str, str], dict[str, Any]],
    dispositions: list[dict[str, Any]],
    formal_route_ids: set[str] | None = None,
    review_rows: dict[str, dict[str, Any]] | None = None,
    metrics: ExecutionMetrics | None = None,
    projection_cache: dict[str, dict[str, Any]] | None = None,
    dependency_manifest: dict[str, Any] | None = None,
    dependency_plan: dict[str, Any] | None = None,
    projection_cache_updates: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    formal_route_ids = set(formal_route_ids if formal_route_ids is not None else (route["routeId"] for route in routes))
    review_rows = review_rows or {}
    registry_routes = []
    traversal_edges = []
    proof_bundles = []
    bindings = []
    candidate_routes = []
    isolation_records = []
    projection_cache = projection_cache or {}
    projection_cache_updates = projection_cache_updates if projection_cache_updates is not None else {}
    changed_route_ids = set((dependency_plan or {}).get("changedRouteIds", []))
    dependency_routes = (dependency_manifest or {}).get("routes", {})
    for route_index, route in enumerate(routes):
        route = route if isinstance(route, dict) else {}
        route_id = route.get("routeId") or f"invalid-route-{route_index:04d}"
        originally_formal = route_id in formal_route_ids
        dependency_digest = content_digest([dependency_routes.get(route_id, {}).get("digest"),
                                       (review_rows or {}).get(route_id)])
        cached_fragment = projection_cache.get(route_id, {})
        # Include the rule version in the cache key because revised checks can change an unchanged
        # route's verdict.
        # 核验规则改变后，同一路线也可能得到不同结论，因此缓存键须包含规则版本。
        if (
            route_id not in changed_route_ids
            and cached_fragment.get("digest") == dependency_digest
            and cached_fragment.get("logicVersion") == effective_logic_version()
            and bool(cached_fragment.get("formal")) == originally_formal
            and isinstance(cached_fragment.get("registryRoutes"), list)
        ):
            registry_routes.extend(cached_fragment.get("registryRoutes", []))
            traversal_edges.extend(cached_fragment.get("traversalEdges", []))
            proof_bundles.extend(cached_fragment.get("proofBundles", []))
            bindings.extend(cached_fragment.get("bindings", []))
            candidate_routes.extend(cached_fragment.get("candidateRoutes", []))
            isolation_records.extend(cached_fragment.get("isolationRecords", []))
            projection_cache_updates[route_id] = cached_fragment
            if metrics is not None:
                metrics.projection_cache_hits += 1
            continue
        if metrics is not None:
            metrics.projection_cache_misses += 1
        projection_started = time.perf_counter()
        is_formal = originally_formal
        relation = endpoint = None
        route_start = len(registry_routes)
        binding_start = len(bindings)
        edge_start = len(traversal_edges)
        proof_start = len(proof_bundles)
        candidate_start = len(candidate_routes)
        isolation_start = len(isolation_records)
        path_edge_ids: list[str] = []
        try:
            if not isinstance(route.get("routeId"), str) or not route["routeId"]:
                raise ValueError("routeId must be a non-empty string")
            relation, endpoint = relation_endpoint(acquisitions, route)
            entity_ids = route.get("entityIds")
            if not isinstance(entity_ids, list) or not entity_ids or any(
                not isinstance(entity_id, str) or not entity_id for entity_id in entity_ids
            ):
                raise ValueError("entityIds must be a non-empty list of strings")
            edges = route.get("traversalEdges")
            if not isinstance(edges, list) or not edges:
                raise ValueError("traversalEdges must be a non-empty list")
            binding_ids = []
            for entity_id in entity_ids:
                binding_id = f"binding-v5-{route_id}-{entity_id}"
                binding_ids.append(binding_id)
                if is_formal:
                    bindings.append({
                        "bindingId": binding_id,
                        "routeId": route_id,
                        "entityId": entity_id,
                        "relationId": relation["id"],
                        "endpointIndex": route["endpointIndex"],
                        "routeNodeId": route["endpointNodeId"],
                        "method": route["method"],
                        "mapId": normal_map_id(endpoint.get("map")),
                        "relationSha256": content_digest(relation),
                        "endpointSha256": content_digest(endpoint),
                        "endpointPhysicalKey": "sha256:" + content_digest(physical_identity(endpoint)),
                        "sourceIdentity": source_identity(relation, endpoint),
                    })
            for edge_index, edge in enumerate(edges):
                if not isinstance(edge, dict):
                    raise ValueError(f"traversal edge {edge_index} must be an object")
                edge_id = edge.get("edgeId")
                if not isinstance(edge_id, str) or not edge_id:
                    raise ValueError(f"traversal edge {edge_index} has no edgeId")
                path_edge_ids.append(edge_id)
                proof_id = f"proof-v5-{route_id}-{edge_id}"
                proof_atoms = edge.get("proofAtoms")
                if not isinstance(proof_atoms, list):
                    raise ValueError(f"{edge_id}: proofAtoms must be a list")
                atoms = []
                for atom_index, atom in enumerate(proof_atoms):
                    atom_id = atom.get("atomId") or f"atom-v5-{route_id}-{edge_id}-{atom_index:02d}"
                    block = atom_block(atom, lookup)
                    supports = atom.get("supports")
                    if not isinstance(supports, list) or any(not isinstance(value, str) for value in supports):
                        raise ValueError(f"{edge_id}: proof atom supports must be a list of strings")
                    atoms.append({
                        "atomId": atom_id,
                        "sourceId": atom["sourceId"],
                        "blockId": block["blockId"],
                        "blockSha256": block["sha256"],
                        "needle": atom["needle"],
                        "supports": sorted(set(supports)),
                    })
                joins = edge.get("joins", [])
                if not isinstance(joins, list) or any(not isinstance(join, dict) for join in joins):
                    raise ValueError(f"{edge_id}: joins must be a list of objects")
                proof_bundles.append({
                    "proofBundleId": proof_id,
                    "claimType": "traversal",
                    "routeId": route_id,
                    "edgeId": edge_id,
                    "atoms": atoms,
                    "joins": [dict(join) for join in joins],
                })
                requires = edge.get("requires", [])
                if not isinstance(requires, list) or any(not isinstance(value, str) for value in requires):
                    raise ValueError(f"{edge_id}: requires must be a list of strings")
                # Check the wording behind each claimed movement and origin before validating the
                # full leg.
                # 核验整段行程前，先检查移动和起点结论是否有对应原文支持。
                justification_errors = justification_errors_for_edge(edge, route, atoms)
                if justification_errors:
                    raise ValueError("; ".join(justification_errors))
                projected = {
                    "edgeId": edge_id,
                    "fromNodeId": edge["fromNodeId"],
                    "toNodeId": edge["toNodeId"],
                    "fromMapId": edge["fromMapId"],
                    "toMapId": edge["toMapId"],
                    "mechanism": edge["mechanism"],
                    "direction": edge["direction"],
                    "conditionStatus": edge["conditionStatus"],
                    "requires": list(requires),
                    "fromEvidenceLabels": list(edge["fromEvidenceLabels"]),
                    "toEvidenceLabels": list(edge["toEvidenceLabels"]),
                    "proofBundleId": proof_id,
                }
                if is_formal:
                    traversal_edges.append(projected)
            if is_formal:
                registry_routes.append({
                    "routeId": route_id,
                    "status": V5_STATUS,
                    "relationId": relation["id"],
                    "endpointIndex": route["endpointIndex"],
                    "entityIds": list(entity_ids),
                    "method": route["method"],
                    "mapId": normal_map_id(endpoint.get("map")),
                    "originNodeId": route["originNodeId"],
                    "endpointNodeId": route["endpointNodeId"],
                    "endpointPhysicalKey": "sha256:" + content_digest(physical_identity(endpoint)),
                    "pathNodeIds": list(route["pathNodeIds"]),
                    "pathEdgeIds": path_edge_ids,
                    "bindingIds": binding_ids,
                })
            else:
                review = review_rows.get(route_id, {})
                reason = str(review.get("reason") or review.get("missingEvidence") or "reviewed candidate")
                candidate = {
                    "routeId": route_id,
                    "status": "active_candidate",
                    "reason": reason,
                    "proofBundleIds": [f"proof-v5-{route_id}-{edge_id}" for edge_id in path_edge_ids],
                }
                candidate_routes.append(candidate)
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            del bindings[binding_start:]
            del traversal_edges[edge_start:]
            del proof_bundles[proof_start:]
            dependencies = [route.get("relationId"), f"endpointIndex:{route.get('endpointIndex')}"]
            if path_edge_ids:
                dependencies.extend(path_edge_ids)
            source_failures = getattr(lookup, "failures", {})
            for edge in route.get("traversalEdges", []):
                if not isinstance(edge, dict):
                    continue
                for atom in edge.get("proofAtoms", []):
                    if isinstance(atom, dict) and atom.get("sourceId") in source_failures:
                        dependencies.append(f"sourcePartition:{atom['sourceId']}")
            dependencies = list(dict.fromkeys(dependencies))
            isolation_records.append({
                "routeId": route_id,
                "status": "quarantined_candidate",
                "reason": (
                    "formal qualification failed and the declaration was revoked locally"
                    if originally_formal
                    else "candidate record was isolated at the route boundary"
                ),
                "error": str(exc),
                "dependencies": dependencies,
                "recovery": "repair the route shape, exact acquisition endpoint, and evidence join, then rerun the route-specific review",
            })
            review = review_rows.get(route_id, {})
            candidate_routes.append({
                "routeId": route_id,
                "status": "quarantined_candidate",
                "reason": str(review.get("reason") or review.get("missingEvidence") or str(exc)),
                "proofBundleIds": [f"proof-v5-{route_id}-{edge_id}" for edge_id in path_edge_ids],
            })
        if metrics is not None:
            metrics.add("projection", seconds=time.perf_counter() - projection_started, detail=route_id)
        projection_cache_updates[route_id] = {
            "digest": dependency_digest,
            "logicVersion": effective_logic_version(),
            "formal": originally_formal,
            "registryRoutes": registry_routes[route_start:],
            "traversalEdges": traversal_edges[edge_start:],
            "proofBundles": proof_bundles[proof_start:],
            "bindings": bindings[binding_start:],
            "candidateRoutes": candidate_routes[candidate_start:],
            "isolationRecords": isolation_records[isolation_start:],
        }
    sorted_isolations = sorted(
        isolation_records,
        key=lambda row: (row["routeId"], row.get("dependencies") or [], row.get("error") or ""),
    )
    for index, row in enumerate(sorted_isolations):
        row["isolationRecordId"] = f"candidate-isolation:{row['routeId']}:{index}"
    for candidate in candidate_routes:
        ids = [row["isolationRecordId"] for row in sorted_isolations if row["routeId"] == candidate["routeId"]]
        if ids:
            candidate["isolationRecordIds"] = ids
    return {
        "schema": "elden-ring-composable-acquisition-routes@1",
        "routes": registry_routes,
        "traversalEdges": sorted(traversal_edges, key=lambda row: row["edgeId"]),
        "proofBundles": sorted(proof_bundles, key=lambda row: row["proofBundleId"]),
        "acquisitionBindings": sorted(bindings, key=lambda row: row["bindingId"]),
        "candidateRoutes": sorted(candidate_routes, key=lambda row: row["routeId"]),
        "isolationRecords": sorted_isolations,
        "sourcePartitionFailures": {
            source_id: sorted(messages)
            for source_id, messages in sorted(getattr(lookup, "failures", {}).items())
        },
        "legacyRouteDispositions": sorted(dispositions, key=lambda row: row["routeId"]),
        "note": "V5 split traversal proof joined to exact local acquisition endpoints.",
    }


def project_graph(graph: dict[str, Any], routes: list[dict[str, Any]], acquisitions: dict[str, dict[str, Any]], candidates: dict[tuple[str, int], dict[str, Any]]) -> None:
    route_ids = {route["routeId"] for route in routes}
    graph["nodes"] = [
        node for node in graph.get("nodes", [])
        if not str(node.get("id", "")).startswith("composable_v5_endpoint_")
    ]
    graph["edges"] = [
        edge for edge in graph.get("edges", [])
        if V5_TAG not in (edge.get("tags") or [])
        and not str(edge.get("id", "")).startswith("composable_v5_")
    ]
    condition_ids = {
        condition.get("id")
        for condition in graph.get("conditions", [])
        if isinstance(condition, dict)
    }
    required_condition_ids = sorted(
        {
            required
            for route in routes
            for edge in route.get("traversalEdges", [])
            for required in edge.get("requires", [])
            if isinstance(required, str) and required
        }
    )
    for condition_id in required_condition_ids:
        if condition_id in condition_ids:
            continue
        label = condition_id.replace("_", " ").capitalize()
        graph.setdefault("conditions", []).append({
            "id": condition_id,
            "label": label,
            "hint": f"Composable V5 traversal prerequisite: {label}.",
        })
        condition_ids.add(condition_id)
    node_ids = {node.get("id") for node in graph.get("nodes", [])}
    edge_ids = {edge.get("id") for edge in graph.get("edges", [])}
    for route in routes:
        relation, endpoint = relation_endpoint(acquisitions, route)
        endpoint_id = route["endpointNodeId"]
        local_position = position(endpoint.get("position"))
        if local_position is None:
            raise ValueError(f"{route['routeId']}: endpoint has no position")
        if endpoint_id in node_ids:
            raise ValueError(f"{route['routeId']}: endpoint node collides with existing graph node")
        candidate = candidates.get((route["relationId"], route["endpointIndex"]), {})
        graph["nodes"].append({
            "id": endpoint_id,
            "label": f"{route['routeId']} exact physical endpoint",
            "kind": "acquisition_endpoint",
            "layer": route.get("layer", "surface"),
            "region": route.get("region", ""),
            "floor": endpoint.get("part"),
            "worldEpoch": route.get("worldEpoch", "base_surface"),
            "x": local_position["x"],
            "y": local_position["y"],
            "z": local_position["z"],
            "coordinateType": "local_acquisition_endpoint",
            "mapId": normal_map_id(endpoint.get("map")),
            "position": local_position,
            "endpointKind": endpoint.get("kind"),
            "endpointPart": endpoint.get("part"),
            "endpointEntityId": endpoint.get("entityId"),
            "projectionId": candidate.get("projectionId"),
            "verificationState": V5_GRAPH_STATUS,
            "sourceEvidence": [f"composable V5 route:{route['routeId']}", f"acquisition relation:{relation['id']}"],
        })
        node_ids.add(endpoint_id)
        for edge in route["traversalEdges"]:
            edge_id = edge["edgeId"]
            if edge_id in edge_ids:
                raise ValueError(f"duplicate graph edge id {edge_id}")
            source_ids = [atom["sourceId"] for atom in edge["proofAtoms"]]
            graph["edges"].append({
                "id": edge_id,
                "from": edge["fromNodeId"],
                "to": edge["toNodeId"],
                "mode": edge.get("instruction", "online directed traversal"),
                "cost": 1,
                "risk": 1,
                "direction": edge["direction"],
                "transitionType": "composable_traversal_v5",
                "mechanism": edge["mechanism"],
                "requires": list(edge.get("requires", [])),
                "sourceEvidence": [
                    f"composable V5 route:{route['routeId']}",
                    f"acquisition relation:{relation['id']}",
                    *[f"online source:{source_id}" for source_id in sorted(set(source_ids))],
                ],
                "verificationState": V5_GRAPH_STATUS,
                "routeEvidenceIds": [route["routeId"]],
                "acquisitionRelationId": relation["id"],
                "acquisitionEndpointIndex": route["endpointIndex"],
                "acquisitionEntityIds": list(route["entityIds"]),
                "tags": [V5_TAG],
            })
            edge_ids.add(edge_id)
    graph["nodes"] = sorted(graph.get("nodes", []), key=lambda node: str(node.get("id", "")))
    graph["edges"] = sorted(graph.get("edges", []), key=lambda edge: str(edge.get("id", "")))


def project_shared_graph(graph: dict[str, Any], shared: dict[str, Any], acquisitions: dict[str, dict[str, Any]]) -> None:
    """Project shared edges by reference so individual routes cannot acquire private copies.
    路线通过引用复用共用路段，避免逐条复制。
    """
    graph["nodes"] = [
        node for node in graph.get("nodes", [])
        if not (
            str(node.get("id", "")).startswith("shared_topology_endpoint_")
            or str(node.get("id", "")).startswith("shared_endpoint_")
        )
    ]
    graph["edges"] = [
        edge for edge in graph.get("edges", [])
        if SHARED_TAG not in (edge.get("tags") or [])
    ]
    node_ids = {node.get("id") for node in graph.get("nodes", [])}
    for scene in shared["scenes"]:
        for node in scene.get("nodes", []):
            node_id = node.get("nodeId")
            if not isinstance(node_id, str) or node_id in node_ids:
                continue
            relation_id = node.get("relationId")
            relation = acquisitions.get(relation_id) if relation_id else None
            endpoint = None
            if relation is not None:
                index = node.get("endpointIndex", 0)
                endpoints = relation.get("endpointInstances", [])
                if isinstance(index, int) and 0 <= index < len(endpoints):
                    endpoint = endpoints[index]
            if not isinstance(endpoint, dict):
                raise ValueError(f"shared node lacks exact local endpoint: {node_id}")
            local_position = position(endpoint.get("position"))
            if local_position is None:
                raise ValueError(f"shared node endpoint has no position: {node_id}")
            graph["nodes"].append({
                "id": node_id,
                "label": node.get("label") or scene.get("title") or node_id,
                "kind": node.get("kind", "acquisition_endpoint"),
                "layer": node.get("layer", "unknown"),
                "region": "",
                "floor": endpoint.get("part"),
                "worldEpoch": node.get("worldEpoch", "unknown"),
                "x": local_position["x"],
                "y": local_position["y"],
                "z": local_position["z"],
                "coordinateType": "local_acquisition_endpoint",
                "mapId": normal_map_id(endpoint.get("map")),
                "position": local_position,
                "endpointKind": endpoint.get("kind"),
                "endpointPart": endpoint.get("part"),
                "endpointEntityId": endpoint.get("entityId"),
                "verificationState": "shared_topology_v1_verified",
                "sourceEvidence": [f"shared topology scene:{scene['sceneId']}", f"acquisition relation:{relation_id}"],
                "tags": [SHARED_TAG],
            })
            node_ids.add(node_id)
    edge_ids = {edge.get("id") for edge in graph.get("edges", [])}
    for edge in shared["edges"]:
        edge_id = edge["edgeId"]
        if edge_id in edge_ids:
            continue
        graph["edges"].append({
            "id": edge_id,
            "from": edge["fromNodeId"],
            "to": edge["toNodeId"],
            "mode": edge.get("mechanism", "shared directed traversal"),
            "cost": 1,
            "risk": 1,
            "direction": edge["direction"],
            "transitionType": SHARED_TAG,
            "mechanism": edge["mechanism"],
            "requires": list(edge.get("requires", [])),
            "sourceEvidence": [f"shared topology edge:{edge_id}"],
            "verificationState": "shared_topology_v1_verified",
            "routeEvidenceIds": [],
            "tags": [SHARED_TAG],
        })
        edge_ids.add(edge_id)
    graph["nodes"] = sorted(graph.get("nodes", []), key=lambda node: str(node.get("id", "")))
    graph["edges"] = sorted(graph.get("edges", []), key=lambda edge: str(edge.get("id", "")))


def project_formal(
    formal: dict[str, Any],
    routes: list[dict[str, Any]],
    acquisitions: dict[str, dict[str, Any]],
    entities: dict[str, dict[str, Any]],
    shop_conditions: dict[str, dict[str, Any]],
    removed_route_ids: set[str] | None = None,
) -> None:
    route_ids = {route["routeId"] for route in routes}
    removed_route_ids = set(removed_route_ids or ())
    retained = [
        row for row in formal.get("records", [])
        if row.get("verification") != V5_STATUS
        and not (route_ids | removed_route_ids).intersection(set(row.get("routeEvidenceIds", [])))
    ]
    additions = []
    for route in routes:
        relation, endpoint = relation_endpoint(acquisitions, route)
        for entity_id in route["entityIds"]:
            entity = entities.get(entity_id)
            if entity is None:
                raise ValueError(f"formal V5 entity not in entity registry: {entity_id}")
            record = {
                "entityId": entity_id,
                "category": entity.get("category") or entity.get("kind") or "unknown",
                "kind": entity.get("kind") or entity.get("category") or "unknown",
                "relationId": relation["id"],
                "method": route["method"],
                "routeNodeId": route["endpointNodeId"],
                "evidenceCount": 1,
                "verification": V5_STATUS,
                "acquisitionEndpoint": {
                    "relationId": relation["id"],
                    "endpointIndex": route["endpointIndex"],
                    "routeNodeId": route["endpointNodeId"],
                    "mapId": normal_map_id(endpoint.get("map")),
                    "position": position(endpoint.get("position")),
                },
                "routeEvidenceIds": [route["routeId"]],
            }
            condition = relation.get("acquisitionCondition")
            if condition is None:
                condition = (shop_conditions.get(relation["id"]) or {}).get(
                    "acquisitionCondition"
                )
            if condition is not None:
                record["acquisitionCondition"] = condition
            additions.append(record)
    records = retained + additions
    formal["records"] = records
    formal["recordCount"] = len(records)
    formal["entityCount"] = len({row.get("entityId") for row in records})


def project_shared_formal(
    formal: dict[str, Any],
    shared: dict[str, Any],
    acquisitions: dict[str, dict[str, Any]],
    entities: dict[str, dict[str, Any]],
    shop_conditions: dict[str, dict[str, Any]],
) -> None:
    retained = [
        row for row in formal.get("records", [])
        if row.get("verification") != "shared_topology_v1_verified"
    ]
    additions = []
    for binding in shared["acquisitionBindings"]:
        relation = acquisitions[binding["relationId"]]
        endpoint = relation["endpointInstances"][binding["endpointIndex"]]
        entity = entities.get(binding["entityId"])
        if entity is None:
            raise ValueError(f"shared formal entity missing: {binding['entityId']}")
        record = {
            "entityId": binding["entityId"],
            "category": entity.get("category") or entity.get("kind") or "unknown",
            "kind": entity.get("kind") or entity.get("category") or "unknown",
            "relationId": relation["id"],
            "method": binding["method"],
            "routeNodeId": binding["routeNodeId"],
            "evidenceCount": 1,
            "verification": "shared_topology_v1_verified",
            "acquisitionEndpoint": {
                "relationId": relation["id"],
                "endpointIndex": binding["endpointIndex"],
                "routeNodeId": binding["routeNodeId"],
                "mapId": normal_map_id(endpoint.get("map")),
                "position": position(endpoint.get("position")),
            },
            "sharedSceneIds": [binding["sceneId"]],
            "sharedQueryIds": sorted(
                query["queryId"]
                for scene in shared["scenes"]
                for query in scene.get("queries", [])
                if query.get("entityId") == binding["entityId"]
            ),
        }
        condition = relation.get("acquisitionCondition")
        if condition is None:
            condition = (shop_conditions.get(relation["id"]) or {}).get(
                "acquisitionCondition"
            )
        if condition is not None:
            record["acquisitionCondition"] = condition
        additions.append(record)
    formal["records"] = retained + additions
    formal["recordCount"] = len(formal["records"])
    formal["entityCount"] = len({row.get("entityId") for row in formal["records"]})


_MASTER_RE = re.compile(r"^([a-z0-9_]+)-to-(M\d+):")


def master_from_projection_id(projection_id: str) -> tuple[str, str]:
    """Read the source map and basemap from a strict projection identifier. Reject guesses from
    tile prefixes.
    从符合格式的投影标识读取来源地图与底图，不能仅凭图块前缀猜测底图。
    """
    match = _MASTER_RE.match(str(projection_id))
    if not match:
        raise ValueError(f"projection identity carries no master: {projection_id!r}")
    return match.group(1), match.group(2)


def physical_key(game_world: dict[str, Any]) -> tuple | None:
    """Match map instances and exact world positions across registries that use different object
    identifiers.
    不同登记表的物件编号可能不同，因此要用地图实例与精确世界坐标匹配实物。
    """
    map_id = game_world.get("mapId")
    pos = game_world.get("position")
    if not map_id or not isinstance(pos, dict):
        return None
    try:
        return (
            str(map_id),
            round(float(pos["x"]), 3),
            round(float(pos["y"]), 3),
            round(float(pos["z"]), 3),
        )
    except (KeyError, TypeError, ValueError):
        return None


def authoritative_master_index(records: list[dict[str, Any]]) -> dict[tuple, dict[str, Any]]:
    """Index exact bindings by endpoint and reject contradictory basemaps for a single physical
    location.
    按终点索引精确绑定，同一位置若对应互相矛盾的底图就报错。
    """
    index: dict[tuple, dict[str, Any]] = {}
    for row in records:
        if row.get("bindingStatus") != "exact":
            continue
        game_world = row.get("gameWorld") or {}
        key = physical_key(game_world)
        if key is None:
            continue
        marker = row.get("marker") or {}
        anchor = row.get("anchor") or {}
        master = marker.get("master") or anchor.get("master")
        if not master:
            continue
        pixel = marker.get("pixel") or anchor.get("pixel")
        known = index.get(key)
        if known is not None and known["master"] != master:
            raise ValueError(
                f"anchor master conflict for {key}: "
                f"{known['source']} says {known['master']}, "
                f"{row.get('routeNodeId')} says {master}")
        index.setdefault(
            key, {"master": master, "pixel": pixel, "source": row.get("routeNodeId")})
    return index


def derive_anchor_master(
    anchor: dict[str, Any],
    game_world: dict[str, Any],
    index: dict[tuple, dict[str, Any]],
) -> str | None:
    """Prefer the declared basemap and verify it against any exact binding. Without either, retain
    local coordinates.
    优先采用声明的底图并与现有精确绑定交叉核对。两者都缺失时只保留本地坐标。
    """
    match = _MASTER_RE.match(str(anchor.get("projectionId", "")))
    key = physical_key(game_world)
    known = index.get(key) if key is not None else None
    if match:
        proj_map, master = match.group(1), match.group(2)
        map_id = game_world.get("mapId")
        if map_id and proj_map != map_id:
            raise ValueError(
                f"projection identity map instance {proj_map!r} does not match "
                f"endpoint map {map_id!r}")
        if known is not None and known["master"] != master:
            raise ValueError(
                f"anchor master conflict: projection identity says {master}, "
                f"authoritative binding {known['source']} says {known['master']}")
        return master
    if known is not None and known.get("pixel"):
        return known["master"]
    return None


def tile_calibrations() -> dict[str, dict[str, Any]]:
    """Keep approved transforms, deriving missing tiles only from exact local anchors.
    已核验的变换优先，缺失时只用该场景的精确地标重新拟合。
    """
    path = ENTITIES / "player-entity-map-projection-candidates.json"
    calibrations: dict[str, dict[str, Any]] = {}
    if path.is_file():
        payload = read_json(path)
        calibrations = {
            str(row["mapId"]): row
            for row in payload.get("calibrations", [])
            if isinstance(row, dict) and row.get("mapId") and row.get("master")
        }
    anchors_path = ENTITIES / "formal-map-anchor-index.json"
    if not anchors_path.is_file():
        return calibrations
    for map_id, row in display_calibrations(read_json(anchors_path)).items():
        calibrations.setdefault(map_id, row)
    return calibrations


PIXEL_RECONCILIATION_TOLERANCE = 1.0


def calibrated_projection(
    game_world: dict[str, Any],
    projection_id: str,
    pixel: dict[str, Any] | None,
    calibrations: dict[str, dict[str, Any]],
) -> tuple[str, dict[str, Any] | None]:
    """Recompute missing or inconsistent pixels from the endpoint's own calibrated tile, respecting
    the rounding tolerance.
    像素坐标缺失或偏差超过舍入容差时，按终点所属图块的校准值重新计算。
    """
    calibration = calibrations.get(str(game_world.get("mapId")))
    tile_pixel = project_pixel(calibration, game_world.get("position"))
    match = _MASTER_RE.match(str(projection_id))
    if match:
        if tile_pixel is None or not isinstance(pixel, dict):
            return projection_id, pixel
        identity_master = match.group(2)
        tile_master = calibration.get("master")
        if tile_master and identity_master != tile_master:
            raise ValueError(
                f"projection identity master {identity_master} disagrees with the "
                f"tile calibration master {tile_master} for {game_world.get('mapId')}")
        declared_x = pixel.get("x")
        declared_y = pixel.get("y")
        if not all(isinstance(value, (int, float)) for value in (declared_x, declared_y)):
            return projection_id, pixel
        if (abs(float(declared_x) - tile_pixel["x"]) <= PIXEL_RECONCILIATION_TOLERANCE
                and abs(float(declared_y) - tile_pixel["y"]) <= PIXEL_RECONCILIATION_TOLERANCE):
            return projection_id, pixel
        return (
            f"{game_world['mapId']}-to-{tile_master or identity_master}:"
            f"calibration-reconciled-from:{projection_id}",
            tile_pixel,
        )
    if calibration is None or tile_pixel is None:
        return projection_id, pixel
    return affine_label(game_world["mapId"], calibration["master"], calibration), tile_pixel


def reviewed_route_status() -> dict[str, str]:
    """Load review status per route. An unreadable ledger cannot justify removing any anchor.
    按路线读取复核状态。台账不可读时，没有依据撤下锚点。
    """
    try:
        payload = read_json(SEMANTIC_REVIEWS)
    except (OSError, TypeError, ValueError, json.JSONDecodeError):
        return {}
    rows = payload.get("reviews")
    if not isinstance(rows, list):
        return {}
    return {
        str(row.get("routeId")): str(row.get("reviewStatus"))
        for row in rows
        if isinstance(row, dict) and row.get("routeId")
    }


def orphaned_by_review(row: dict[str, Any], reviewed: dict[str, str]) -> bool:
    """Remove a binding only when every linked route was reviewed and none passed semantic
    verification.
    只有关联路线全部经过复核且均未通过语义验证时才移除绑定。
    """
    route_ids_of_row = [r for r in (row.get("routeIds") or []) if isinstance(r, str)]
    if not route_ids_of_row or not reviewed:
        return False
    statuses = [reviewed.get(route_id) for route_id in route_ids_of_row]
    if any(status is None for status in statuses):
        return False
    return all(status != "semantically_verified" for status in statuses)


def reconcile_exact_binding(row: dict[str, Any]) -> tuple[dict[str, Any], str | None]:
    """Remove a redundant or unevidenced marker. Preserve conflicting coordinates for manual
    review.
    标记与锚点的底图和像素都相同，或标记没有依据时，才删除标记。若证据相互矛盾，就保留两份坐标供复核。
    """
    if row.get("bindingStatus") != "exact" or not row.get("anchor") or not row.get("marker"):
        return row, None
    anchor, marker = row["anchor"], row["marker"]
    informative = any(marker.get(key) for key in ("sourceType", "precision", "projectionId"))
    same_geometry = (marker.get("pixel") == anchor.get("pixel")
                     and marker.get("master") == anchor.get("master"))
    if same_geometry or not informative:
        merged = dict(row)
        merged.pop("marker", None)
        merged["markerSupersededBy"] = "anchor"
        return merged, None
    return row, str(row.get("routeNodeId"))


def affine_label(map_id: str, master: str, calibration: dict[str, Any]) -> str:
    """Use six decimal places for tile transforms so readers can recompute the published pixel.
    图块的仿射系数保留六位小数，方便按公开公式复算像素位置。
    """
    sign_x = calibration.get("signX", 1)
    sign_z = calibration.get("signZ", -1)
    offset_x = float(calibration.get("offsetX", 0))
    offset_y = float(calibration.get("offsetY", 0))
    x_term = "x" if sign_x == 1 else ("-x" if sign_x == -1 else f"{sign_x}x")
    y_term = f"{offset_y:.6f}-z" if sign_z == -1 else f"{offset_y:.6f}+z"
    return (f"{map_id}-to-{master}:pixelX={x_term}"
            f"{'+' if offset_x >= 0 else '-'}{abs(offset_x):.6f};pixelY={y_term}")


def expected_occurrence_nodes() -> dict[str, str]:
    """Map each required node to the verified routes that justify its anchor.
    列出每个必要节点所依据的已验证路线，便于复核锚点。
    """
    try:
        evidence = read_json(OCCURRENCE_EVIDENCE)
        reviews = read_json(SEMANTIC_REVIEWS)
    except (OSError, TypeError, ValueError, json.JSONDecodeError):
        return {}
    verified = {
        str(row.get("routeId"))
        for row in (reviews.get("reviews") or [])
        if isinstance(row, dict) and row.get("reviewStatus") == "semantically_verified"
    }
    nodes: dict[str, str] = {}
    for row in evidence.get("routes") or []:
        if not isinstance(row, dict):
            continue
        node_id, route_id = row.get("routeNodeId"), row.get("routeId")
        if isinstance(node_id, str) and node_id and route_id in verified:
            nodes.setdefault(node_id, str(route_id))
    return nodes


def expected_shared_nodes() -> set[str]:
    """Include nodes from shared paths in the expected set even when their positions are missing.
    核对预期节点时也要包含共用路线引用的节点，即使暂时无法定位。
    """
    try:
        shared = read_json(SHARED_TOPOLOGY)
    except (OSError, TypeError, ValueError, json.JSONDecodeError):
        return set()
    nodes: set[str] = set()
    for scene in shared.get("scenes") or []:
        if not isinstance(scene, dict):
            continue
        for key in ("startNodeId", "endNodeId", "fromNodeId", "toNodeId"):
            if scene.get(key):
                nodes.add(scene[key])
        for node in scene.get("nodes") or []:
            if isinstance(node, str):
                nodes.add(node)
            elif isinstance(node, dict) and node.get("nodeId"):
                nodes.add(node["nodeId"])
        for edge in scene.get("edges") or []:
            if isinstance(edge, dict):
                for key in ("from", "to", "fromNodeId", "toNodeId"):
                    if edge.get(key):
                        nodes.add(edge[key])
        for query in scene.get("queries") or []:
            for key in ("startNodeId", "endNodeId"):
                if query.get(key):
                    nodes.add(query[key])
    nodes.discard(None)
    return nodes


def project_missing_anchors(anchors: dict[str, Any]) -> None:
    """Record why a required node lacks a position without inventing an anchor or overwriting an
    existing binding.
    必要节点缺少位置时，只记录缺失原因，保留已有绑定并避免虚构坐标。
    """
    expected = {node: [route_id] for node, route_id in expected_occurrence_nodes().items()}
    for node in expected_shared_nodes():
        expected.setdefault(node, [])
    present = {row.get("routeNodeId") for row in anchors.get("records", [])}
    additions = []
    for node_id, route_ids in sorted(expected.items()):
        if node_id in present:
            continue
        evidence_source = (f"occurrence route evidence:{route_ids[0]}" if route_ids
                           else "shared-topology scene node")
        additions.append({
            "routeNodeId": node_id,
            "bindingStatus": "missing",
            "routeIds": list(route_ids),
            "sourceEvidence": [evidence_source],
            "reason": ("expected by a semantically verified occurrence route"
                       if route_ids else
                       "expected by the shared-topology scenes")
                      + ", but no evidence-based position exists for this landmark (no native "
                        "named object and no approved manual placement), so no binding is claimed",
        })
        MISSING_ANCHORS_RECORDED.append(node_id)
    if additions:
        anchors["records"] = sorted(
            list(anchors.get("records", [])) + additions,
            key=lambda row: str(row.get("routeNodeId", "")))


def project_anchors(anchors: dict[str, Any], routes: list[dict[str, Any]], acquisitions: dict[str, dict[str, Any]], candidates: dict[tuple[str, int], dict[str, Any]], removed_route_ids: set[str] | None = None) -> None:
    route_ids = {route["routeId"] for route in routes} | set(removed_route_ids or ())
    reviewed = reviewed_route_status()
    retained = []
    dropped_by_review: list[str] = []
    for row in anchors.get("records", []):
        if (str(row.get("routeNodeId", "")).startswith("composable_v5_endpoint_")
                or route_ids.intersection(set(row.get("routeIds", [])))):
            continue
        if orphaned_by_review(row, reviewed):
            dropped_by_review.append(str(row.get("routeNodeId")))
            continue
        retained.append(row)
    if dropped_by_review:
        # Keep diagnostics in the build summary to preserve the metric and artifact schemas.
        # 将诊断信息写入构建摘要，保留指标和产物的既有字段结构。
        ANCHORS_DROPPED_BY_REVIEW.extend(dropped_by_review)
    additions = []
    master_index = authoritative_master_index(retained)
    calibrations = tile_calibrations()
    for route in routes:
        relation, endpoint = relation_endpoint(acquisitions, route)
        candidate = candidates.get((route["relationId"], route["endpointIndex"]), {})
        pixel = candidate.get("pixelPosition") or route.get("pixelPosition")
        projection_id = candidate.get("projectionId") or route.get("projectionId")
        if not projection_id:
            raise ValueError(f"{route['routeId']}: projectionId missing")
        game_world = {
            "mapId": normal_map_id(endpoint.get("map")),
            "coordinateSpace": "game_world_xyz",
            "entityType": endpoint.get("kind") or "endpoint",
            "endpointEntityId": endpoint.get("entityId"),
            "part": endpoint.get("part"),
            "position": position(endpoint.get("position")),
        }
        # Resolve incomplete projections from the endpoint's own calibration. Adjacent tiles may
        # use different transforms.
        # 投影信息不完整时只采用终点所在图块的校准值，因为相邻图块的变换可能不同。
        projection_id, pixel = calibrated_projection(
            game_world, projection_id, pixel if isinstance(pixel, dict) else None, calibrations)
        if not isinstance(pixel, dict) or not all(axis in pixel for axis in ("x", "y")):
            raise ValueError(f"{route['routeId']}: exact local projection pixelPosition missing")
        master = derive_anchor_master(
            {"projectionId": projection_id}, game_world, master_index)
        additions.append({
            "routeNodeId": route["endpointNodeId"],
            "bindingStatus": "exact",
            "anchor": {
                "id": f"local-projection:{route['endpointNodeId']}",
                "name": f"{route['routeId']} exact physical endpoint",
                "category": "acquisition_endpoint",
                "sourceType": "local_game_projection",
                "projectionId": projection_id,
                # Preserve the formula as evidence until a trusted basemap establishes a drawable
                # point.
                # 先保留公式供核查，确定可信底图后才能标出位置。
                "precision": "point" if master else "uncalibrated",
                "pixel": {"x": pixel["x"], "y": pixel["y"]},
                **({"master": master} if master else {}),
            },
            "gameWorld": game_world,
            "sourceEvidence": [
                f"acquisition relation:{relation['id']}",
                f"composable V5 route:{route['routeId']}",
                f"local endpoint:{route['relationId']}:{route['endpointIndex']}",
            ],
            "routeIds": [route["routeId"]],
        })
    anchors["records"] = sorted(retained + additions, key=lambda row: str(row.get("routeNodeId", "")))


def project_shared_anchors(
    anchors: dict[str, Any],
    shared: dict[str, Any],
    acquisitions: dict[str, dict[str, Any]],
) -> None:
    shared_node_ids = {
        node.get("nodeId")
        for scene in shared["scenes"]
        for node in scene.get("nodes", [])
        if isinstance(node.get("nodeId"), str)
    }
    retained = [
        row for row in anchors.get("records", [])
        if (
            row.get("routeNodeId") not in shared_node_ids
            and not str(row.get("routeNodeId", "")).startswith("shared_endpoint_")
        )
    ]
    additions = []
    master_index = authoritative_master_index(retained)
    calibrations = tile_calibrations()
    for scene in shared["scenes"]:
        for node in scene.get("nodes", []):
            node_id = node.get("nodeId")
            relation_id = node.get("relationId")
            relation = acquisitions.get(relation_id)
            if not isinstance(relation, dict):
                continue
            endpoint = relation["endpointInstances"][node.get("endpointIndex", 0)]
            pixel = node.get("pixelPosition")
            # Keep a locally positioned merchant searchable even when no map pixel is available.
            # 已知商人的本地位置但缺少底图像素时，保留搜索入口并标明只有本地坐标。
            anchor = {
                "id": f"shared-local-only:{node_id}",
                "name": node.get("label") or scene.get("title") or node_id,
                "category": "acquisition_endpoint",
                "sourceType": "local_game_projection",
                "projectionId": "unprojected-local-coordinate",
                "precision": "local_coordinate_only",
            }
            if isinstance(pixel, dict) and all(axis in pixel for axis in ("x", "y")):
                anchor["precision"] = "point"
                anchor["pixel"] = {"x": pixel["x"], "y": pixel["y"]}
            game_world = {
                "mapId": normal_map_id(endpoint.get("map")),
                "coordinateSpace": "game_world_xyz",
                "entityType": endpoint.get("kind") or "endpoint",
                "endpointEntityId": endpoint.get("entityId"),
                "part": endpoint.get("part"),
                "position": position(endpoint.get("position")),
            }
            projection_id, calibrated_pixel = calibrated_projection(
                game_world, node.get("projectionId") or "unprojected-local-coordinate",
                pixel if isinstance(pixel, dict) else None, calibrations)
            if calibrated_pixel is not None and _MASTER_RE.match(projection_id):
                anchor.update(projectionId=projection_id, pixel=calibrated_pixel,
                              master=master_from_projection_id(projection_id)[1], precision="point")
            # Check the projection against the exact binding for the same endpoint before accepting
            # the basemap.
            # 确定底图前，先用同一终点的精确绑定核对投影结果。
            binding = master_index.get(physical_key(game_world))
            anchor_master = derive_anchor_master(anchor, game_world, master_index)
            if binding is not None and binding.get("pixel"):
                anchor["master"] = binding["master"]
                anchor["pixel"] = dict(binding["pixel"])
                anchor["precision"] = "point"
                # Store provenance separately so the calibration formula remains available for
                # independent checks.
                # 将来源单独保存在另一字段，保留完整校准公式供独立复算。
                anchor["authoritativeBindingSource"] = str(binding.get("source"))
                calibration = calibrations.get(str(game_world.get("mapId")))
                derived_pixel = project_pixel(calibration, game_world.get("position"))
                if derived_pixel is not None:
                    anchor["pixel"] = derived_pixel
                    anchor["projectionId"] = affine_label(
                        str(game_world.get("mapId")),
                        str(calibration.get("master") or binding["master"]), calibration)
                    ANCHOR_PIXELS_REDERIVED.append(str(node_id))
                else:
                    anchor["projectionId"] = f"authoritative-binding:{binding['source']}"
                anchor["id"] = f"shared-authoritative-binding:{node_id}"
            elif anchor_master is not None:
                anchor["master"] = anchor_master
            additions.append({
                "routeNodeId": node_id,
                "bindingStatus": "exact",
                "anchor": anchor,
                "gameWorld": game_world,
                "sourceEvidence": [
                    f"shared topology scene:{scene['sceneId']}",
                    f"acquisition relation:{relation_id}",
                ],
                "routeIds": [],
                "sharedQueryIds": [
                    query["queryId"] for query in scene.get("queries", [])
                    if query.get("endNodeId") == node_id
                ],
            })
    anchors["records"] = sorted(retained + additions, key=lambda row: str(row.get("routeNodeId", "")))


def rebuild_player_and_packages() -> None:
    commands = [
        [sys.executable, "cartography.acquisition.catalog"],
        [sys.executable, "cartography.acquisition.database",
         "--out", str(ROOT / ".local-work/read-model/player-entity-read-model.sqlite3")],
        [sys.executable, "cartography.evidence.build"],
    ]
    package_dir = ROOT / "data/v1/packages"
    generated_at = read_json(package_dir / "manifest.json")["generatedAt"]
    commands.append([
        sys.executable, "cartography.geometry.packages",
        "--graph", str(GRAPH), "--out", str(package_dir), "--generated-at", generated_at,
    ])
    for command in commands:
        started = time.perf_counter()
        result = subprocess.run(
            [command[0], "-I", "-B", "-X", "utf8", "-m", *command[1:]], cwd=ROOT, text=True, encoding="utf-8",
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        )
        if BUILD_METRICS is not None:
            BUILD_METRICS.add("projection", seconds=time.perf_counter() - started, detail=Path(command[1]).name)
        if result.returncode:
            raise RuntimeError(f"projection command failed: {' '.join(command)}\n{result.stdout}")
        command_name = Path(command[1]).name
        if command_name == "cartography.acquisition.database":
            failpoint("after-database-generation")


def previous_outputs_match(catalog_digest: str) -> bool:
    if not EXECUTION_METRICS.is_file():
        return False
    previous = read_json(EXECUTION_METRICS)
    if previous.get("catalogInputs") != catalog_digest:
        return False
    files = {}
    for name in runtime_snapshot_targets():
        path = ROOT / name
        if not path.is_file():
            return False
        files[name] = {"sha256": sha256_file(path)}
    return snapshot_content_id(files) == previous.get("snapshotId")


def catalog_inputs_digest() -> str:
    # Exclude generated catalogs. Otherwise the first build would invalidate itself.
    # 排除本轮生成的目录，否则初次制作会使下次缓存失效。
    generated = {REGISTRY, FORMAL, ANCHORS, ENTITIES / "player-entity-index.json",
                 ENTITIES / "route-display-geometry-v1.json"}
    inputs = [ROOT / ".local-work/central-integration/native-facts.json",
              ROOT / "data/v1/zh-cn/official-zh-mapping.json", *ENTITIES.glob("*.json")]
    return content_digest({path.relative_to(ROOT).as_posix(): sha256_file(path)
                      for path in inputs if path not in generated and path.is_file()})


def build(program_version: str, tool_version: str) -> dict[str, Any]:
    global BUILD_METRICS
    BUILD_METRICS = ExecutionMetrics()
    game_snapshot_root()
    subprocess.run([sys.executable, "-I", "-B", "-X", "utf8", "-m", "cartography.evidence.native"],
                   cwd=ROOT, check=True)
    isolation = ROOT / ".local-work/central-integration/batch-isolation.json"
    routes = iter_routes(report=isolation)
    review_rows = semantic_review()
    route_ids = {
        route["routeId"] for route in routes
        if isinstance(route, dict) and isinstance(route.get("routeId"), str)
    }
    unknown_review_ids = set(review_rows) - route_ids
    missing_review_ids = route_ids - set(review_rows)
    invalid_statuses = {
        route_id: row.get("status")
        for route_id, row in review_rows.items()
        if row.get("status") not in {"candidate", "verified", "repaired"}
    }
    for route in routes:
        if route.get("_integrationConflict"):
            review_rows[route["routeId"]] = {"status": "candidate", "reason": route["_integrationConflict"]}
    candidate_ids = {
        route_id for route_id in route_ids
        if route_id in missing_review_ids
        or route_id not in review_rows
        or review_rows[route_id].get("status") == "candidate"
        or route_id in invalid_statuses
    }
    for route_id in missing_review_ids:
        review_rows[route_id] = {
            "status": "candidate",
            "reason": "No review record exists for this declaration; isolated pending route-specific review.",
        }
    for route_id, status in invalid_statuses.items():
        review_rows[route_id] = {
            **review_rows[route_id],
            "status": "candidate",
            "reason": f"Unknown review status {status!r}; isolated pending a valid route-specific decision.",
        }
    acquisition_payload = read_json(ACQUISITIONS)
    acquisitions = {row.get("id"): row for row in acquisition_payload.get("relations", []) if row.get("id")}
    entities = {row.get("id"): row for row in read_json(ENTITY_REGISTRY).get("entities", []) if row.get("id")}
    shop_conditions = {
        row.get("relationId"): row
        for row in read_json(MATERIAL_SHOP_BATCH).get("canonicalShopRelations", [])
        if row.get("relationId")
    }
    lookup = block_lookup(BUILD_METRICS)
    source_digest_parts: dict[str, list[dict[str, Any]]] = {}
    for (source_id, text), row in lookup.items():
        source_digest_parts.setdefault(source_id, []).append({
            "text": content_digest(text),
            "manifestSha256": row.get("sha256"),
        })
    for source_id, failures in lookup.failures.items():
        source_digest_parts.setdefault(source_id, []).append({"failures": sorted(failures)})
    source_digests = {
        source_id: content_digest(sorted(parts, key=lambda value: content_digest(value)))
        for source_id, parts in sorted(source_digest_parts.items())
    }
    frozen_payload = read_json(FROZEN_FACTS)
    frozen_rows = {
        row.get("routeId"): row
        for row in frozen_payload.get("routes", [])
        if isinstance(row, dict) and row.get("routeId")
    }
    dependency_manifest = build_dependency_manifest(
        routes,
        review_rows=review_rows,
        frozen_rows=frozen_rows,
        source_digests=source_digests,
        acquisitions=acquisitions,
        global_digests={
            "candidateRegistry": content_digest(read_json(CANDIDATES)),
            "dispositions": content_digest(read_json(DISPOSITIONS)),
            "sharedTopology": content_digest(read_json(SHARED_TOPOLOGY)),
            "centralInputs": content_digest(read_json(ROOT / "data/v1/central-integration/input-provenance.json")),
            "centralReviews": content_digest(read_json(ROOT / "data/v1/central-integration/adjudications.json")),
            "runtimeAcquisitionContext": content_digest({
                "schema": "elden-ring-routing-acquisition-context@1",
                "endpointIdentity": "registered-identity-v1",
                "routeBinding": "relation-plus-physical-key-v1",
            }),
        },
        logic_version=effective_logic_version(),
    )
    previous_dependency = {}
    if DEPENDENCY_MANIFEST.is_file():
        try:
            previous_dependency = read_json(DEPENDENCY_MANIFEST)
        except (OSError, TypeError, ValueError, json.JSONDecodeError):
            previous_dependency = {}
    dependency_plan = incremental_plan(previous_dependency, dependency_manifest)
    projection_cache: dict[str, dict[str, Any]] = {}
    if PROJECTION_CACHE.is_file():
        try:
            projection_payload = read_json(PROJECTION_CACHE)
            if projection_payload.get("schema") == "elden-ring-v5-projection-cache@1":
                projection_cache = projection_payload.get("routes", {})
        except (OSError, TypeError, ValueError, json.JSONDecodeError):
            projection_cache = {}
    formal_routes, frozen_revoked_ids, frozen_errors = qualify_formal_routes(
        routes,
        review_rows,
        acquisitions,
        metrics=BUILD_METRICS,
        dependency_manifest=dependency_manifest,
        dependency_plan=dependency_plan,
    )
    candidate_ids.update(frozen_revoked_ids)
    candidates = candidate_by_key()
    shared_document = shared_topology_document()
    with BUILD_METRICS.timed("projection", detail="shared-topology"):
        shared = build_shared_projection(shared_document, acquisitions, lookup)
    disposition_payload = read_json(DISPOSITIONS)
    if disposition_payload.get("schema") != "elden-ring-composable-route-v5-dispositions@1":
        raise ValueError(f"unexpected V5 disposition schema: {disposition_payload.get('schema')!r}")
    dispositions = disposition_payload.get("records")
    if not isinstance(dispositions, list):
        raise ValueError("V5 disposition records must be a list")
    projection_cache_updates: dict[str, dict[str, Any]] = {}
    registry = build_registry(
        routes,
        acquisitions,
        lookup,
        dispositions,
        formal_route_ids={route["routeId"] for route in formal_routes},
        review_rows=review_rows,
        metrics=BUILD_METRICS,
        projection_cache=projection_cache,
        dependency_manifest=dependency_manifest,
        dependency_plan=dependency_plan,
        projection_cache_updates=projection_cache_updates,
    )
    published_route_ids = {row["routeId"] for row in registry["routes"]}
    build_revoked_ids = {
        route["routeId"] for route in formal_routes
        if route["routeId"] not in published_route_ids
    }
    candidate_ids.update(build_revoked_ids)
    active_formal_routes = [
        route for route in formal_routes
        if route["routeId"] in published_route_ids
    ]
    registry["sharedTopology"] = shared
    # Multiple candidate records can refer to one declaration.
    # 同一条声明可以对应多份候选记录，两种计数分别保留。
    registry["reviewAccounting"] = {
        "declarationCount": len(route_ids),
        "formalRouteCount": len(active_formal_routes),
        "candidateRouteCount": len(registry["candidateRoutes"]),
        "candidateDeclarationCount": len(candidate_ids),
        "missingReviewRouteIds": sorted(missing_review_ids),
        "invalidReviewStatuses": invalid_statuses,
        "unknownReviewRouteIds": sorted(unknown_review_ids),
        "frozenRevokedRouteIds": sorted(frozen_revoked_ids),
        "frozenRevocationErrors": frozen_errors,
        "buildRevokedRouteIds": sorted(build_revoked_ids),
    }
    graph = read_json(GRAPH)
    central_review = read_json(ROOT / "data/v1/central-integration/adjudications.json")
    central_conditions = central_review.get("conditions", [])
    condition_ids = {r["id"] for r in central_conditions}
    graph["conditions"] = [r for r in graph.get("conditions", []) if r["id"] not in condition_ids] + central_conditions
    withdrawn_edges = {eid for r in central_review.get("withdrawals", []) for eid in r.get("edgeIds", [])}
    graph["edges"] = [e for e in graph["edges"] if e["id"] not in withdrawn_edges]
    with BUILD_METRICS.timed("projection", detail="graph"):
        project_graph(graph, active_formal_routes, acquisitions, candidates)
        project_shared_graph(graph, shared, acquisitions)
    formal = read_json(FORMAL)
    withdrawn_routes = {r["routeId"] for r in central_review.get("withdrawals", [])}
    formal["records"] = [r for r in formal["records"] if not withdrawn_routes.intersection(r.get("routeEvidenceIds", []))]
    with BUILD_METRICS.timed("projection", detail="formal"):
        project_formal(
            formal,
            active_formal_routes,
            acquisitions,
            entities,
            shop_conditions,
            removed_route_ids=route_ids,
        )
        project_shared_formal(formal, shared, acquisitions, entities, shop_conditions)
    anchors = read_json(ANCHORS)
    with BUILD_METRICS.timed("projection", detail="anchors"):
        project_anchors(
            anchors,
            active_formal_routes,
            acquisitions,
            candidates,
            removed_route_ids=route_ids,
        )
        project_shared_anchors(anchors, shared, acquisitions)
    # Consolidate duplicate marker and anchor positions, reporting conflicting pairs for review.
    # 合并重复的标记和锚点位置，把互相矛盾的坐标对列入复核清单。
    _reconciled: list[dict[str, Any]] = []
    for _row in anchors.get("records", []):
        _merged, _conflict = reconcile_exact_binding(_row)
        _reconciled.append(_merged)
        if _conflict:
            ANCHOR_CARRIER_CONFLICTS.append(_conflict)
    anchors["records"] = _reconciled
    # Account for every required node by recording any remaining location gaps with their reasons.
    # 为剩余的定位缺项逐条登记原因，确保每个必要节点都可追查。
    project_missing_anchors(anchors)
    # A cached route alone cannot vouch for the catalog, its source data or the package files.
    # 路线缓存命中后，必须同时核对目录输入及上一轮实际产出的所有文件。
    projections = ((REGISTRY, registry), (GRAPH, graph), (FORMAL, formal), (ANCHORS, anchors))
    catalog_digest = catalog_inputs_digest()
    unchanged = (
        not any(dependency_plan.get(key) for key in (
            "changedRouteIds", "deletedRouteIds", "changedSourceIds", "changedGlobalInputs",
        ))
        and all(path.is_file() and path.read_bytes() ==
                (json.dumps(document, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
                for path, document in projections)
        and previous_outputs_match(catalog_digest)
    )
    if not unchanged:
        for path, document in projections:
            write(path, document)
        rebuild_player_and_packages()
    snapshot_started = time.perf_counter()
    snapshot = emit_runtime_snapshot(program_version, tool_version)
    BUILD_METRICS.add("container_write", seconds=time.perf_counter() - snapshot_started, detail="artifact-candidate-stage")
    write_json_atomic(DEPENDENCY_MANIFEST, dependency_manifest)
    write_json_atomic(
        PROJECTION_CACHE,
        {
            "schema": "elden-ring-v5-projection-cache@1",
            "logicVersion": effective_logic_version(),
            "routes": {key: projection_cache_updates[key] for key in sorted(projection_cache_updates)},
        },
    )
    write_json_atomic(
        EXECUTION_METRICS,
        BUILD_METRICS.report(
            plan=dependency_plan,
            extra={
                "snapshotId": snapshot["snapshotId"],
                "catalogInputs": catalog_digest,
                "routeCount": len(routes),
                "formalRouteCount": len(active_formal_routes),
                "candidateCount": len(candidate_ids),
                "noOpFastPath": unchanged,
            },
        ),
    )
    result = {
        "routes": len(active_formal_routes),
        "candidates": len(candidate_ids),
        "edges": len(registry["traversalEdges"]),
        "bindings": len(registry["acquisitionBindings"]),
        "sharedScenes": len(shared["scenes"]),
        "sharedEdges": len(shared["edges"]),
        "sharedQueries": sum(len(scene["queries"]) for scene in shared["scenes"]),
        "snapshotId": snapshot["snapshotId"],
        "candidateManifest": f"{snapshot['generationPath']}/{CANDIDATE_NAME}",
        "qualificationCount": BUILD_METRICS.counts["qualification"],
        "qualificationCacheHits": BUILD_METRICS.cache_hits,
        "projectionCacheHits": BUILD_METRICS.projection_cache_hits,
        "projectionCacheMisses": BUILD_METRICS.projection_cache_misses,
        "sourceReadCount": BUILD_METRICS.counts["source_read"],
        "sourceParseCount": BUILD_METRICS.counts["source_parse"],
        "projectionCount": BUILD_METRICS.counts["projection"],
        "containerWriteCount": BUILD_METRICS.counts["container_write"],
        "noOpFastPath": unchanged,
        "affectedRouteCount": len(dependency_plan["changedRouteIds"]),
        "unaffectedRouteCount": len(dependency_plan["unaffectedRouteIds"]),
        "anchorsDroppedByReview": sorted(set(ANCHORS_DROPPED_BY_REVIEW)),
        "missingAnchorsRecorded": sorted(set(MISSING_ANCHORS_RECORDED)),
        "anchorPixelsRederived": sorted(set(ANCHOR_PIXELS_REDERIVED)),
        "anchorCarrierConflicts": sorted(set(ANCHOR_CARRIER_CONFLICTS)),
        "executionMetrics": str(EXECUTION_METRICS.relative_to(ROOT)).replace("\\", "/"),
    }
    BUILD_METRICS = None
    return result
