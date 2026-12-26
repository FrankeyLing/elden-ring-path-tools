"""Inspect public-source records without a network connection.
离线查询已留存的公开来源记录。
"""

import json
from pathlib import Path

from player_entity_read_model import normalize_search

from .chunks import decode_online_chunks


def _matches_map(value, target):
    return not target or value == target or value.startswith(target + "_")


def _page(schema, query, records, **extra):
    rows = records[:query["limit"]]
    return {
        "schema": "elden-ring-reachability-map/" + schema + "@1",
        "query": query,
        "record_count": len(rows),
        "total_matches": len(records),
        "records": rows,
        "routeable": False,
        **extra,
    }


def _parts(root: Path, dataset, count):
    directory = root / "source-snapshots"
    return [directory / f"mapforgoblins-{dataset}-part{part}-20260818.json" for part in range(1, count + 1)]


def _collection(record, items):
    aliases = record.get("online_name_aliases", {})
    name_to_requirement = {}
    for required_name in record.get("required_item_names", []):
        for candidate in [required_name, *aliases.get(required_name, [])]:
            name_to_requirement[str(candidate).casefold()] = required_name
    evidence = []
    for index, row in enumerate(items):
        matched_requirements = sorted(
            {
                name_to_requirement[str(item.get("name")).casefold()]
                for item in row[4]
                if item.get("name") and str(item.get("name")).casefold() in name_to_requirement
            }
        )
        if not matched_requirements:
            continue
        evidence.append(
            {
                "source_index": index,
                "map": row[0],
                "position": [row[1], row[2], row[3]],
                "items": row[4],
                "matched_requirements": matched_requirements,
                "category": row[5],
                "source": row[6],
                "guaranteed": row[7],
            }
        )
    return evidence


def enrich_boss_record(record, bindings):
    enriched = dict(record)
    binding = bindings.get(int(record["source_index"]))
    if not binding:
        return enriched
    candidates = list(enriched.get("formal_candidates") or [])
    if binding["formal_id"] not in candidates:
        candidates.append(binding["formal_id"])
    enriched["formal_candidates"] = candidates
    enriched["formal_binding"] = {
        "formal_id": binding["formal_id"],
        "binding_basis": binding["binding_basis"],
        "identity_only": True,
        "routeable": False,
    }
    return enriched


def achievements(root, *, q="", category="", coverage="", limit=100):
    search = q.casefold()
    category = category.casefold()
    coverage_state = coverage.casefold()
    payload = json.loads((root / "entities/achievements.json").read_bytes())
    items = None
    records = []
    for record in payload["records"]:
        search_text = " / ".join(
            str(value or "")
            for value in (
                record.get("canonical_id"),
                record.get("name"),
                record.get("description"),
                *record.get("required_item_names", []),
            )
        )
        if search and search not in search_text.casefold():
            continue
        if category and str(record.get("category", "")).casefold() != category:
            continue
        if coverage_state and str(record.get("coverage_state", "")).casefold() != coverage_state:
            continue
        records.append(record)
    enriched_records = []
    text_location_evidence = payload.get("online_text_location_evidence", {})
    for record in records:
        enriched = dict(record)
        enriched["online_text_location_evidence"] = list(
            text_location_evidence.get(enriched.get("canonical_id"), [])
        )
        if enriched.get("category") == "collection":
            if items is None:
                items = decode_online_chunks(_parts(root, "item-index", 30))
            enriched["online_item_evidence"] = _collection(enriched, items)
        enriched_records.append(enriched)
    records = enriched_records

    return _page("achievement-query", {"q": search, "category": category, "coverage": coverage_state, "limit": limit},
                 records, source=payload["source"], online_item_evidence_source={
                     "source_id": "map_for_goblins", "commit": "324a895ba51d6091534578c2ce194d0c6720edc2",
                     "captured_on": "2026-08-18",
                 })


def map_points(root, *, q="", formal_id="", limit=100):
    search = normalize_search(q)
    records = []
    for path in _parts(root, "map-points", 3):
        payload = json.loads(path.read_bytes())
        for row in payload["records"]:
            names = row[9] or []
            candidates = row[10] or []
            if search and search not in " / ".join(names).casefold():
                continue
            if formal_id and formal_id not in candidates:
                continue
            records.append(
                {
                    "source_index": row[0],
                    "id": row[1],
                    "icon_id": row[2],
                    "area_no": row[3],
                    "grid_x": row[4],
                    "grid_z": row[5],
                    "position": [row[6], row[7], row[8]],
                    "names": names,
                    "formal_candidates": candidates,
                }
            )
    return _page("online-map-points-query", {"q": search, "formal_id": formal_id, "limit": limit}, records)


def coordinate_map(root, *, map_id, limit=20000):
    rows = json.loads((root / "entities/online-item-map-records.json").read_bytes())["records"]
    points = []
    for row in rows:
        if row.get("map") != map_id:
            continue
        pos = row.get("position") or {}
        if not all(
            isinstance(pos.get(axis), (int, float)) for axis in ("x", "y", "z")
        ):
            continue
        point = {
            "x": pos["x"],
            "y": pos["y"],
            "z": pos["z"],
            "part": row.get("part"),
            "items": row.get("items"),
            "broadCategory": row.get("broadCategory"),
        }
        points.append(point)
        if len(points) >= limit:
            break
    bounds = None
    if points:
        xs = [p["x"] for p in points]
        ys = [p["y"] for p in points]
        zs = [p["z"] for p in points]
        bounds = {
            "minX": min(xs), "maxX": max(xs),
            "minY": min(ys), "maxY": max(ys),
            "minZ": min(zs), "maxZ": max(zs),
        }
    return {
        "schema": "elden-ring-reachability-map/coordinate-map@1",
        "mapId": map_id,
        "recordCount": len(points),
        "bounds": bounds,
        "coordinateSpace": "game_world_xyz",
        "points": points,
        "routeable": False,
        "playerRouteable": False,
    }


def grace_positions(root, *, map_id="", q="", include_dummy=False, limit=500):
    search = q.casefold()

    def map_key(row):
        return f"m{int(row[1]):02d}_{int(row[2]):02d}_{int(row[3]):02d}"

    payload = json.loads((root / "source-snapshots/mapforgoblins-grace-positions-20260818.json").read_bytes())
    records = []
    for row in payload["records"]:
        row_map = map_key(row)
        region_text = " / ".join(str(value or "") for value in (row[8], row[10]))
        if row[11] and not include_dummy:
            continue
        if not _matches_map(row_map, map_id):
            continue
        if search and search not in region_text.casefold():
            continue
        records.append(
            {
                "source_index": row[0],
                "map": row_map,
                "area_no": row[1],
                "grid_x": row[2],
                "grid_z": row[3],
                "position": [row[4], row[5], row[6]],
                "sub_region": row[8],
                "major_region": row[10],
                "dummy": row[11],
            }
        )
    return _page("online-grace-position-query", {
        "q": search, "map": map_id, "include_dummy": include_dummy, "limit": limit,
    }, records)


def named_grace_positions(root, *, map_id="", q="", limit=500):
    search = q.casefold()
    payload = json.loads((root / "entities/local-grace-positions.json").read_bytes())
    records = []
    for record in payload["records"]:
        row_map = str(record.get("map_id") or "")
        if not _matches_map(row_map, map_id):
            continue
        if search:
            search_text = f"{row_map} {record.get('entity_id') or ''}".casefold()
            if search not in search_text:
                continue
        records.append(record)
    return _page("local-grace-position-query", {"q": search, "map": map_id, "limit": limit}, records,
                 source=payload.get("source"), coordinate_space=payload.get("source", {}).get("coordinate_space", "game_local_xyz"))


def boss_positions(root, *, map_id="", q="", formal_id="", limit=500):
    search = q.casefold()
    payload = json.loads((root / "source-snapshots/mapforgoblins-boss-positions-20260818.json").read_bytes())
    identities = json.loads((root / "entities/boss-identity-bindings.json").read_bytes())
    bindings = {int(record["source_index"]): record for record in identities["records"]}
    records = []
    for row in payload["records"]:
        row_map = str(row[2] or "")
        if search and search not in str(row[1] or "").casefold():
            continue
        if not _matches_map(row_map, map_id):
            continue
        record = enrich_boss_record(
            {
                "source_index": row[0],
                "name": row[1],
                "map": row_map,
                "area_no": row[3],
                "grid_x": row[4],
                "grid_z": row[5],
                "position": [row[6], row[7], row[8]],
                "model": row[9],
                "npc_param_id": row[10],
                "formal_candidates": row[13] or [],
            },
            bindings,
        )
        if formal_id and formal_id not in (record.get("formal_candidates") or []):
            continue
        records.append(record)
    return _page("online-boss-position-query", {
        "q": search, "map": map_id, "formal_id": formal_id, "limit": limit,
    }, records, identity_binding_snapshot="boss-identity-bindings@1", identity_binding_count=len(bindings))


def conversions(root, *, map_id="", limit=500):
    def map_key(area, grid_x, grid_z):
        if area is None or grid_x is None or grid_z is None:
            return None
        return f"m{int(area):02d}_{int(grid_x):02d}_{int(grid_z):02d}"

    records = []
    for source_kind in ("base", "dlc"):
        path = root / "source-snapshots" / f"mapforgoblins-map-conversions-{source_kind}-20260818.json"
        payload = json.loads(path.read_bytes())
        for row in payload["records"]:
            source_map = map_key(row[1], row[2], row[3])
            destination_map = map_key(row[7], row[8], row[9])
            source_match = bool(source_map) and _matches_map(source_map, map_id)
            destination_match = bool(destination_map) and _matches_map(destination_map, map_id)
            if not (source_match or destination_match):
                continue
            side = "source" if source_match else "destination"
            position = [row[4], row[5], row[6]] if side == "source" else [row[10], row[11], row[12]]
            records.append(
                {
                    "source_index": row[0],
                    "dataset": source_kind,
                    "source_map": source_map,
                    "source_position": [row[4], row[5], row[6]],
                    "destination_map": destination_map,
                    "destination_position": [row[10], row[11], row[12]],
                    "current_map": map_id,
                    "current_side": side,
                    "position": position,
                    "is_base_point": bool(row[13]),
                }
            )
    return _page("online-map-conversion-query", {"map": map_id, "limit": limit}, records)


def items(root, *, map_id="", q="", category="", source="", limit=100):
    search, category, source = q.casefold(), category.casefold(), source.casefold()
    rows = decode_online_chunks(_parts(root, "item-index", 30))
    records = []
    for index, row in enumerate(rows):
        item_text = json.dumps(row[4], ensure_ascii=False).casefold()
        if search and search not in item_text:
            continue
        if category and str(row[5] or "").casefold() != category:
            continue
        if not _matches_map(str(row[0] or ""), map_id):
            continue
        if source and str(row[6] or "").casefold() != source:
            continue
        records.append(
            {
                "source_index": index,
                "map": row[0],
                "position": [row[1], row[2], row[3]],
                "items": row[4],
                "category": row[5],
                "source": row[6],
                "guaranteed": row[7],
            }
        )
    return _page("online-item-query", {
        "q": search, "map": map_id, "category": category, "source": source, "limit": limit,
    }, records)


def entities(root, *, map_id="", q="", kind="", limit=100):
    search, kind = q.casefold(), kind.casefold()
    rows = decode_online_chunks(_parts(root, "entity-index", 22))
    records = []
    for index, row in enumerate(rows):
        row_map = str(row[1] or "")
        row_kind = str(row[6] or "").casefold()
        search_text = " / ".join(str(value or "") for value in (row[0], row[5], row[7]))
        if search and search not in search_text.casefold():
            continue
        if kind and row_kind != kind:
            continue
        if not _matches_map(row_map, map_id):
            continue
        records.append(
            {
                "source_index": index,
                "entity_id": row[0],
                "map": row[1],
                "position": [row[2], row[3], row[4]],
                "model": row[5],
                "kind": row[6],
                "name": row[7],
            }
        )
    return _page("online-entity-query", {"q": search, "map": map_id, "kind": kind, "limit": limit}, records)


def gathering(root, *, map_id="", q="", limit=100):
    search = q.casefold()
    rows = decode_online_chunks(_parts(root, "gathering-index", 32))
    records = []
    for index, row in enumerate(rows):
        row_map = str(row[2] or "")
        search_text = " / ".join(str(value or "") for value in (row[0], row[1], row[10], row[11]))
        if search and search not in search_text.casefold():
            continue
        if not _matches_map(row_map, map_id):
            continue
        records.append(
            {
                "source_index": index,
                "model": row[0],
                "name": row[1],
                "map": row[2],
                "area": row[3],
                "position": [row[7], row[8], row[9]],
                "entity_id": row[10],
                "instance_id": row[11],
            }
        )
    return _page("online-gathering-query", {"q": search, "map": map_id, "limit": limit}, records)


TARGETS = frozenset({
    "er-guide-items-caelid-04-20260818",
    "er-guide-items-caelid-06-20260818",
    "er-guide-items-dlc-scadu-altus-01-20260818",
    "er-guide-items-dlc-scadu-altus-02-20260818",
    "er-guide-items-dlc-scadu-altus-04-20260818",
    "er-guide-items-dlc-scadu-altus-05-20260818",
    "er-guide-items-dlc-scadu-altus-07-20260818",
    "er-guide-items-dragonbarrow-02-20260818",
})


def route_targets(root, *, snapshot):
    if snapshot not in TARGETS:
        raise ValueError("Unknown route target item snapshot")
    return json.loads((root / "source-snapshots" / (snapshot + ".json")).read_bytes())


QUERIES = {
    "catalog/achievements": achievements,
    "catalog/route-target-items": route_targets,
    "catalog/map-points": map_points,
    "catalog/coordinate-map": coordinate_map,
    "catalog/grace-positions": grace_positions,
    "catalog/named-grace-positions": named_grace_positions,
    "catalog/boss-positions": boss_positions,
    "catalog/map-conversions": conversions,
    "catalog/online-items": items,
    "catalog/entities": entities,
    "catalog/gathering": gathering,
}
