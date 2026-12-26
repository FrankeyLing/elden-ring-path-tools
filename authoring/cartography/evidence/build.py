#!/usr/bin/env python3
"""Build the content-versioned evidence/source/route/component cache."""
from __future__ import annotations

import json
from pathlib import Path

ROOT = Path.cwd().resolve(strict=True)
from cartography.evidence.cache import EvidenceCache  # noqa: E402


ENTITIES = ROOT / "data" / "v1" / "entities"
SOURCE_MANIFEST = ENTITIES / "formal-occurrence-route-sources.json"
ROUTES = ENTITIES / "formal-composable-acquisition-routes-v5.json"
CACHE = ROOT / ".local-work" / "evidence-cache" / "evidence-cache.json"


def read(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def build() -> dict:
    source_payload = read(SOURCE_MANIFEST)
    route_payload = read(ROUTES)
    cache = EvidenceCache(CACHE, root=ROOT)
    cache.begin()
    for source in sorted(source_payload.get("sources", []), key=lambda row: str(row.get("sourceId"))):
        source_id = source.get("sourceId")
        if not source_id:
            raise ValueError("source manifest contains a row without sourceId")
        cache.read_source(source_id, source.get("articleTextPath", ""), source.get("articleTextSha256"))

    for bundle in route_payload.get("proofBundles", []):
        route_id = bundle.get("routeId")
        if not route_id:
            continue
        route = next(
            (row for row in route_payload.get("routes", []) if row.get("routeId") == route_id),
            {},
        )
        components = [
            f"map:{route.get('mapId')}",
            f"relation:{route.get('relationId')}",
            *(f"entity:{entity_id}" for entity_id in route.get("entityIds", [])),
            f"edge:{bundle.get('edgeId')}",
        ]
        for atom in bundle.get("atoms", []):
            source_id = atom.get("sourceId")
            if source_id:
                cache.add_reference(route_id=route_id, source_id=source_id, components=components)

    # Invalidation is only a prediction.  Consume it through the actual
    # route-reference review/rebuild pass so the reported execution counters
    # describe work performed by this build, not the size of a set.
    for route_id in sorted(cache.affected_route_ids()):
        source_ids = cache.route_index.get(route_id, set())
        reviewed = bool(source_ids) and all(
            source_id in cache.sources and isinstance(cache.sources[source_id].get("lines"), list)
            for source_id in source_ids
        )
        if not reviewed:
            continue
        cache.record_re_review(route_id)
        # The route's derived evidence/reference index was rebuilt immediately
        # above by add_reference; record that fact only after the pass succeeds.
        cache.record_rebuild(route_id)

    payload = cache.save(extra_stats={
        "sourceCount": len(cache.sources),
        "routeCount": len(cache.route_index),
        "componentCount": len(cache.component_index),
    })
    return payload


def main() -> int:
    payload = build()
    stats = payload["lastBuild"]
    print(
        "PASS evidence cache: "
        + " ".join(
            f"{key}={stats[key]}"
            for key in (
                "sourceCount", "routeCount", "componentCount", "sourceReads",
                "parseCount", "cacheHits", "cacheMisses", "references",
                "reReviewCount", "rebuildCount",
            )
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
