#!/usr/bin/env python3
"""Build the deterministic V5D semantic-repair review ledger.

Route batches remain the source of route facts.  Promotion decisions come from
the separately tracked explicit audit-facts ledger; an instruction, source
digest, or old gate result can never promote a route by itself.  Routes without
an explicit formal decision remain candidates.  Local references are generated
from the copied game's parsed map instance, never from generated projections.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any


ROOT = Path.cwd().resolve(strict=True)
ENTITIES = ROOT / "data" / "v1" / "entities"
BATCH_DIR = ENTITIES / "route-batches-v5"
REGISTRY = ENTITIES / "formal-composable-acquisition-routes-v5.json"
ACQUISITIONS = ENTITIES / "acquisition-registry.json"
SOURCES = ENTITIES / "formal-occurrence-route-sources.json"
BLOCK_MANIFEST = ENTITIES / "formal-route-source-block-manifest-v5.json"
OUTPUT = ENTITIES / "v5-semantic-repair-review.json"
FACTS = ENTITIES / "v5-semantic-repair-audit-facts.json"


def read(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def canonical(value: Any) -> str:
    return hashlib.sha256(
        json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def semantic_declaration(route: dict[str, Any]) -> dict[str, Any]:
    """Return reviewed route facts, including the bound evidence semantics.

    Proof text, support roles, joins, and source-version receipts are claim
    inputs.  Changing one therefore invalidates the frozen review digest.
    """
    try:
        sources = {
            row.get("sourceId"): row
            for row in read(SOURCES).get("sources", [])
            if isinstance(row, dict) and row.get("sourceId")
        }
    except (OSError, TypeError, ValueError, json.JSONDecodeError):
        sources = {}
    try:
        blocks = read(BLOCK_MANIFEST).get("blocks", [])
    except (OSError, TypeError, ValueError, json.JSONDecodeError):
        blocks = []

    def proof_receipt(edge: dict[str, Any]) -> dict[str, Any]:
        atoms = []
        for atom in edge.get("proofAtoms", []) or []:
            source_id = atom.get("sourceId")
            source = sources.get(source_id, {})
            bound_blocks = []
            for block in blocks:
                if block.get("sourceId") != source_id:
                    continue
                block_path = ROOT / str(block.get("articleBlockPath") or "")
                try:
                    if block_path.is_file() and str(atom.get("needle") or "") in block_path.read_text(encoding="utf-8"):
                        bound_blocks.append({
                            key: block.get(key)
                            for key in ("blockId", "sourceId", "sourceSha256", "sectionId", "ordinal", "sha256")
                        })
                except OSError:
                    continue
            atoms.append({
                "atomId": atom.get("atomId"),
                "sourceId": source_id,
                "needle": atom.get("needle"),
                "supports": sorted(set(atom.get("supports") or [])),
                "sourceVersion": {
                    key: source.get(key)
                    for key in (
                        "kind", "retrievedAt", "snapshotPath", "sha256", "articleTextPath",
                        "articleTextSha256", "articleTextSourceSha256", "articleExtractor",
                    )
                },
                "boundBlocks": sorted(bound_blocks, key=lambda row: (row.get("ordinal") or 0, row.get("blockId") or "")),
            })
        return {
            "proofAtoms": atoms,
            "joins": sorted((dict(join) for join in (edge.get("joins") or [])), key=canonical),
        }

    edge_fields = (
        "edgeId", "fromNodeId", "toNodeId", "fromMapId", "toMapId",
        "mechanism", "direction", "conditionStatus", "requires",
        "fromEvidenceLabels", "toEvidenceLabels", "proofBundleId", "instruction",
    )
    return {
        key: route.get(key)
        for key in (
            "routeId", "relationId", "endpointIndex", "entityIds", "originNodeId",
            "originMapId", "endpointNodeId", "mapId", "method", "worldEpoch",
        )
    } | {
        "traversalEdges": [
            {**{key: edge.get(key) for key in edge_fields}, "evidence": proof_receipt(edge)}
            for edge in route.get("traversalEdges", [])
        ]
    }


def relation_digest(relation: dict[str, Any]) -> str:
    return canonical(relation)


def endpoint_digest(endpoint: dict[str, Any]) -> str:
    return canonical(endpoint)


SEMANTIC_REVIEW_FIELDS = [
    "route identity", "origin and endpoint identity", "directed traversal",
    "mechanism and conditions", "proof atom text", "proof atom support roles",
    "evidence joins", "source version receipt", "acquisition relation",
    "physical endpoint instance",
]


def evidence_receipt_digest(fact: dict[str, Any]) -> str:
    return canonical({
        "reviewedDeclarationSha256": fact.get("reviewedDeclarationSha256"),
        "reviewedRelationSha256": fact.get("reviewedRelationSha256"),
        "reviewedEndpointSha256": fact.get("reviewedEndpointSha256"),
        "reviewedSourceRefs": fact.get("reviewedSourceRefs"),
    })


def map_id(value: Any) -> str:
    text = str(value or "")
    return text.removesuffix(".msb.dcx")


def routes() -> dict[str, dict[str, Any]]:
    result: dict[str, dict[str, Any]] = {}
    for path in sorted(BATCH_DIR.glob("*.json")):
        for route in read(path).get("routes", []):
            result[route["routeId"]] = route
    return dict(sorted(result.items()))


def audit_facts(route_ids: set[str], baseline_commit: str) -> dict[str, dict[str, Any]]:
    if not FACTS.is_file():
        raise ValueError(f"missing explicit V5D audit-facts ledger: {FACTS}")
    payload = read(FACTS)
    if payload.get("schema") != "elden-ring-v5-semantic-repair-facts@1":
        raise ValueError(f"unexpected V5D audit-facts schema: {payload.get('schema')!r}")
    if payload.get("baselineCommit") != baseline_commit:
        raise ValueError("V5D audit-facts baselineCommit does not match the contract")
    rows = payload.get("routes")
    if not isinstance(rows, list):
        raise ValueError("V5D audit-facts routes must be a list")
    result: dict[str, dict[str, Any]] = {}
    for row in rows:
        route_id = row.get("routeId") if isinstance(row, dict) else None
        if not isinstance(route_id, str) or not route_id:
            raise ValueError("V5D audit-facts contains a route without routeId")
        if route_id in result:
            raise ValueError(f"duplicate V5D audit fact: {route_id}")
        if route_id not in route_ids:
            raise ValueError(f"V5D audit-facts references unknown route: {route_id}")
        status = row.get("status")
        if status not in {"verified", "repaired", "candidate"}:
            raise ValueError(f"{route_id}: invalid explicit audit status {status!r}")
        reason = row.get("reason")
        if not isinstance(reason, str) or len(reason.strip()) < 12:
            raise ValueError(f"{route_id}: explicit audit reason is missing or too short")
        if status in {"verified", "repaired"}:
            checks = row.get("checks")
            required = {
                "originIdentity",
                "endpointIdentity",
                "traversalContinuity",
                "acquisitionTruth",
                "acquisitionConditions",
            }
            if not isinstance(checks, dict) or set(checks) != required or any(
                checks.get(key) != "verified" for key in required
            ):
                raise ValueError(f"{route_id}: formal audit must contain five explicit verified checks")
            if row.get("visualProjectionStatus") not in {"verified", "unverified"}:
                raise ValueError(f"{route_id}: explicit visualProjectionStatus is missing")
            reviewed_hashes = row.get("reviewedDeclarationSha256")
            if not isinstance(reviewed_hashes, dict) or not isinstance(reviewed_hashes.get(route_id), str):
                raise ValueError(
                    f"{route_id}: frozen reviewedDeclarationSha256 is required; current content cannot self-approve"
                )
            reviewed_refs = row.get("reviewedSourceRefs")
            if not isinstance(reviewed_refs, list) or len(reviewed_refs) < 2:
                raise ValueError(
                    f"{route_id}: frozen reviewedSourceRefs must contain independent online and local evidence"
                )
            for field in ("reviewedRelationSha256", "reviewedEndpointSha256"):
                if not isinstance(row.get(field), str) or len(row[field]) != 64:
                    raise ValueError(f"{route_id}: frozen {field} is required")
            receipt = row.get("semanticReviewReceipt")
            if not isinstance(receipt, dict) or receipt.get("schema") != "elden-ring-semantic-review-receipt@1":
                raise ValueError(f"{route_id}: semantic review receipt is required")
            if receipt.get("reviewedDeclarationSha256") != reviewed_hashes.get(route_id):
                raise ValueError(f"{route_id}: semantic receipt does not bind the reviewed declaration")
            if receipt.get("fields") != SEMANTIC_REVIEW_FIELDS:
                raise ValueError(f"{route_id}: semantic receipt field allowlist is incomplete")
            if receipt.get("evidenceBindingSha256") != evidence_receipt_digest(row):
                raise ValueError(f"{route_id}: semantic evidence receipt digest is stale")
        result[route_id] = row
    return result


def validate_frozen_source_refs(refs: list[dict[str, Any]], snapshot_root: Path, route_id: str) -> None:
    kinds = {ref.get("kind") for ref in refs if isinstance(ref, dict)}
    if not {"online", "local"} <= kinds:
        raise ValueError(f"{route_id}: frozen source refs must include online and local evidence")
    for ref in refs:
        if not isinstance(ref, dict):
            raise ValueError(f"{route_id}: frozen source ref is not an object")
        path_value = ref.get("path")
        needle = ref.get("needle")
        digest = ref.get("sha256")
        if not isinstance(path_value, str) or not isinstance(needle, str) or not (12 <= len(needle) <= 1600):
            raise ValueError(f"{route_id}: malformed frozen source ref")
        path = Path(path_value)
        if ref.get("kind") == "online":
            # Resolve BOTH sides: an isolated clean rebuild reaches the evidence
            # directory through a symlink, and an unresolved containment check
            # would reject every reviewed ref and revoke the whole formal route
            # set into unwitnessed candidates (reproduced 2026-09-17 from frozen
            # ZCode commit cec6343).
            path = (ROOT / path).resolve()
            allowed = (ROOT / ".local-work" / "route-evidence-article-text").resolve()
        elif ref.get("kind") == "local":
            # Retain the source spelling in the receipt. The pinned extraction owns the relative tail.
            # 原凭据保留历史路径，读取时把同一版本的相对文件名接到指定解包目录下。
            normalized = path_value.replace("\\", "/")
            _, marker, tail = normalized.partition("/local-snapshots/elden-ring-20260818/")
            if marker:
                path = snapshot_root / tail
            path = path.resolve()
            allowed = snapshot_root
        else:
            raise ValueError(f"{route_id}: unsupported frozen source kind {ref.get('kind')!r}")
        try:
            path.relative_to(allowed)
        except ValueError as exc:
            raise ValueError(f"{route_id}: frozen source path escapes its evidence root: {path}") from exc
        if not path.is_file():
            raise ValueError(f"{route_id}: frozen source file is missing: {path}")
        raw = path.read_bytes()
        if hashlib.sha256(raw).hexdigest() != digest:
            raise ValueError(f"{route_id}: frozen source digest changed: {path}")
        if needle not in raw.decode("utf-8"):
            raise ValueError(f"{route_id}: frozen source needle is absent: {path}")


def validate_frozen_route(
    route: dict[str, Any],
    fact: dict[str, Any],
    relation: dict[str, Any],
    endpoint: dict[str, Any],
) -> None:
    route_id = route["routeId"]
    frozen_hashes = fact.get("reviewedDeclarationSha256") or {}
    if frozen_hashes.get(route_id) != canonical(semantic_declaration(route)):
        raise ValueError(
            f"{route_id}: current declaration differs from the frozen reviewed digest; explicit re-review required"
        )
    receipt = fact.get("semanticReviewReceipt") or {}
    if receipt.get("reviewedDeclarationSha256") != frozen_hashes.get(route_id):
        raise ValueError(f"{route_id}: semantic review receipt does not bind the declaration")
    if receipt.get("evidenceBindingSha256") != evidence_receipt_digest(fact):
        raise ValueError(f"{route_id}: semantic evidence receipt is stale")
    if fact.get("reviewedRelationSha256") != relation_digest(relation):
        raise ValueError(f"{route_id}: acquisition relation changed after review")
    if fact.get("reviewedEndpointSha256") != endpoint_digest(endpoint):
        raise ValueError(f"{route_id}: physical endpoint changed after review")
