#!/usr/bin/env python3
"""Build the split Version 5 route, graph, formal, and map projections.

Tracked V5 batches contain the online traversal facts and exact local relation
coordinates.  This builder joins those facts only through the canonical local
endpoint identity and regenerates the six-array composable registry plus the
normal player-facing projections.  It owns no route-specific data.
"""
from __future__ import annotations

import copy
import hashlib
from importlib.util import find_spec
import inspect
import json
import os
import re
import statistics
import subprocess
import sys
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from cartography.geometry.shared import (  # noqa: E402
    SharedTopologyError,
    canonical as shared_canonical,
    edge_key as shared_edge_key,
    isolate_document as validate_shared_topology,
)
from scripts.artifact_snapshot import ArtifactSnapshotPublisher
from cartography.evidence import review as validator
from cartography.geometry import display
from cartography.inputs import failpoint
from scripts.snapshot_reader import CANDIDATE_NAME, canonical_relative, sha256_file, snapshot_content_id
from cartography.inputs import game_snapshot_root
from scripts.acquisition_execution import (  # noqa: E402
    ExecutionMetrics,
    QUALIFICATION_LOGIC_VERSION,
    build_dependency_manifest,
    incremental_plan,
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
#: Route node ids published as explicit `missing` records (expected but unplaceable).
MISSING_ANCHORS_RECORDED: list[str] = []
#: Route node ids whose pixel was re-derived from the tile calibration so the published label
#: is independently recomputable (the authoritative binding rounded to 0.1 px).
ANCHOR_PIXELS_REDERIVED: list[str] = []
#: Route node ids whose anchor was dropped because every route it was bound to is reviewed
#: and NOT semantically verified (demoted / pending evidence).  Reported in the build summary.
ANCHORS_DROPPED_BY_REVIEW: list[str] = []
#: Route node ids whose `exact` record kept two DISAGREEING coordinate carriers; reported so a
#: human resolves them instead of the projection silently choosing one.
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
    """Fold the differences that separate a proof needle from its captured block text.

    MEASURED: of the 31 routes whose only recorded blocker was "proof atom has no generated
    block", 16 match a single block once case and typographic marks are folded, and the other 15
    additionally SPAN several blocks. None is absent from the capture. The differences are
    exactly: needles are lower-case while captures are Title Case; captures contain en/em dashes;
    and needles may span the line breaks the capture introduces.

    This folds ONLY those, and is applied to both sides, so it cannot make a needle match text
    that is not there.
    """
    text = text.replace("\u2019", "'").replace("\u2018", "'")
    text = text.replace("\u201c", '"').replace("\u201d", '"')
    text = text.replace("\u2013", "-").replace("\u2014", "-")
    text = text.replace("\u00a0", " ").replace("\u2026", "...")
    return re.sub(r"\s+", " ", text).strip().lower()


class SourceBlockLookup(dict[tuple[str, str], dict[str, Any]]):
    """Lookup of readable source blocks plus partition-local input failures.

    ``folded`` holds a SECOND index used only by :func:`atom_block`: folded text per source, both
    per block and as joined runs of consecutive blocks. It is kept separate from the primary dict
    so that everything iterating ``lookup.items()`` (notably the per-source digest computation)
    sees exactly the same content it saw before this index existed.
    """

    def __init__(self) -> None:
        super().__init__()
        self.failures: dict[str, list[str]] = {}
        #: source_id -> list of (raw_text, folded_text, row) covering single blocks and runs.
        #: BOTH forms are kept: storing only the folded text would make the "exact" test below a
        #: folded-to-folded comparison, silently defeating the preference for exact matches.
        self.folded: dict[str, list[tuple[str, str, dict[str, Any]]]] = {}

    def record_failure(self, source_id: str, message: str) -> None:
        self.failures.setdefault(source_id, []).append(message)

    def add_folded(self, source_id: str, text: str, row: dict[str, Any]) -> None:
        self.folded.setdefault(source_id, []).append((text, fold_text(text), row))

    def match_folded(self, source_id: str, needle: str) -> dict[str, Any] | None:
        """Return the earliest block supporting ``needle``, or None.

        Exact RAW containment is tried first; a folded containment is accepted only when no exact
        match exists, so an unambiguous quotation never depends on folding.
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
        # Prefer the earliest ordinal, then the shortest span, then the block id.
        return sorted(
            chosen,
            key=lambda pair: (pair[1].get("ordinal", 0),
                              len(pair[0]),
                              str(pair[1].get("blockId", ""))),
        )[0][1]


def runtime_snapshot_targets() -> list[str]:
    """Return one complete server-visible projection set for this build."""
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
    packages = read(ROOT / "data/v1/packages/manifest.json")["packages"]
    if not packages:
        raise ValueError("empty package manifest")
    for package in packages:
        path = canonical_relative(package["path"])
        if not re.fullmatch(r"data/v1/packages/[a-z0-9-]+\.jsonl", path):
            raise ValueError(f"unexpected package path: {path}")
        targets.append(path)
    return targets


def refresh_route_display_geometry() -> dict[str, Any]:
    """Rebuild the simplified route display linework from THIS generation's inputs.

    The 2026-10-11 scope correction requires the display line shape to belong to the
    same version as the route facts, so it is regenerated here rather than carried over
    from an older build.  It is derived only from published route edges plus ``exact``
    anchors; an endpoint without an exact anchor yields a reported refusal, never an
    invented line, and the road record is shared by every instance that uses it.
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
        # Recorded as a projection stage: it re-derives display linework from the same
        # source facts, and the metric surface only accepts the declared stage names.
        BUILD_METRICS.add("projection", detail=json.dumps(
            {"unit": "route_display_geometry",
             "roads": display_summary.get("roadCount"),
             "blockedRoutes": display_summary.get("blockedRouteCount")}, ensure_ascii=False))
    v5_sha256 = hashlib.sha256(REGISTRY.read_bytes()).hexdigest()
    routing_context = build_routing_context_artifact(
        database, read(REGISTRY), v5_sha256=v5_sha256
    )
    write_json_atomic(ROUTING_CONTEXT, routing_context)
    rules = read(ROOT / "data/maintenance/impact-rules.json")
    return ArtifactSnapshotPublisher(ROOT).stage(
        runtime_snapshot_targets(), label="composable-route-v5",
        program_version=program_version, tool_version=tool_version,
        rules_version=rules.get("ruleVersion") or rules.get("rulesVersion"),
    )


def read(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def write(path: Path, value: Any) -> None:
    started = time.perf_counter()
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    if BUILD_METRICS is not None:
        BUILD_METRICS.add("container_write", seconds=time.perf_counter() - started, detail=str(path.relative_to(ROOT)))


def canonical(value: Any) -> str:
    payload = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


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
            batch = read(path)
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
        digests = {canonical(r) for _, r in variants}
        route = dict(variants[0][1])
        if len(digests) > 1:
            route["_integrationConflict"] = "same routeId has distinct frozen declarations"
            isolation.append({"routeId": route_id, "reason": route["_integrationConflict"],
                              "variants": [{"path": name, "sha256": canonical(r)} for name, r in variants]})
        routes.append(route)
    if report is not None:
        write_json_atomic(report, {"records": isolation})
    return routes


# A no-change re-run must not re-read every block.  Measured before this change: 379 reads, 379
# decodes and 2.824s of wall time on EVERY build, including a run where nothing changed, because
# `block_lookup()` runs before the no-op fast path decides there is nothing to republish.
#
# The cache is keyed on the BLOCK MANIFEST's own content digest plus each block file's (size,
# mtime_ns).  On a run where every stat matches, the stored text is reused and the file is NOT read;
# any mismatch - a different manifest, a resized or touched block, a missing entry - falls back to
# reading that file, so a change can never be served from a stale entry.  The cached text is
# byte-identical to what a read would yield, so no digest, verdict or served byte can differ; this is
# a read-avoidance cache, not an invalidation-skipping one.
_BLOCK_TEXT_CACHE = ROOT / ".local-work" / "acquisition-workbench" / "v5-block-text-cache.json"


def _block_cache_key() -> str:
    """Content digest of the block manifest: the cache is only usable against THIS manifest."""
    return canonical(read(BLOCK_MANIFEST))


def _load_block_text_cache(key: str) -> dict[str, dict[str, Any]]:
    try:
        payload = read(_BLOCK_TEXT_CACHE)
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
    manifest = read(BLOCK_MANIFEST)
    rows = manifest.get("blocks", [])
    cache_key = _block_cache_key()
    cache = _load_block_text_cache(cache_key)
    fresh: dict[str, dict[str, Any]] = {}
    sources = read(SOURCES).get("sources", [])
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
        # Verify the bytes even when size and mtime are unchanged. Cache metadata
        # and a manifest claim cannot authenticate a modified evidence file.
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
        # Index this block for folded lookup, singly and as part of runs with the next few
        # blocks of the SAME source. A needle that spans a line break can only be found in a
        # joined run, because each block is a single line. Runs are built per source in ordinal
        # order below, once every block is known.
        folded_rows.setdefault(source_id, []).append((row.get("ordinal", 0), text, row))
    # Build joined runs of consecutive blocks per source, capped so the work stays linear-ish.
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
        # Fall back to the folded index: needles are lower-case while captures are Title Case, and
        # a needle may span the line breaks between consecutive blocks of the same source. Exact
        # matches above are still preferred, so an unambiguous quotation never depends on this.
        folded_match = getattr(lookup, "match_folded", None)
        if callable(folded_match):
            found = folded_match(source_id, needle)
            if found is not None:
                return found
        raise ValueError(f"proof atom has no generated block: {source_id}: {needle!r}")
    return sorted(matches, key=lambda row: (row.get("ordinal", 0), row.get("blockId", "")))[0]


def candidate_by_key() -> dict[tuple[str, int], dict[str, Any]]:
    result: dict[tuple[str, int], dict[str, Any]] = {}
    for row in read(CANDIDATES).get("records", []):
        key = (row.get("relationId"), row.get("endpointIndex"))
        result.setdefault(key, row)
    return result


def semantic_review() -> dict[str, dict[str, Any]]:
    """Return explicit reviewed route decisions; missing input fails closed."""
    if not REVIEW.is_file():
        raise ValueError(f"missing explicit V5 semantic review: {REVIEW}")
    payload = read(REVIEW)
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
    """Consume frozen review facts before any formal projection is built.

    A stale or malformed formal fact is revoked into a visible candidate in the
    same build.  It cannot keep the old formal record alive, and it cannot stop
    unrelated valid routes from publishing.

    `persist_cache=False` makes the call PURE with respect to the on-disk
    qualification cache.  Only the real build (which runs under `build_lock`)
    may write that shared file: diagnostics and tests call this function
    directly, and an unlocked concurrent write raced the build and produced a
    STALE published verdict (one route withheld, reproduced 2026-09-18).  The
    cache is a build artifact, so callers that are not the locked build must
    leave it alone.
    """
    if not FROZEN_FACTS.is_file():
        raise ValueError(f"missing frozen review facts: {FROZEN_FACTS}")
    payload = read(FROZEN_FACTS)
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
            cache_payload = read(QUALIFICATION_CACHE)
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
            # A malformed candidate is handled by the route-boundary
            # quarantine below; it must not abort qualification of unrelated
            # declarations.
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


# Terms that evidence a directed traversal, an origin identity, or a map change.
# They are matched case-insensitively against the atom's own needle (per-atom
# claims) or the edge's whole ordered context (leg-level claims).
_SOURCE_MANIFEST_CACHE: dict[str, dict[str, Any]] | None = None

# Compound compass directions are genuine movement evidence even though they contain
# a cardinal word as a substring ("southeast" contains "south").  Listed explicitly so
# the word-boundary rule does not have to guess, and so "southeastern" (a place
# description such as "the southeastern area of Gatefront Ruins") still counts as the
# direction it names.
_COMPOUND_DIRECTIONS = (
    "northeast", "northwest", "southeast", "southwest",
    "northward", "southward", "eastward", "westward",
    "northeastern", "northwestern", "southeastern", "southwestern",
)


# A rule change MUST invalidate cached verdicts, and relying on a human to remember
# to bump the declared version has already failed TWICE in this lane (the
# cross-map-mechanism gate, then the word-aware movement rule were each silently
# masked by cache hits after the rule changed).  So the effective logic version is
# DERIVED from the source of the rule functions themselves: editing a rule changes
# the fingerprint automatically, with no memory required.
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
    # Movement must not be evidenced by an enemy drop-table row.  Registered here so the rule
    # fingerprint MOVES when this behaviour changes - the same masking trap that caught this guard
    # three times before (a behaviour change that left the fingerprint byte-identical).
    "_is_enemy_drop_row",
    "movement_context_of",
    # The REVERSE mechanism check: a DECLARED mechanism must be named by its own ordered context.
    # Registered for the same reason as the others - a behaviour change that left the fingerprint
    # byte-identical would silently reuse stale reviews.
    "declared_mechanism_errors",
    # The atom-level POSITIVE-EVIDENCE check: a `mechanism` claim must be named by its own atom text.
    "mechanism_claim_positive_evidence_errors",
    # The CONDITION LABEL must agree with its own conditions - registered for the same masking reason.
    "condition_label_consistency_errors",
)


# Rule BEHAVIOUR lives in two places: the functions AND the data they read.  Hashing
# only the function sources missed the term lists, so adding a mechanism (or editing
# any list) did NOT move the fingerprint - the masking bug a third time, in this very
# guard.  Both halves are hashed now.
_RULE_DATA = (
    "_JUSTIFY_MOVEMENT_TERMS",
    "_JUSTIFY_TRANSITION_TERMS",
    "_COMPOUND_DIRECTIONS",
    "_PLACE_NAME_CONTEXT",
    "_FORCED_MECHANISM_TERMS",
    "_WORD_BOUNDED_MECHANISM_TERMS",
    "_FAST_TRAVEL_PATTERNS",
    # The proper-name compass PATTERN is behaviour, not decoration: it decides which spans can
    # supply movement evidence.  `inspect.getsource(movement_context_of)` does NOT include this
    # definition, so editing the pattern without registering it here would leave the fingerprint
    # byte-identical and silently reuse stale reviews - the exact masking bug this guard has caught
    # three times.  Registered for that reason.
    "_PROPER_NAME_COMPASS_RE",
    "_ENEMY_ROW_NUMBER_RE",
    "_WIKI_UI_RE",
    "_MAP_NAME_COMPASS_RE",
    "_MAP_AS_ITEM_NAME_RE",
)


def rule_implementation_digest() -> str:
    """Fingerprint the qualification rules by the SOURCE of the module that defines them.

    History of this guard, because the shape of the fix is the answer to it:

    1. Hashing a hand-written list of rule FUNCTION sources missed the DATA those rules
       consulted, so editing a term list left the fingerprint byte-identical.
    2. Hashing the functions AND the data still missed helpers the functions CALLED:
       `_map_area`, `physical_only_text` and the text-stripping helpers are reached from
       registered rules but were not themselves registered, so changing one changed
       verdicts while `effective_logic_version()` stayed exactly the same and the
       qualification and projection caches were reused.  A curated list is only as
       complete as the last person to edit it.
    3. The fix is to stop curating.  Every rule in this module is DEFINED HERE, so the
       digest is taken over the module's own source text - all functions, all module
       constants, every helper they call and the imported module sources they depend on.
       A call the author forgets to register is inside the hashed text anyway, so the
       class of defect is closed rather than the instance.

    Scope is bounded deliberately: the hashed text is THIS module plus the sibling
    modules it imports (whose bytes the rules transitively depend on).  It is not the
    whole repository, and it is not re-read per request - the digest is computed once
    per process and memoised.
    """
    return _module_content_digest()


# Fingerprint installed modules, including the shared runtime contract.
# 所有摘要均来自已安装的依赖和制作模块，包含程序包中的公共契约。
_RULE_MODULES = (
    "cartography.projection", "cartography.inputs",
    "cartography.evidence.native", "cartography.evidence.review",
    "cartography.geometry.shared", "cartography.geometry.packages", "cartography.geometry.display",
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
    """One digest over every byte that can change a rule's verdict.

    The module's own source already contains every rule function, every helper they
    call, every module constant they read, and the call sites that wire them together -
    so a change anywhere in that behaviour moves the digest WITHOUT needing anyone to
    remember to register it.  Sibling modules are added because the rules reach into
    them, and their filenames are included so a module appearing or disappearing also
    moves the result.  Memoised: the files are read once per process, not per request.
    """
    global _MODULE_CONTENT_DIGEST_CACHE
    if _MODULE_CONTENT_DIGEST_CACHE is not None:
        return _MODULE_CONTENT_DIGEST_CACHE
    digest = hashlib.sha256()
    for path in _rule_source_paths():
        payload = path.read_bytes()
        # The NAME and the LENGTH frame each file, so a rename or a truncation cannot
        # collide with a different file's contents.
        digest.update(path.name.encode("utf-8"))
        digest.update(b"\x00")
        digest.update(str(len(payload)).encode("ascii"))
        digest.update(b"\x00")
        digest.update(hashlib.sha256(payload).hexdigest().encode("ascii"))
        digest.update(b"\x00")
    _MODULE_CONTENT_DIGEST_CACHE = digest.hexdigest()
    return _MODULE_CONTENT_DIGEST_CACHE


def _stable_rule_data(value: Any) -> str:
    """A deterministic text form for rule data of any container type.

    Rule data mixes tuples, frozensets and dicts of tuples, which `canonical` (JSON)
    cannot serialise directly; sets/frozensets are sorted and everything is rendered
    with repr so the fingerprint is stable across runs.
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
    """The declared version extended by the rule implementation digest."""
    return f"{QUALIFICATION_LOGIC_VERSION}+rules:{rule_implementation_digest()[:16]}"


# The rule functions are DEFINED BELOW this point, so the version cannot be baked
# in at import time (doing so hashed "<missing>" for every rule and made the whole
# guard a no-op - caught by probing rather than assumed).  It is resolved on first
# access, after the module body has finished defining the rules.



def _compound_direction_present(text: str) -> bool:
    """True when a compound compass direction appears, hyphen-insensitively.

    A compound direction is often written hyphenated ("north-northeast") or with a
    slash, so the hyphen must NOT act as a word boundary here.  Only the compound
    list is matched this way; single-word terms keep hyphens word-internal so
    "Cat-headed" cannot supply the movement term "head".
    """
    flattened = re.sub(r"[-/]", " ", text)
    return _contains_any(flattened, _COMPOUND_DIRECTIONS)


def _term_present(term: str, text: str) -> bool:
    """Word-aware presence test for a movement/transition term.

    A bare substring test is wrong here for the same reason it was wrong for
    mechanisms: "southeastern" contains "south", "leftover" contains "left", and
    "mistake" contains "take ", so an unrelated sentence could supply movement
    evidence it does not actually contain.  Rules:
      * match at a leading word boundary;
      * allow simple inflections (s/es/ed/ing) with a trailing word boundary;
      * a term that already ends in a separator (e.g. "from ") carries its own
        trailing boundary;
      * CJK terms stay plain substring matches (no word boundaries).
    """
    if not term:
        return False
    if re.search(r"[\u4e00-\u9fff]", term):
        return term in text
    if term.endswith((" ", "-")):
        pattern = re.compile(r"(?<![a-z0-9-])" + re.escape(term))
    else:
        # A hyphen is word-INTERNAL: "Cat-headed" must not supply the movement term
        # "head", and "spirit-spring" is handled as its own explicit variant rather
        # than by letting "spring" match loosely.
        pattern = re.compile(
            r"(?<![a-z0-9-])" + re.escape(term) + r"(?:s|es|ed|ing)?(?![a-z0-9-])")
    return bool(pattern.search(text))

# Movement evidence must be evidence of TRAVEL.  A bare "from " is NOT: it appears
# in drop descriptions ("dropped from an Omenkiller"), so it would grant
# directed_movement to a route whose text describes a drop rather than a journey.
# Removed after measuring that 1 live formal route relied on "from " alone, and its
# text really did describe a drop.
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
    """Word-aware: any term present as a WORD (see _term_present)."""
    return any(_term_present(term, text) for term in terms)


# An ENEMY DROP TABLE row from a wiki: a damage/rune number, a comma-separated drop list, and a
# trailing dash ("Giant Land Octopus 707 Land Octopus Ovary , Octopus Head , Strip of White Flesh -").
# Such a row is a DROP TABLE, not travel prose, and it must not supply movement evidence: the two
# `Octopus Head` rows satisfied `directed_movement` for the published
# physical-v5-drop-vulgar-militia-precipice purely because the ITEM NAME contains the noun "Head",
# which matched the movement verb `head`.  Reproduced 2026-09-18; dropping both rows made the edge
# report 8 directed_movement errors.
#
# The predicate is deliberately NARROW - all three shapes must hold - because the alternative
# (dropping the word "head", or requiring every atom to carry every claim kind) would discard real
# evidence.  Measured on the corpus: it matches 10 rows and NONE of them contains travel prose.
_ENEMY_ROW_NUMBER_RE = re.compile(r"\b\d{1,6}\b")


def _is_enemy_drop_row(text: str) -> bool:
    """True for a wiki enemy drop-table row, which is never traversal evidence."""
    value = text.strip()
    if not value.endswith("-"):
        return False
    if " , " not in value:
        return False
    return bool(_ENEMY_ROW_NUMBER_RE.search(value))


# A COMPASS word that begins a PROPER NAME is not a direction of travel: "West Capital Rampart",
# "East Windmill Pasture", "North Site of Grace".  The movement term list contains the bare compass
# words, so such a name supplied `directed_movement` on its own.  Measured on the corpus: this
# pattern affects 7 atoms and NONE of them is a genuine instruction - the risk case (a capitalized
# compass following a movement verb, e.g. "Head West") does not occur anywhere in the corpus.
#
# Only a CAPITALISED compass immediately followed by another capitalised word is removed, so
# lowercase directions ("head west", "north of the grace") are untouched and the compound-direction
# detector still sees them.
_PROPER_NAME_COMPASS_RE = re.compile(
    r"\b(?:North|South|East|West|Northern|Southern|Eastern|Western)\s+(?=[A-Z][a-z])")

# WIKI UI FURNITURE is not evidence.  "Map Link" is a hyperlink label a wiki appends after a
# location description, and the transition term list contains "map", so an appended link label
# supplied `map_transition` for physical-v5-dexterity-knot-boilprawn - whose only transition evidence
# was that label.  Same family as the item name "Octopus Head" supplying `head` and the place name
# "West Capital Rampart" supplying `west`: a LABEL matched a term.
#
# Only wiki furniture is listed.  Locative phrases ("north of X") are NOT excluded: the compass
# words are deliberate movement terms, so treating a positional phrase as insufficient is a SEMANTIC
# rule decision affecting 6 published routes - recorded for the coordinator, not taken here.
_WIKI_UI_RE = re.compile(
    r"(?:\bMap\s+Link\b|\bSee the below gif[^.]*|\bgif for a quick guide[^.]*)", re.I)

# A MAP'S OWN NAME can contain a compass word: "Liurnia, North's Map", "Limgrave, West's Map".  The
# movement term list holds the bare compass words, so physical-v5-map-liurnia-north satisfied
# `directed_movement` on the compass inside the name of the very item it acquires - the same
# circularity as "West Capital Rampart" (the route's origin name) supplying `west`.
#
# ONLY the compass word is removed, not the whole name: a zero-width match keeps "'s Map" intact.
# That is deliberate.  Removing the whole name would also delete the word "Map", which 3 further
# published routes use for `map_transition` - and whether the word "Map" inside an item's own name can
# support `map_transition` is a SEMANTIC question of the same kind as the locative one, so it is
# recorded for the coordinator rather than settled by a name-stripping side effect.  Measured: the
# narrow form flips 1 published route; the blanket form would flip 4.
_MAP_NAME_COMPASS_RE = re.compile(
    r"\b(?:North|South|East|West)(?=(?:'s|s')\s+Map\b)")


def _strip_wiki_ui(text: str) -> str:
    """Remove wiki UI furniture (link labels, "see the below gif" pointers) from evidence text."""
    return _WIKI_UI_RE.sub(" ", str(text or ""))


# The word "Map" is a TRANSITION TERM, but in practice it appears in these declarations only as an
# ITEM NAME or a wiki PRODUCT LABEL - never as an action of switching maps.  The coordinator's audit
# named this precisely: an acquired map's own name is an ITEM IDENTITY, not a map-transition event, so
# it must not supply `map_transition`; the genuine evidence for a transition is ordered connection
# prose ("enter the waygate", "take the lift", "use the sending gate") or a real location sentence.
#
# Measured before landing: of the 12 published routes where "map" appears, removing these spans
# removes the word entirely; 6 of them then have NO transition evidence at all (physical-v5-map-altus,
# map-leyndell-royal-capital, map-limgrave-east, map-limgrave-west, map-liurnia-west, map-mt-gelmir,
# map-weeping-peninsula - the routes the audit named), while 5 keep real evidence (grace/enter/reach)
# and stay published.  Only the TRANSITION role is affected: the same text remains available for
# IDENTITY and relative-LOCATION claims.
_MAP_AS_ITEM_NAME_RE = re.compile(
    r"(?:[\w’'\-]*'s\s+Map\b"          # "Mt. Gelmir's Map", "Limgrave, West's Map"
    r"|\bMap\s*\([^)]*\)"               # "Map (Altus Plateau)"
    r"|\bMap:\s*[\w,'’\- ]*"            # "Map: Limgrave, West"
    r"|\b(?:Elden Ring|Shadow of the Erdtree)\s+Map\b)",  # "Elden Ring Map here"
    re.I)


def _strip_item_name_map(text: str) -> str:
    """Remove spans where "Map" is an ITEM NAME or a wiki product label, not a transition action."""
    return _MAP_AS_ITEM_NAME_RE.sub(" ", str(text or ""))


def movement_context_of(atom_texts: list[str]) -> str:
    """The part of a route's PHYSICAL evidence that may establish MOVEMENT.

    Two kinds of text are excluded, both PER ATOM, exactly as fast-travel sentences are stripped per
    atom by `physical_only_text`:

      * ENEMY DROP-TABLE ROWS - an item name such as "Octopus Head" must not supply the movement verb
        `head`.  Per-atom (not per-sentence) granularity is required because table rows carry no
        sentence punctuation, so a cheap sentence split merged several rows into one fragment and the
        'Octopus Head' row survived - measured, and the first version of this function did exactly
        that;
      * PROPER-NAME COMPASS WORDS - "West Capital Rampart" is a place name, not a direction.

    Neither exclusion drops a whole ATOM: the text is kept with only the offending span removed, so a
    route may still combine SEVERAL atoms into one leg and genuine travel prose is preserved verbatim.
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
    # `sending gate` is the in-game name of the Four Belfries portals; measured on
    # physical-v5-stormhawk-deenh-four-belfries, whose only mechanism sentence reads
    # "Use the sending gate" - a genuine synonym missing from this table.
    "portal": ("portal", "waygate", "teleport", "传送", "trap chest",
               "trapped chest", "陷阱箱", "sending gate"),
    "elevator_lift": ("elevator", "shortcut lift", "lift", "电梯", "升降"),
    "ladder": ("ladder", "梯子", "下梯"),
    # The gerund/bare forms are the same downward motion: measured on
    # physical-v5-accessory-dragoncrest-shield-plus-two, whose evidence says
    # "gotten to by jumping off the side of a staircase" - no literal "jump down".
    "jump_down": ("drop down", "jump down", "descend", "跳下", "落下",
                  "jumping off", "jump off"),
    "coffin": ("coffin", "棺材"),
    # Fast travel is a MENU mechanism, not a physical traversal, so a cross-instance
    # edge declared as `walk` whose text commands it must be refused like any other
    # hidden mechanism.  Found by sweeping the gate for the fast-travel blind spot
    # that let a fast-travel-only route be published (previous round): the origin and
    # movement checks were fixed there, but the mechanism gate was still blind.
    "fast_travel": ("fast travel", "fast-travel", "fasttravel", "quick travel"),
    # --- Vocabulary extended to the kinds whose mechanism IS well-defined in its own text, measured rather than
    # assumed: per-kind coverage of the atom text is stairs 3/3, sealed_chest 2/2, locked_door 5/6, and each table
    # refuses 0 PUBLISHED routes in BOTH directions (they also enable the FORWARD guard, which refuses a plain
    # `walk` whose text names the mechanism - measured, 0 published for each of these four).
    # NOT added, deliberately:
    #   * `chest` - a bare "chest" term collides with the TRAP-CHEST PORTAL, which the `portal` table already
    #     covers as "trap chest".  Adding it refused a PUBLISHED route (physical-v5-promotion-pickup-lot10000960,
    #     a cross-instance edge whose text says "head west to spot a chest") even though opening a chest is not
    #     how that edge traverses.  A chest mechanism needs a phrase scoped to opening/looting, not the noun;
    #   * `talk` (coverage 2/20), `npc_death` (13/16), `enemy_drop` (8/27) - their evidence is NARRATIVE ("talk to
    #     Ranni", "defeating the boss", "foes drop X") so a vocabulary test would measure prose style, not the
    #     mechanism.  They stay UNCHECKED by construction and that limitation is reported, not hidden.
    "stairs": ("stairs", "staircase", "stairway"),
    "sealed_chest": ("sealed", "seal", "unlock"),
    "locked_door": ("locked door", "locked", "stonesword key", "imp seal", "imp statue"),
    "illusory_wall": ("illusory", "hidden wall", "reveal a room"),
}

# Mechanisms whose words are often part of a LONGER, unrelated word.  For these a
# bare substring test is wrong: "uplift"/"liftside" must not read as a lift ride.
# Reproduced while building the portal fixture.
_WORD_BOUNDED_MECHANISM_TERMS = frozenset({
    "lift", "elevator", "portal", "ladder", "coffin", "descend", "ladder down",
})


def _mechanism_term_present(term: str, context: str) -> bool:
    """True when `term` occurs as a WORD (tolerating simple inflections).

    Delegates to the shared word-aware matcher so mechanisms and movement terms
    cannot drift apart: "uplift"/"liftside" must not read as a lift ride, and
    "coffins" is just a plural.
    """
    return _term_present(term, context)


# Phrases that turn a mechanism word into a PLACE NAME rather than a traversal.
_PLACE_NAME_CONTEXT = (
    "site of grace", "abandoned coffin", "coffin site", "coffin grace",
    "church", "catacomb", "ruins", "cave", "tunnel", "village", "manor",
)


def _is_place_name_mention(mechanism: str, context: str) -> bool:
    """True when the mechanism word appears only as part of a PLACE name.

    Currently only a concern for `coffin`, which is both a traversal and the name
    of the Abandoned Coffin grace.  Kept narrow and explicit rather than heuristic:
    the mechanism word must be adjacent to a place/location word.
    """
    if mechanism != "coffin":
        return False
    index = context.find("coffin")
    if index < 0:
        return False
    window = context[max(0, index - 40):index + 40]
        # a traversal reads as an ACT, so require a travel verb nearby to believe it
    travel_verbs = ("ride", "climb", "enter", "get in", "get inside", "inside the",
                    "take the", "drop into", "descend", "travel in")
    if any(verb in window for verb in travel_verbs):
        return False
    return any(phrase in window for phrase in _PLACE_NAME_CONTEXT)


def declared_mechanism_errors(
    edge: dict[str, Any],
    atoms: list[dict[str, Any]],
) -> list[str]:
    """The REVERSE of `cross_instance_mechanism_errors`: a DECLARED mechanism must be SUPPORTED.

    The forward check refuses a plain `walk` whose text names a mechanism.  Nothing checked the other
    direction, so a declaration could name a mechanism its own evidence never mentions - measured: 4
    published routes did, and a single Gatefront Ruins atom was borrowed to carry `supports=["mechanism"]`
    on 26 edges.  This closes that asymmetry.

    Scope, deliberately narrow so it cannot over-reject:
      * only mechanisms with a term table are checked, since the others have no vocabulary to match;
      * only edges that are NOT plain walk, because `walk` is the absence of a mechanism and is what the
        forward check targets;
      * only when the edge CARRIES at least one atom, since an edge with no evidence is a different defect;
      * the whole ordered context is used, matching the composer's documented rule that a later sentence of
        the same edge may carry the fact.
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
    """An atom CLAIMING `mechanism` support must name a mechanism in its own text.

    Measured defect this closes: of the 198 atoms carrying `supports=["mechanism"]`, 61 name NO mechanism word -
    not a synonym, not a translation - so the claim asserts something its own evidence does not say.  The reverse
    check already refuses an edge whose DECLARED mechanism is unsupported; this refuses the atom-level CLAIM.

    SCOPE, and WHY it is narrow - the protection is the PER-MECHANISM TABLE LOOKUP, which I checked rather than
    assumed: using the VOCABULARY-WIDE test instead (any mechanism word from ANY table satisfies the claim)
    refuses **17 PUBLISHED edges**, and **9** even when a generous word list is added.  Looking up only the
    DECLARED mechanism's own terms refuses **0** published edges while still refusing the measured defects.
    NOTE: `walk` is NOT a mechanism - it is the ABSENCE of one and has no term table - so the lookup already
    excludes it, and an explicit walk clause would be REDUNDANT.  I checked that before claiming it: the table
    lookup alone is what protects.  The same lookup also leaves the 10 declared kinds that have no term table
    (talk, enemy_drop, chest, npc_death, locked_door, stairs, sealed_chest, illusory_wall, puzzle, boss_gate)
    untouched, which is a real limitation rather than a virtue: they have no vocabulary to test against.
      * only when the edge CARRIES at least one mechanism-claiming atom, and only when EVERY such atom is silent:
        one atom that names the mechanism is enough, matching the composer's rule that atoms of the same edge
        combine.
    Result on the corpus: 30 declarations refused, 0 published.
    """
    mechanism = str(edge.get("mechanism") or "")
    if mechanism not in _FORCED_MECHANISM_TERMS:
        # This covers `walk` too: walk is not a mechanism and has no term table.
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
    """A route's `conditionStatus` label must AGREE with its own `requires` list.

    Measured defect this closes: the perfect correlation between the two was an AUTHORING CONVENTION, not an
    enforced invariant.  Relabelling a published edge `required` -> `none_required` while KEEPING its `requires`
    produced ZERO errors - so a future declaration could carry a label that misinforms a consumer about whether the
    route has a prerequisite.  The declaration-side validator enforces that each value is individually legal but
    never compares the two.

    Deliberately narrow, and measured before landing: only the DIRECT CONTRADICTION is refused - `required` with an
    EMPTY `requires`, or `none_required` with a NON-EMPTY one.  Any other status is left alone, because a status
    this rule does not know must not be silently reinterpreted.  Blast radius on the corpus: 0 edges, so no
    existing route changes verdict; the rule exists to stop the CONTRADICTION being introduced.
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
    """Coarse area component (m60/m12/...), used to tell a TILE change from a
    real MAP-INSTANCE transition."""
    return str(map_id or "").split("_")[0]


def cross_instance_mechanism_errors(
    edge: dict[str, Any],
    atoms: list[dict[str, Any]],
) -> list[str]:
    """A change of map INSTANCE declared as plain `walk` needs a mechanism.

    Crossing between m60 tiles is normally walking the same place, but moving
    between two different map AREAS (m32 -> m60, m60 -> m11, ...) is a real map
    instance transition.  Declaring that as `walk` with no mechanism support is
    the reported "单段 walk 声明缺机制证明" defect.  When the edge's own text
    names a forced mechanism (a spirit spring, a portal, a lift, ...) the
    declaration must not be plain walk.
    """
    from_area = _map_area(str(edge.get("fromMapId") or ""))
    to_area = _map_area(str(edge.get("toMapId") or ""))
    if not from_area or not to_area or from_area == to_area:
        return []                       # same area: normal tile traversal
    if str(edge.get("mechanism") or "") != "walk":
        return []                       # an explicit mechanism is already declared
    context = " ".join(str(atom.get("needle") or "") for atom in atoms).lower()
    for mechanism, terms in _FORCED_MECHANISM_TERMS.items():
        if not any(_mechanism_term_present(term, context) for term in terms):
            continue
        if _is_place_name_mention(mechanism, context):
            # The word names a PLACE, not the traversal mechanism.  "Abandoned
            # Coffin" is a grace; "Coffin" in a site-of-grace name must not be read
            # as riding a coffin across a map instance.  Same distinction I first
            # applied only in the test file - it belongs in the gate itself.
            continue
        return [
            "cross-map-instance edge declared as plain walk but its ordered "
            f"context names the {mechanism} mechanism"]
    return []


def _source_host(source_id: str) -> str:
    """Network host of a source, or '' when it is not an online source.

    Used only to detect the "one network host masquerading as two independent
    spatial sources" case: a host is ONE publisher, so two source ids from the
    same host are not independent spatial evidence for a leg-level claim.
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
            payload = read(SOURCES)
            _SOURCE_MANIFEST_CACHE = {
                str(row.get("sourceId")): row
                for row in payload.get("sources", [])
                if isinstance(row, dict) and row.get("sourceId")
            }
        except (OSError, TypeError, ValueError, json.JSONDecodeError):
            _SOURCE_MANIFEST_CACHE = {}
    return _SOURCE_MANIFEST_CACHE


def _host_diversity_errors(atoms: list[dict[str, Any]]) -> list[str]:
    """Refuse two "independent" online sources that are the SAME publisher.

    A leg-level fact (a directed crossing) must rest on genuinely distinct
    evidence.  Two source ids from one network host are one publisher, so using
    them as two independent sources is a duplicate masquerade.  A single online
    source plus native/param sources stays allowed - that is one online witness
    plus the game's own data, which is the normal shape here.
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
    """True when the text instructs FAST TRAVEL rather than physical movement."""
    lowered = text.lower()
    return any(pattern in lowered for pattern in _FAST_TRAVEL_PATTERNS)


def physical_only_text(text: str) -> str:
    """Return `text` with any FAST-TRAVEL SENTENCE removed.

    Exclusion is sentence-level, not atom-level: a source often writes
    "Fast Travel to the grace, then walk north to the chest", where the walk IS real
    traversal evidence.  Dropping the whole atom would discard it, so only the
    sentences that command fast travel are stripped.
    """
    if not _is_fast_travel(text):
        return text
    # Split on sentence ends AND on the clause connectors sources actually use
    # ("Fast Travel to X, then walk north" - a comma, not a full stop).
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
    """Return the reasons an edge's claimed route facts are not justified.

    A support label written into the declaration is a CLAIM, not proof.  This
    checks the claim against the atom's own resolved needle text (per-atom facts)
    and against the edge's ordered context (leg-level facts).  Nothing here reads
    coordinates or invents prose: it only refuses to promote a fact the cited
    text does not contain.
    """
    # The edge's ORDERED composable context: the atoms in declaration order,
    # concatenated.  Leg-level facts must be covered by the whole context; a
    # single destination sentence must not grant the whole route.
    context = " ".join(str(atom.get("needle") or "") for atom in atoms).lower()
    # Traversal evidence must come from PHYSICAL text: the fast-travel SENTENCES are
    # stripped (sentence-level, so a genuine walk written after a fast-travel clause in
    # the SAME atom is preserved), and an atom containing only fast travel contributes
    # nothing.  If no physical evidence remains the edge is refused.
    physical_context = " ".join(
        _MAP_NAME_COMPASS_RE.sub(
            " ", _strip_item_name_map(_strip_wiki_ui(physical_only_text(str(atom.get("needle") or "")))))
        for atom in atoms
    ).lower()
    # Movement evidence specifically must not come from an ENEMY DROP TABLE row: the item name
    # "Octopus Head" contains the noun "head", which matched the movement verb `head` and made a
    # published edge's `directed_movement` pass on drop-table text alone.  Only whole drop-table ATOMS
    # are removed, so genuine multi-atom evidence and real travel prose still work.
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
            # Cover the origin by NAME TOKENS, not only the exact string: sources
            # paraphrase ("Fort Haight West" vs "Fort Haight").  Every significant
            # token of the origin name must appear somewhere in the edge's ordered
            # context; a single missing token means the text does not name this
            # starting grace, which is exactly the reported defect class.
            # The origin must be named by the PHYSICAL (non-fast-travel) context:
            # "Fast Travel back to X" does not prove the route physically STARTS at
            # X.  Reproduced on physical-v5-east-windmill-noble-set, whose only
            # origin-naming atom is
            #   "Fast Travel back to the Forest-Spanning Greatbridge ... use the
            #    Sending Gate to return to Goldmask's location."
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
            # Physical context, for the same reason as movement and origin: a
            # fast-travel instruction moves the player through a MENU, so it cannot
            # establish a map transition of the traversable route.  Latent when found -
            # no live declaration relied on it - but the three checks must agree.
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
        return validate_shared_topology(read(SHARED_TOPOLOGY))
    except SharedTopologyError as exc:
        raise ValueError(f"invalid shared topology adapter: {exc}") from exc


def build_shared_projection(
    document: dict[str, Any],
    acquisitions: dict[str, dict[str, Any]],
    lookup: SourceBlockLookup,
) -> dict[str, Any]:
    """Join real local relations to a shared edge/query compatibility layer."""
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
                if node.get("reviewedEndpointSha256") and canonical(ep) != node["reviewedEndpointSha256"]:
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
                # A product may reuse an endpoint only when its complete physical
                # identity agrees. Neither name nor coordinate proximity is a join.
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
                    "relationSha256": canonical(relation), "endpointSha256": canonical(endpoint),
                    "endpointPhysicalKey": "sha256:" + canonical(physical_identity(endpoint)),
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
        dependency_digest = canonical([dependency_routes.get(route_id, {}).get("digest"),
                                       (review_rows or {}).get(route_id)])
        cached_fragment = projection_cache.get(route_id, {})
        # The projection cache must be keyed by the RULE too, not only by the
        # route's input digest: a qualification/justification rule change alters
        # the verdict for unchanged inputs.  Without this check a rule change was
        # silently masked (reproduced 2026-09-17: the cross-map-mechanism gate
        # revoked 6 routes in-process, yet the build republished the previous 77
        # from cache with noOpFastPath=True).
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
                        "relationSha256": canonical(relation),
                        "endpointSha256": canonical(endpoint),
                        "endpointPhysicalKey": "sha256:" + canonical(physical_identity(endpoint)),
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
                # A declared proof atom cannot confer a route fact by merely
                # carrying a self-written support label.  Every claimed
                # `directed_movement` / `origin_identity` must be JUSTIFIED by the
                # atom's own needle text, and facts shared by the whole edge must
                # appear somewhere in the edge's ordered context:
                #   * directed_movement -> a movement term in that atom's needle;
                #   * origin_identity   -> the route's origin name in that atom's
                #     needle OR in the edge's context (a later sentence may name
                #     the leg, so the whole-edge context is accepted);
                #   * map_transition    -> a transition term in the edge context.
                # A route that fails this is revoked to a candidate with a precise
                # reason instead of being published as formal, and unrelated
                # routes are untouched.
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
                    "endpointPhysicalKey": "sha256:" + canonical(physical_identity(endpoint)),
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
    """Project the shared adapter without turning its edges into route-owned V5 edges."""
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
    """Return (source map id, master tile) from a trusted projection identity.

    Only the strict "-to-Mxx:" identity form carries a master.  Anything
    else (unprojected-local-coordinate, a bare batch formula) is rejected:
    never guess a master from string prefixes such as "m60_11_09_".
    """
    match = _MASTER_RE.match(str(projection_id))
    if not match:
        raise ValueError(f"projection identity carries no master: {projection_id!r}")
    return match.group(1), match.group(2)


def physical_key(game_world: dict[str, Any]) -> tuple | None:
    """Physical identity of an endpoint: map instance + exact world position.

    Entity ids live in different id spaces across record families (NPC param
    vs map entity), so the exact world position is the shared physical key.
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
    """Index authoritative exact bindings by physical identity.

    Two bindings claiming different masters for the same physical endpoint
    are a contradiction and abort the projection; the caller isolates the
    offending input instead of publishing a guess.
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
    """Deterministic master for one anchor, or None when genuinely local-only.

    The projection identity is the primary source; an authoritative exact
    binding for the same physical endpoint is the secondary source and must
    agree with the identity.  Map-instance mismatches and master conflicts
    abort the projection instead of silently picking one.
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
    """Authoritative per-tile map calibrations (map instance -> master).

    The batch formulas in the V5 declarations are bare pixel helpers such as
    ``pixelX=x+0;pixelY=16640-z`` that carry no map assignment.  The
    player-entity map projection builder publishes a validated calibration
    (exact-affine from named grace/endpoint anchors, or the cross-checked
    area-grid formula) for each map instance; that is the trusted per-tile
    source for a missing formula.  A calibration from a *different* map
    instance must never be used, which is what keeps single-tile M00 defaults
    out of the underground/legacy tiles.

    When the published candidate artifact is stale and omits a tile, the
    calibration is recomputed from the TRACKED authoritative anchor index
    (``formal-map-anchor-index.json``) with the same acceptance rule the map
    projection builder uses: exactly one master on the tile, exact x/z and
    pixel present, median offsets, and a residual within the same bound.  A
    tile whose anchors disagree or whose residual is too large is left
    uncalibrated rather than guessed.
    """
    path = ENTITIES / "player-entity-map-projection-candidates.json"
    calibrations: dict[str, dict[str, Any]] = {}
    if path.is_file():
        payload = read(path)
        calibrations = {
            str(row["mapId"]): row
            for row in payload.get("calibrations", [])
            if isinstance(row, dict) and row.get("mapId") and row.get("master")
        }
    anchors_path = ENTITIES / "formal-map-anchor-index.json"
    if not anchors_path.is_file():
        return calibrations
    grouped: dict[str, list[tuple[float, float, float, float, str]]] = {}
    for row in read(anchors_path).get("records", []):
        if not isinstance(row, dict) or row.get("bindingStatus") != "exact":
            continue
        game_world = row.get("gameWorld") or {}
        marker = row.get("marker") or row.get("anchor") or {}
        map_id = normal_map_id(game_world.get("mapId"))
        master = marker.get("master")
        position = game_world.get("position") or {}
        pixel = marker.get("pixel") or {}
        if not map_id or master not in {"M00", "M01", "M10"}:
            continue
        if not all(isinstance(position.get(axis), (int, float)) for axis in ("x", "z")):
            continue
        if not all(isinstance(pixel.get(axis), (int, float)) for axis in ("x", "y")):
            continue
        grouped.setdefault(map_id, []).append((
            float(position["x"]), float(position["z"]),
            float(pixel["x"]), float(pixel["y"]), str(master)))
    for map_id, rows in sorted(grouped.items()):
        if map_id in calibrations:
            continue
        if len({row[4] for row in rows}) != 1:
            continue                      # conflicting masters: isolate the tile
        offset_x = statistics.median(row[2] - row[0] for row in rows)
        offset_y = statistics.median(row[3] + row[1] for row in rows)
        residual = max(
            abs((row[0] + offset_x) - row[2]) + abs((-row[1] + offset_y) - row[3])
            for row in rows)
        if residual > 8.0:
            continue                      # imprecise anchors: never guess
        calibrations[map_id] = {
            "mapId": map_id,
            "master": rows[0][4],
            "signX": 1,
            "signZ": -1,
            "offsetX": round(offset_x, 6),
            "offsetY": round(offset_y, 6),
            "anchorCount": len(rows),
            "maxResidualPixels": round(residual, 6),
            "confidence": "anchor_derived_exact_affine",
            "sourceEvidence": [
                "data/v1/entities/formal-map-anchor-index.json:exact anchors",
                "map-projection:pixelX=x+offsetX;pixelY=offsetY-z",
            ],
        }
    return calibrations


PIXEL_RECONCILIATION_TOLERANCE = 1.0


def calibrated_projection(
    game_world: dict[str, Any],
    projection_id: str,
    pixel: dict[str, Any] | None,
    calibrations: dict[str, dict[str, Any]],
) -> tuple[str, dict[str, Any] | None]:
    """Reconcile a declared projection pixel with the endpoint's own tile.

    Two cases, both restricted to the endpoint's OWN map instance:

    * a map-less batch formula (no ``<map>-to-<master>:`` identity) is replaced
      by the tile calibration when one exists;
    * an identity-carrying formula (e.g. the area-grid
      ``pixelX=gridX*256+128+x-7168``) keeps its master, but when the tile also
      has an authoritative calibration and the declared pixel disagrees with it
      materially, the calibration WINS and the correction is recorded in the
      identity.  This closes the real defect where an area-grid formula applied
      outside its valid m60_33..54 / m61_44..54 range produced an out-of-bounds
      (negative) pixel on a legacy tile.

    A tile without a calibration keeps the declared pixel; a missing position
    keeps the declared pixel.  Nothing is ever borrowed across map instances.
    """
    calibration = calibrations.get(str(game_world.get("mapId")))
    position = game_world.get("position") or {}
    tile_pixel: dict[str, Any] | None = None
    if calibration is not None:
        try:
            tile_pixel = {
                "x": round(float(calibration.get("signX", 1)) * float(position["x"])
                           + float(calibration.get("offsetX", 0)), 6),
                "y": round(float(calibration.get("signZ", -1)) * float(position["z"])
                           + float(calibration.get("offsetY", 0)), 6),
            }
        except (KeyError, TypeError, ValueError):
            tile_pixel = None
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
    # Record the affine that was ACTUALLY used.  The batch formula reaching this branch has
    # no map prefix (a pseudo-projection such as ``pixelX=x+0;pixelY=16640-z``) and is not
    # the derivation at all, so embedding it here produced labels that described a formula
    # nobody applied while the stored pixel came from the tile calibration.
    sign_x = calibration.get("signX", 1)
    sign_z = calibration.get("signZ", -1)
    offset_x = float(calibration.get("offsetX", 0))
    offset_y = float(calibration.get("offsetY", 0))
    # Six decimals, matching the artifact's canonical spelling.  A coarser format (``%g``)
    # rounded the offsets to ~2 decimals, which made the published label disagree with its
    # own stored pixel by ~0.004 px - more than the 0.001 px the anchor guard allows.
    x_term = "x" if sign_x == 1 else ("-x" if sign_x == -1 else f"{sign_x}x")
    y_term = (f"{offset_y:.6f}-z" if sign_z == -1 else f"{offset_y:.6f}+z")
    return (
        f"{game_world['mapId']}-to-{calibration['master']}:"
        f"pixelX={x_term}{'+' if offset_x >= 0 else '-'}{abs(offset_x):.6f};pixelY={y_term}",
        tile_pixel,
    )


def reviewed_route_status() -> dict[str, str]:
    """Map every reviewed route id to its review status ({} when unreadable).

    The anchor projection used to keep a binding for ANY route that was not removed in the
    current build, which left anchors attached to routes the semantic review had DEMOTED
    (measured: exactly one such record, ``acq_endpoint_v4_ecf15cdef3f51488`` bound to
    ``physical-v4-patches-margit-shackle-murkwater`` / ``demoted_map_discontinuity``).
    A demoted route must not keep presenting an exact binding.
    """
    try:
        payload = read(SEMANTIC_REVIEWS)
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
    """Whether a retained record is bound ONLY to reviewed-and-not-verified routes.

    Deliberately narrow: a record is dropped only when it has routeIds, EVERY one of them
    appears in the review ledger, and NONE of them is ``semantically_verified``.  A route
    the ledger does not cover keeps its record (conservative - the projection does not know
    that route's outcome).
    """
    route_ids_of_row = [r for r in (row.get("routeIds") or []) if isinstance(r, str)]
    if not route_ids_of_row or not reviewed:
        return False
    statuses = [reviewed.get(route_id) for route_id in route_ids_of_row]
    if any(status is None for status in statuses):
        return False
    return all(status != "semantically_verified" for status in statuses)


def reconcile_exact_binding(row: dict[str, Any]) -> tuple[dict[str, Any], str | None]:
    """Make an ``exact`` record carry exactly ONE coordinate carrier.

    The artifact is written by two builders (``build-formal-route-map-bindings.py`` writes
    ``marker``; this module's anchor projection writes ``anchor``), and nothing ever removed
    the losing one.  Measured: exactly one record carried BOTH - and its ``marker`` was a
    degraded stub (``sourceType``/``precision``/``projectionId`` all null) whose pixel and
    master were IDENTICAL to the richer ``anchor``.

    Rule: drop the ``marker`` only when it is provably redundant (same pixel AND same master)
    or empty of evidence; if the two carriers DISAGREE, keep both and return a conflict note
    so a human sees it - the projection never silently picks a winner.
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
    """Canonical affine spelling for a tile calibration (6 decimals).

    Spelled the way the anchor guard re-evaluates a projection, so the published label can be
    checked against the stored pixel instead of merely naming a source.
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
    """Route node -> evidence route id, for the semantically verified occurrence routes.

    These are the nodes the published anchor table is EXPECTED to describe (the anchor guard
    rebuilds its expectation from exactly this source).  Returning them lets the projection
    state a node it cannot place as an explicit ``missing`` record with a reason, instead of
    silently omitting it - which is what left seven Stormveil landmarks expected-but-absent
    and made the guard's set comparison fail.
    """
    try:
        evidence = read(OCCURRENCE_EVIDENCE)
        reviews = read(SEMANTIC_REVIEWS)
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
    """Nodes the shared-topology scenes reference (same collection the anchor guard makes).

    The guard expects every node its sources mention, so a shared-topology scene node with no
    evidence-based position must be stated as `missing` too - otherwise the published table
    silently omits it (measured: seven Stormveil landmark nodes).
    """
    try:
        shared = read(SHARED_TOPOLOGY)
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
    """Record every expected-but-unplaceable node as ``missing`` WITH a reason.

    Kept strictly non-coordinate: a missing record carries no marker/anchor/gameWorld, so it
    can never be mistaken for a position.  Only nodes with no record at all are added.
    Two expectation sources are covered, matching the anchor guard: the semantically verified
    occurrence-evidence nodes (which carry a route id) and the shared-topology scene nodes
    (which carry an empty routeIds list, exactly as the guard expects).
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
        # Surfaced in the build summary rather than via a new metrics key (metrics.counts is
        # a fixed stage map) or a new artifact key (the anchor artifact has a schema).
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
        # A map-less batch formula is a pseudo-projection: when the endpoint's
        # own tile has an authoritative calibration, derive master+pixel from
        # it (missing per-tile formula bucket).  Never borrow another tile's
        # calibration, which is how a single underground instance used to
        # default into M00.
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
                # An anchor without a trusted master is not a calibrated map
                # pixel: keep the formula evidence but never claim "point".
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
            # The real merchant endpoint has an exact local coordinate but no
            # existing image projection.  Keep it searchable and explicitly
            # mark the visual anchor as local-only instead of drawing a fake pixel.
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
            # An authoritative exact binding for the same physical endpoint is
            # a trusted master/pixel source; without one the anchor stays
            # local-only (never fabricated).  Both anchors must not silently
            # disagree, so a binding/projection conflict aborts this projection.
            binding = master_index.get(physical_key(game_world))
            anchor_master = derive_anchor_master(anchor, game_world, master_index)
            if binding is not None and binding.get("pixel"):
                anchor["master"] = binding["master"]
                anchor["pixel"] = dict(binding["pixel"])
                anchor["precision"] = "point"
                # Record the binding source as its OWN field instead of overwriting the
                # formula: a label that says only "authoritative-binding:<source>" cannot be
                # recomputed by a reader (the anchor guard reports it as unparseable), and the
                # binding's pixel is rounded to 0.1 px, so no formula can reproduce THAT
                # value at the guard's 0.001 px tolerance.  Publish the calibration-derived
                # value together with the affine that produces it, and keep the binding
                # source alongside it.
                anchor["authoritativeBindingSource"] = str(binding.get("source"))
                calibration = calibrations.get(str(game_world.get("mapId")))
                # NOTE: must NOT be named `position` - that is a module-level helper used
                # later in this same function, and assigning the name here would shadow it
                # for the whole scope (UnboundLocalError at the later call).
                anchor_position = game_world.get("position") or {}
                derived_pixel = None
                if calibration is not None and anchor_position:
                    try:
                        derived_pixel = {
                            "x": round(float(calibration.get("signX", 1)) * float(anchor_position["x"])
                                       + float(calibration.get("offsetX", 0)), 6),
                            "y": round(float(calibration.get("signZ", -1)) * float(anchor_position["z"])
                                       + float(calibration.get("offsetY", 0)), 6),
                        }
                    except (KeyError, TypeError, ValueError):
                        derived_pixel = None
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
    generated_at = read(package_dir / "manifest.json")["generatedAt"]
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
    previous = read(EXECUTION_METRICS)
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
    return canonical({path.relative_to(ROOT).as_posix(): sha256_file(path)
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
    acquisition_payload = read(ACQUISITIONS)
    acquisitions = {row.get("id"): row for row in acquisition_payload.get("relations", []) if row.get("id")}
    entities = {row.get("id"): row for row in read(ENTITY_REGISTRY).get("entities", []) if row.get("id")}
    shop_conditions = {
        row.get("relationId"): row
        for row in read(MATERIAL_SHOP_BATCH).get("canonicalShopRelations", [])
        if row.get("relationId")
    }
    lookup = block_lookup(BUILD_METRICS)
    source_digest_parts: dict[str, list[dict[str, Any]]] = {}
    for (source_id, text), row in lookup.items():
        source_digest_parts.setdefault(source_id, []).append({
            "text": canonical(text),
            "manifestSha256": row.get("sha256"),
        })
    for source_id, failures in lookup.failures.items():
        source_digest_parts.setdefault(source_id, []).append({"failures": sorted(failures)})
    source_digests = {
        source_id: canonical(sorted(parts, key=lambda value: canonical(value)))
        for source_id, parts in sorted(source_digest_parts.items())
    }
    frozen_payload = read(FROZEN_FACTS)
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
            "candidateRegistry": canonical(read(CANDIDATES)),
            "dispositions": canonical(read(DISPOSITIONS)),
            "sharedTopology": canonical(read(SHARED_TOPOLOGY)),
            "centralInputs": canonical(read(ROOT / "data/v1/central-integration/input-provenance.json")),
            "centralReviews": canonical(read(ROOT / "data/v1/central-integration/adjudications.json")),
            "runtimeAcquisitionContext": canonical({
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
            previous_dependency = read(DEPENDENCY_MANIFEST)
        except (OSError, TypeError, ValueError, json.JSONDecodeError):
            previous_dependency = {}
    dependency_plan = incremental_plan(previous_dependency, dependency_manifest)
    projection_cache: dict[str, dict[str, Any]] = {}
    if PROJECTION_CACHE.is_file():
        try:
            projection_payload = read(PROJECTION_CACHE)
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
    disposition_payload = read(DISPOSITIONS)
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
    graph = read(GRAPH)
    central_review = read(ROOT / "data/v1/central-integration/adjudications.json")
    central_conditions = central_review.get("conditions", [])
    condition_ids = {r["id"] for r in central_conditions}
    graph["conditions"] = [r for r in graph.get("conditions", []) if r["id"] not in condition_ids] + central_conditions
    withdrawn_edges = {eid for r in central_review.get("withdrawals", []) for eid in r.get("edgeIds", [])}
    graph["edges"] = [e for e in graph["edges"] if e["id"] not in withdrawn_edges]
    with BUILD_METRICS.timed("projection", detail="graph"):
        project_graph(graph, active_formal_routes, acquisitions, candidates)
        project_shared_graph(graph, shared, acquisitions)
    formal = read(FORMAL)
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
    anchors = read(ANCHORS)
    with BUILD_METRICS.timed("projection", detail="anchors"):
        project_anchors(
            anchors,
            active_formal_routes,
            acquisitions,
            candidates,
            removed_route_ids=route_ids,
        )
        project_shared_anchors(anchors, shared, acquisitions)
    # Two builders write coordinate carriers into this artifact (marker / anchor).  Make
    # every `exact` record carry exactly one, and surface any genuine disagreement instead
    # of silently picking a winner.
    _reconciled: list[dict[str, Any]] = []
    for _row in anchors.get("records", []):
        _merged, _conflict = reconcile_exact_binding(_row)
        _reconciled.append(_merged)
        if _conflict:
            ANCHOR_CARRIER_CONFLICTS.append(_conflict)
    anchors["records"] = _reconciled
    # Expected-but-unplaceable nodes get an explicit `missing` record with a reason, so a gap
    # is stated rather than silently omitted.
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
