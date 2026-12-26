#!/usr/bin/env python3
"""Content-addressed evidence parsing cache used by local builders.

The cache is deliberately a build artifact under ``.local-work``.  Tracked
route declarations and source manifests remain authoritative; this file only
memoizes verified article text and indexes references by route, source, and
semantic component.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any


SCHEMA = "elden-ring-evidence-cache@1"
PARSER_VERSION = "deterministic-dom-article-text@2"


def _sha256(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


class EvidenceCache:
    """Reuse verified source parsing while keeping all indexes deterministic."""

    def __init__(self, path: Path, *, root: Path | None = None) -> None:
        self.path = Path(path)
        self.root = Path(root) if root is not None else self.path.parents[2]
        self.previous = self._load()
        self.sources: dict[str, dict[str, Any]] = {}
        self.route_index: dict[str, set[str]] = {}
        self.source_index: dict[str, set[str]] = {}
        self.component_index: dict[str, set[str]] = {}
        self._lines: dict[str, list[str]] = {}
        self.changed_source_ids: set[str] = set()
        # Dependency invalidation predicts the routes that need attention.  A
        # builder must explicitly record the routes it actually re-reviewed
        # and rebuilt; those counters must not be inferred from the prediction.
        self.re_reviewed_route_ids: set[str] = set()
        self.rebuilt_route_ids: set[str] = set()
        self._started = False
        self.stats = {
            "sourceReads": 0,
            "parseCount": 0,
            "cacheHits": 0,
            "cacheMisses": 0,
            "references": 0,
        }

    def _load(self) -> dict[str, Any]:
        if not self.path.is_file():
            return {"schema": SCHEMA, "sources": {}, "indexes": {}}
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, TypeError, ValueError, json.JSONDecodeError):
            return {"schema": SCHEMA, "sources": {}, "indexes": {}}
        if payload.get("schema") != SCHEMA:
            return {"schema": SCHEMA, "sources": {}, "indexes": {}}
        return payload

    def begin(self) -> None:
        if self._started:
            raise RuntimeError("evidence cache build already started")
        self._started = True

    def read_source(self, source_id: str, article_path: str | Path, expected_sha256: str | None = None) -> list[str]:
        if not self._started:
            self.begin()
        if source_id in self._lines:
            return self._lines[source_id]
        path = Path(article_path)
        if not path.is_absolute():
            path = self.root / path
        if not path.is_file():
            raise ValueError(f"missing deterministic article text for {source_id!r}: {path}")
        raw = path.read_bytes()
        self.stats["sourceReads"] += 1
        digest = _sha256(raw)
        if expected_sha256 and expected_sha256 != digest:
            raise ValueError(
                f"article text digest mismatch for {source_id!r}: "
                f"manifest={expected_sha256} actual={digest}"
            )
        previous = self.previous.get("sources", {}).get(source_id, {})
        if (
            previous.get("contentSha256") == digest
            and previous.get("parserVersion") == PARSER_VERSION
            and isinstance(previous.get("lines"), list)
        ):
            lines = [str(line) for line in previous["lines"]]
            self.stats["cacheHits"] += 1
        else:
            lines = raw.decode("utf-8").splitlines()
            self.stats["parseCount"] += 1
            self.stats["cacheMisses"] += 1
            self.changed_source_ids.add(source_id)
        self._lines[source_id] = lines
        self.sources[source_id] = {
            "path": str(path.relative_to(self.root)) if path.is_relative_to(self.root) else str(path),
            "contentSha256": digest,
            "parserVersion": PARSER_VERSION,
            "lineCount": len(lines),
            "lines": lines,
        }
        return lines

    def add_reference(
        self,
        *,
        route_id: str,
        source_id: str,
        components: list[str] | tuple[str, ...] = (),
    ) -> None:
        self.stats["references"] += 1
        self.route_index.setdefault(str(route_id), set()).add(str(source_id))
        self.source_index.setdefault(str(source_id), set()).add(str(route_id))
        for component in components:
            if component:
                self.component_index.setdefault(str(component), set()).add(str(route_id))

    def record_re_review(self, route_id: str) -> None:
        """Record a route whose evidence was actually re-reviewed this build."""
        self.re_reviewed_route_ids.add(str(route_id))

    def record_rebuild(self, route_id: str) -> None:
        """Record a route whose derived output was actually rebuilt this build."""
        self.rebuilt_route_ids.add(str(route_id))

    def affected_route_ids(self) -> set[str]:
        """Return the dependency prediction for the current source changes."""
        previous_source_index = self.previous.get("indexes", {}).get("source", {})
        affected_route_ids: set[str] = set()
        for source_id in self.changed_source_ids:
            affected_route_ids.update(previous_source_index.get(source_id, []))
            affected_route_ids.update(self.source_index.get(source_id, set()))
        return affected_route_ids & set(self.route_index)

    def save(self, *, extra_stats: dict[str, Any] | None = None) -> dict[str, Any]:
        if not self._started:
            self.begin()
        indexes = {
            "route": {key: sorted(values) for key, values in sorted(self.route_index.items())},
            "source": {key: sorted(values) for key, values in sorted(self.source_index.items())},
            "component": {key: sorted(values) for key, values in sorted(self.component_index.items())},
        }
        affected_route_ids = self.affected_route_ids()
        current_route_ids = set(self.route_index)
        payload = {
            "schema": SCHEMA,
            "sources": {key: self.sources[key] for key in sorted(self.sources)},
            "indexes": indexes,
            "lastBuild": {
                **self.stats,
                "changedSourceCount": len(self.changed_source_ids),
                "changedSourceIds": sorted(self.changed_source_ids),
                "affectedRouteCount": len(affected_route_ids),
                "affectedRouteIds": sorted(affected_route_ids),
                "unaffectedRouteCount": len(current_route_ids - affected_route_ids),
                "reReviewCount": len(self.re_reviewed_route_ids),
                "reReviewRouteIds": sorted(self.re_reviewed_route_ids),
                "rebuildCount": len(self.rebuilt_route_ids),
                "rebuildRouteIds": sorted(self.rebuilt_route_ids),
                **(extra_stats or {}),
            },
        }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_name(f".{self.path.name}.tmp-{os.getpid()}")
        temporary.write_text(json.dumps(payload, ensure_ascii=False, sort_keys=True) + "\n", encoding="utf-8")
        os.replace(temporary, self.path)
        return payload
