#!/usr/bin/env python3
"""Build the player-facing entity and acquisition query projection.

This is deliberately separate from the route packages. Entity records remain
searchable even when they have no formal route node or topology anchor yet.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from cartography.acquisition.maps import enrich_endpoint, load_map_index, summarize_endpoint_map_bindings
from cartography.acquisition.identity import physical_instance_id, physical_instance_key
from cartography.acquisition.access import load_player_formal_access

ROOT = Path.cwd().resolve(strict=True)
DATA = ROOT / "data" / "v1"
MESSAGE_REGIONS_FILE = DATA / "entities" / "msb-message-regions.json"
SUMMON_ENDPOINTS_FILE = DATA / "entities" / "summon-endpoints.json"

FORMAL_ROUTE_OVERRIDES_FILE = DATA / "entities" / "formal-route-acquisition-overrides.json"
MATERIAL_SHOP_BATCH_FILE = DATA / "entities" / "material-shop-batch.json"
BELL_BEARING_ACQ_FILE = DATA / "entities" / "material-shop-bell-bearing-acquisition.json"
BOSS_REWARD_ENDPOINTS_FILE = DATA / "entities" / "boss-reward-endpoints.json"
FORMAL_OCCURRENCE_ROUTE_EVIDENCE_FILE = DATA / "entities" / "formal-occurrence-route-evidence.json"

# Category aliases are search vocabulary, not extra entities.  They keep a
# category query complete when an official display name omits the category
# word, as happens for unique Spirit Ash names such as Lhutel the Headless.
CATEGORY_SEARCH_ALIASES = {
    "spirit_ash": ["骨灰", "Spirit Ash", "Spirit Ashes"],
    "armor": ["防具", "护甲", "Armor"],
    "armor_set": ["防具套装", "套装", "Armor Set", "Armor Sets"],
    "grave_glovewort": ["铃兰", "墓地铃兰", "Grave Glovewort"],
    "ghost_glovewort": ["铃兰", "灵依墓地铃兰", "Ghost Glovewort"],
    "note": ["讯息", "情报", "便条", "文书", "纸条", "Note", "Letter", "Document"],
    "scroll": ["卷轴", "Scroll"],
    "prayerbook": ["祷书", "祷告书", "Prayerbook"],
    # Chapter-4 category vocabulary: official names often omit the category
    # word, so the category words themselves must stay searchable (contract
    # 5.x "可搜索" and stage-two category queries).
    "landmark": ["地标", "Landmark"],
    "multiplayer_item": ["联机", "联机道具", "multiplayer"],
    "elite": ["精英", "精英敌人", "精英怪", "Elite"],
    "invader": ["入侵者", "红灵", "红灵入侵", "Invader"],
    "boss": ["BOSS", "Boss"],
    "incantation": ["祷告", "祈祷", "Incantation"],
    "sorcery": ["魔法", "Sorcery"],
    "sorcery_and_incantation": ["魔法", "祷告", "咒术"],
    "ash_of_war": ["战灰", "Ash of War"],
    "accessory": ["护符", "Talisman", "Accessory"],
    "bell_bearing": ["铃珠", "Bell Bearing"],
    "cookbook": ["制作笔记", "制作书", "Cookbook"],
    "tool": ["工具", "Tool"],
    "painting": ["绘画", "Painting"],
    "gesture": ["表情", "动作", "表情动作", "Gesture"],
    "remembrance": ["追忆", "Remembrance"],
    "great_rune": ["大卢恩", "Great Rune"],
    "key_item": ["钥匙", "关键道具", "Key Item"],
    "stone_sword_key": ["石剑钥匙", "Stone Sword Key"],
    "jar": ["壶", "Pot"],
    "crystal_tear": ["露滴", "Tear"],
    "golden_rune": ["黄金卢恩", "Golden Rune"],
    "hero_rune": ["英雄卢恩", "Hero's Rune"],
    "consumable": ["消耗品", "消耗道具", "Consumable"],
    "puzzle": ["谜题", "Puzzle"],
    "fixed_message": ["留言", "固定留言", "fixed message"],
    "teleport": ["传送", "传送机关", "传送门目的地", "teleport"],
    "mausoleum": ["灵庙", "漫游灵庙", "漫步灵庙", "Mausoleum"],
    "spirit_spring": ["灵泉", "Spirit Spring"],
    "caravan": ["车队", "Caravan"],
    "well": ["升降井", "入口井", "出口井", "Well"],
    "merchant": ["商人", "Merchant"],
    "npc": ["剧情角色", "友方角色", "NPC"],
    "hidden_passage": ["暗门", "隐藏通道", "Hidden Passage"],
    "furnace_golem": ["燃炉魔像", "炉像", "Furnace Golem"],
}

WEAPON_FAMILY_SEARCH_ALIASES = {
    "melee": ["近战", "近戰", "Melee"],
    "bow": ["弓", "弓箭", "Bow"],
    "crossbow": ["弩", "弩箭", "Crossbow"],
    "ballista": ["弩炮", "大弩", "Ballista"],
    "staff": ["法杖", "Staff"],
    "sacred_seal": ["圣印记", "聖印記", "Sacred Seal"],
    "shield": ["盾牌", "盾", "Shield"],
    "torch": ["火把", "Torch"],
    "hand_to_hand": ["徒手", "拳脚", "Hand-to-Hand"],
    "perfume": ["调香瓶武器", "調香瓶武器", "Perfume"],
}

# Graph-derived route records remain available for topology research, but do
# not represent additional game entities in the default player catalog.
TECHNICAL_NODE_COORDINATE_TYPES = {"evidence_route_semantic_node"}
TECHNICAL_NODE_KINDS = {"acquisition_endpoint"}
TECHNICAL_NODE_ENTITY_TYPES = {"pickup_point"}


def load(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def copy_name(name: dict[str, Any] | None) -> dict[str, str]:
    name = name or {}
    return {key: str(value) for key, value in name.items() if value}


def summary_node(node: dict[str, Any], *, routeable: bool = False) -> dict[str, Any]:
    return {
        "id": node["id"],
        "label": node.get("label") or node["id"],
        "kind": node.get("kind") or "other",
        "entityType": node.get("entityType"),
        "region": node.get("region"),
        "layer": node.get("layer"),
        "floor": node.get("floor"),
        "map": node.get("map"),
        "position": node.get("position"),
        "x": node.get("x"),
        "y": node.get("y"),
        "verificationState": node.get("verificationState"),
        "routeable": routeable,
    }


def compact_acquisition(
    relation: dict[str, Any],
    endpoints: list[dict[str, Any]],
    topology_binding: dict[str, Any],
) -> dict[str, Any]:
    keep = {
        key: relation[key]
        for key in (
            "id", "from", "method", "lot", "evidence", "verification",
            "acquisitionCondition",
            "items", "price", "costType", "stock", "lineupRow", "materialCost",
            "sourceNpcParamRows", "sellerStatus", "merchantShopBinding",
            "sourceItemLotRows", "eventRewardBinding", "talkItemLotBinding",
            "questRewardBinding", "onlineMapMarker", "craftRecipe", "localRecipe",
            "pickupLocationBinding", "pickupEndpointStatus", "initialLoadoutBinding",
            "onlineMapIdentityOverride",
        )
        if key in relation
    }
    if endpoints:
        keep["endpointInstances"] = endpoints
    keep["topologyBinding"] = topology_binding
    return keep


def iter_relation_targets(items):
    """Yield each item row with a flag for its first entity target in this relation.

    One native relation may list the same item in multiple drop slots or marker
    rows.  Those rows stay in the compact relation payload, but the player index
    stores one relation edge per canonical target entity.
    """

    seen_targets: set[str] = set()
    for item in items or []:
        item_id = item.get("item")
        first_target = isinstance(item_id, str) and bool(item_id) and item_id not in seen_targets
        if first_target:
            seen_targets.add(item_id)
        yield item, first_target


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path,
                        default=DATA / "entities" / "player-entity-index.json")
    args = parser.parse_args()

    registry = load(DATA / "entities" / "entity-registry.json")
    locations = load(DATA / "entities" / "location-catalog.json")
    gaps = load(DATA / "entities" / "gap-catalog.json")
    acquisitions = load(DATA / "entities" / "acquisition-registry.json")
    pickups = load(DATA / "entities" / "pickup-location-bindings.json")
    reinforce = load(DATA / "entities" / "reinforce-catalog.json")
    graph = load(DATA / "graph-v1.json")
    messages = load(MESSAGE_REGIONS_FILE)
    summon_endpoints = load(SUMMON_ENDPOINTS_FILE)
    formal_route_overrides = load(FORMAL_ROUTE_OVERRIDES_FILE)
    formal_access_bindings = load_player_formal_access()
    material_shop_batch = load(MATERIAL_SHOP_BATCH_FILE)
    bell_bearing_acq = load(BELL_BEARING_ACQ_FILE)
    boss_reward_endpoints = load(BOSS_REWARD_ENDPOINTS_FILE)
    formal_occurrence_route_evidence = load(FORMAL_OCCURRENCE_ROUTE_EVIDENCE_FILE)
    topology_map_index = load_map_index(
        DATA / "entities" / "local-abstract-topology-graph.json"
    )

    # Keep route-state requirements attached to the exact formal endpoint
    # rather than collapsing them into the acquisition relation.  A relation
    # may have several physical endpoints and several routes with different
    # quest/phase requirements; the selected endpoint must not inherit the
    # wrong state from a sibling route.
    graph_edges_by_id = {
        str(edge.get("id")): edge
        for edge in graph.get("edges", [])
        if edge.get("id")
    }
    formal_route_condition_ids: dict[str, list[str]] = {}
    for route in formal_occurrence_route_evidence.get("routes", []):
        condition_ids = {
            str(condition_id)
            for edge_id in route.get("pathEdgeIds", [])
            for condition_id in (graph_edges_by_id.get(str(edge_id), {}).get("requires") or [])
        }
        formal_route_condition_ids[str(route.get("routeId"))] = sorted(condition_ids)

    records: dict[str, dict[str, Any]] = {}
    entity_aliases: dict[str, str] = dict(registry.get("entityAliases", {}))

    def ensure(
        entity_id: str,
        *,
        kind: str = "unknown",
        category: str | None = None,
        name: dict[str, Any] | None = None,
        source: str,
        aliases: list[str] | None = None,
        properties: dict[str, Any] | None = None,
        verification: str | None = None,
    ) -> dict[str, Any]:
        record = records.get(entity_id)
        if record is None:
            record = {
                "id": entity_id,
                "kind": kind,
                "category": category or kind,
                "name": copy_name(name) or {"en": entity_id},
                "aliases": [],
                "sources": [],
                "properties": properties or {},
                "topology": {
                    "status": "not_bound",
                    "graphNodes": [],
                    "relations": [],
                },
                "acquisitions": [],
                "reinforcementOutgoing": [],
                "reinforcementIncoming": [],
                "setMembership": [],
            }
            records[entity_id] = record
        if kind != "unknown" and record["kind"] == "unknown":
            record["kind"] = kind
        if category and record["category"] in (None, "unknown"):
            record["category"] = category
        if name:
            for key, value in copy_name(name).items():
                record["name"].setdefault(key, value)
        if properties:
            for key, value in properties.items():
                if value is not None:
                    record["properties"].setdefault(key, value)
        if aliases:
            record["aliases"].extend(value for value in aliases if value)
        if source not in record["sources"]:
            record["sources"].append(source)
        if verification:
            record.setdefault("verificationStates", []).append(verification)
        return record

    for entity in registry["entities"]:
        aliases = []
        for signifier in entity.get("signifiers", []):
            aliases.extend(value for value in signifier.values() if isinstance(value, str))
        aliases.extend(CATEGORY_SEARCH_ALIASES.get(entity.get("category"), []))
        # Role-vocabulary aliases for friendly characters (contract 4.9):
        # official names often omit the role word, but the contract requires
        # the category words themselves to be searchable vocabulary.
        if entity.get("kind") == "npc":
            en_name = str((entity.get("name") or {}).get("en", ""))
            if "Finger Reader" in en_name or "Finger Maiden" in en_name:
                aliases.extend(["解指老妪", "指母", "finger crone", "finger maiden"])
            if any(word in en_name for word in ("Sorcerer", "Sorceress", "Miriel", "Sellen", "Thops", "Rogier")):
                aliases.extend(["法术老师", "魔法师", "sorcery teacher"])
            if en_name.startswith("Note:") or en_name.startswith("Letter:") or "Document" in en_name:
                aliases.extend(["情报", "便条", "文书", "纸条", "note", "letter", "document"])
            if "Merchant" in en_name:
                aliases.extend(["商人", "merchant"])
            if "Smithing" in en_name or "Iji" in en_name or "Hewg" in en_name:
                aliases.extend(["铁匠", "smithmaster", "锻造大师"])
        weapon_family = entity.get("properties", {}).get("weaponFamily")
        aliases.extend(WEAPON_FAMILY_SEARCH_ALIASES.get(weapon_family, []))
        if entity.get("category") == "map_fragment":
            aliases.extend(["地图碎片", "地图残片", "Map Fragment"])
        # Manual entities are model-identified (no official NpcName/GoodsName);
        # their names are community convention and must be marked non-official.
        manual = any(s.get("type") == "manual" for s in entity.get("signifiers", []))
        properties = dict(entity.get("properties") or {})
        if manual:
            properties.setdefault("officialEnName", False)
            properties.setdefault("officialZhName", False)
        ensure(
            entity["id"],
            kind=entity.get("kind", "unknown"),
            category=entity.get("category"),
            name=entity.get("name"),
            source="entity-registry",
            aliases=aliases,
            properties=properties,
        )

    # Names are searchable labels, never evidence of shared physical identity.
    # Only explicit registry aliases may merge a route target with an entity.
    origin_bindings = json.loads(
        (DATA / "entities" / "abstract-origin-bindings.json").read_text(encoding="utf-8")
    )
    grace_by_name: dict[str, dict[str, Any]] = {}
    for binding in origin_bindings.get("records", []):
        binding_name = str(binding.get("name") or "").strip()
        if binding_name and binding.get("originMapId"):
            grace_by_name.setdefault(binding_name.casefold(), binding)
    for source_name, catalog in (("location-catalog", locations), ("gap-catalog", gaps)):
        for entity in catalog.get("entities", []):
            ensure(
                entity["id"],
                kind=entity.get("kind", "location"),
                category=entity.get("category", "location"),
                name=entity.get("name"),
                source=source_name,
                aliases=[
                    value for signifier in entity.get("signifiers", [])
                    for value in signifier.values() if isinstance(value, str)
                ] + CATEGORY_SEARCH_ALIASES.get(entity.get("category"), []),
                properties=entity.get("properties"),
                verification=entity.get("verification"),
            )
            # Retain a name association as a candidate, not a located occurrence.
            entity_name = str((entity.get("name") or {}).get("en") or "").strip()
            grace_binding = grace_by_name.get(entity_name.casefold())
            if grace_binding:
                records[entity["id"]]["properties"].setdefault("nameAssociationCandidates", []).append({
                    "graceNodeId": grace_binding.get("formalNodeId"),
                    "reason": "shared name only; physical occurrence and route not established",
                })

    for message in messages.get("messages", []):
        map_name = str(message.get("map") or "unknown_map")
        map_stem = map_name.removesuffix(".msb.dcx")
        region_id = message.get("region_id")
        entity_id = message.get("entity_id")
        message_id = f"message_{map_stem}_region_{region_id}_entity_{entity_id}"
        source_name = str(message.get("name") or "unnamed fixed message")
        record = ensure(
            message_id,
            kind="message",
            category="fixed_message",
            name={
                "en": f"Fixed message · {source_name}",
                "zh": f"固定留言 · {source_name}",
            },
            source="msb-message-regions",
            aliases=[
                "留言",
                "固定留言",
                source_name,
                map_stem,
                f"region {region_id}",
            ],
            properties={
                "messageKind": "fixed_map_message",
                "sourceName": source_name,
                "map": map_name,
                "regionId": region_id,
                "entityId": entity_id,
                "coordinateSpace": "game_world_xyz",
            },
            verification="local_msb_message_region_verified",
        )
        record.setdefault("occurrences", []).append({
            "kind": "fixed_message_endpoint",
            "map": map_name,
            "regionId": region_id,
            "entityId": entity_id,
            "messageName": source_name,
            "position": message.get("position"),
            "coordinateSpace": "game_world_xyz",
            "topologyBinding": {
                "status": "coordinate_endpoint",
                "routeNodeIds": [],
                "semanticNodeIds": [],
                "reason": "local MSB message region coordinate; formal topology anchor not proven",
            },
            "sourceEvidence": [
                "msb-message-regions.json local MSB message region",
                f"map {map_name} region {region_id}",
            ],
        })

    for endpoint in summon_endpoints.get("endpoints", []):
        endpoint_type = str(endpoint.get("endpointType") or "summon_endpoint")
        source_name = str(endpoint.get("sourceName") or endpoint["id"])
        if endpoint_type == "multiplayer_summon_pool":
            zh_name = f"助战召唤池 · {source_name}"
            en_name = f"Multiplayer summon pool · {source_name}"
            aliases = ["助战召唤符", "召唤符", "召唤池", "多人召唤", "SignPool"]
        else:
            zh_name = f"骨灰助战召唤点 · {source_name}"
            en_name = f"Spirit ash summon point · {source_name}"
            aliases = ["助战召唤符", "召唤符", "骨灰召唤", "骨灰召唤点", "BuddySummonPoint"]
        aliases.extend([source_name, endpoint.get("map")])
        record = ensure(
            endpoint["id"],
            kind="summon_endpoint",
            category=endpoint_type,
            name={"en": en_name, "zh": zh_name},
            source="summon-endpoints",
            aliases=[str(value) for value in aliases if value],
            properties={
                "summonEndpointType": endpoint_type,
                "sourceName": source_name,
                "map": endpoint.get("map"),
                "eventId": endpoint.get("eventId"),
                "regionId": endpoint.get("regionId"),
                "signPuddleParamId": endpoint.get("signPuddleParamId"),
                "coordinateSpace": endpoint.get("coordinateSpace"),
            },
            verification="local_mapstudio_summon_endpoint_verified",
        )
        record.setdefault("occurrences", []).append({
            "kind": endpoint_type,
            "map": endpoint.get("map"),
            "mapFile": endpoint.get("mapFile"),
            "eventId": endpoint.get("eventId"),
            "regionId": endpoint.get("regionId"),
            "entityId": endpoint.get("entityId"),
            "summonName": source_name,
            "sourcePart": endpoint.get("sourcePart"),
            "signPuddleParamId": endpoint.get("signPuddleParamId"),
            "shape": endpoint.get("shape"),
            "radius": endpoint.get("radius"),
            "position": endpoint.get("position"),
            "rotation": endpoint.get("rotation"),
            "coordinateSpace": endpoint.get("coordinateSpace"),
            "topologyBinding": endpoint.get("topologyBinding", {
                "status": "coordinate_endpoint",
                "routeNodeIds": [],
                "semanticNodeIds": [],
                "reason": "local summon endpoint coordinate; formal topology anchor not proven",
            }),
            "sourceEvidence": endpoint.get("sourceEvidence", []),
        })

    def source_only_id(gap: dict[str, Any]) -> str:
        method = str(gap.get("method") or "source")
        category = str(
            gap.get("onlineItemMapBroadCategory")
            or gap.get("onlineGuideCategory")
            or gap.get("onlineMapCategory")
            or ""
        ).casefold()
        identity_parts = [
            str(gap.get("externalSourceId") or ""),
            str(gap.get("externalSourceName") or "").casefold(),
            category,
        ]
        if method != "online_item_map":
            identity_parts.insert(0, method)
        identity = "|".join(identity_parts)
        digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:16]
        prefix = (
            "source_only_online_item_map"
            if method == "online_item_map"
            else f"source_only_{method}"
        )
        return f"{prefix}_{digest}"

    source_only_entity_ids: set[str] = set()
    source_only_entity_ids_by_method: dict[str, set[str]] = defaultdict(set)
    for gap in (acquisitions.get("coverageGaps", []) + acquisitions.get("onlineSourceGaps", [])):
        method = str(gap.get("method") or "")
        if method not in {"online_item_map", "online_guide", "online_map"}:
            continue
        source_name = str(gap.get("externalSourceName") or "").strip()
        if not source_name:
            # Empty source names remain in coverageGaps, but cannot produce a
            # useful search record.  This is intentionally not a guessed name.
            continue
        status = str(gap.get("status") or "source_item_unmatched")
        entity_id = source_only_id(gap)
        source_only_entity_ids.add(entity_id)
        source_only_entity_ids_by_method[method].add(entity_id)
        broad_category = str(
            gap.get("onlineItemMapBroadCategory")
            or gap.get("onlineGuideCategory")
            or gap.get("onlineMapCategory")
            or ""
        )
        if method == "online_item_map":
            entity_kind = "external_item_reference"
            entity_category = "online_item_map_source_only"
            verification = "online_item_map_source_only_unresolved"
        elif method == "online_guide":
            entity_kind = "external_item_reference"
            entity_category = "online_guide_source_only"
            verification = "online_guide_source_only_unresolved"
        else:
            entity_kind = "external_map_reference"
            entity_category = "online_map_source_only"
            verification = "online_map_source_only_unresolved"
        record = ensure(
            entity_id,
            kind=entity_kind,
            category=entity_category,
            name={"en": source_name},
            source="acquisition-registry",
            aliases=[
                str(gap.get("externalSourceId"))
                if gap.get("externalSourceId") is not None else None,
                broad_category,
            ],
            properties={
                "formalEntity": False,
                "sourceOnly": True,
                "sourceStatus": status,
                "sourceMethod": method,
                "sourceItemId": gap.get("externalSourceId"),
                "sourceCategory": broad_category,
            },
            verification=verification,
        )
        record["properties"]["sourceOccurrenceCount"] = (
            record["properties"].get("sourceOccurrenceCount", 0) + 1
        )
        endpoint_instances = gap.get("endpointInstances", [])
        topology_status = "coordinate_endpoint" if endpoint_instances else "not_bound"
        if method == "online_item_map":
            source_item = {
                "name": {"en": source_name},
                "externalSourceId": gap.get("externalSourceId"),
                "externalSourceName": source_name,
                "sourceOnly": True,
                "sourceStatus": status,
                "onlineItemMapCategory": gap.get("onlineItemMapCategory"),
                "onlineItemMapBroadCategory": gap.get("onlineItemMapBroadCategory"),
                "onlineItemMapSubCategory": gap.get("onlineItemMapSubCategory"),
            }
        elif method == "online_guide":
            source_item = {
                "name": {"en": source_name},
                "externalSourceId": gap.get("externalSourceId"),
                "externalSourceName": source_name,
                "sourceOnly": True,
                "sourceStatus": status,
                "onlineGuideCategory": gap.get("onlineGuideCategory"),
                "onlineGuideDescription": gap.get("onlineGuideDescription"),
                "onlineGuideMissable": gap.get("onlineGuideMissable"),
                "onlineGuideQuest": gap.get("onlineGuideQuest"),
                "onlineGuideWikiUrl": gap.get("onlineGuideWikiUrl"),
            }
        else:
            source_item = {
                "name": {"en": source_name},
                "externalSourceId": gap.get("externalSourceId"),
                "externalSourceName": source_name,
                "sourceOnly": True,
                "sourceStatus": status,
                "onlineMapCategory": gap.get("onlineMapCategory"),
                "onlineMapDescription": gap.get("onlineMapDescription"),
                "onlineMapMaster": gap.get("onlineMapMaster"),
            }
        source_evidence = {
            "id": gap["id"],
            "from": None,
            "method": method,
            "items": [source_item],
            "endpointInstances": endpoint_instances,
            "topologyBinding": {
                "status": topology_status,
                "routeNodeIds": [],
                "semanticNodeIds": [],
                "endpointInstanceCount": len(endpoint_instances),
                "reason": (
                    "source-only coordinate evidence; canonical identity unresolved"
                    if endpoint_instances
                    else "source-only acquisition text; source map endpoint absent or invalid"
                ),
            },
            "sourceGapStatus": status,
            "sourceCoverageGapId": gap["id"],
            "evidence": gap.get("evidence", []),
            "verification": verification,
        }
        if method == "online_map":
            record.setdefault("occurrences", []).append({
                "kind": "online_map_marker",
                "sourceOnly": True,
                "sourceStatus": status,
                "sourceCoverageGapId": gap["id"],
                "markerId": gap.get("externalSourceId"),
                "category": gap.get("onlineMapCategory"),
                "description": gap.get("onlineMapDescription"),
                "mapMaster": gap.get("onlineMapMaster"),
                "pixelPosition": gap.get("onlineMapPixelPosition"),
                "endpointInstances": endpoint_instances,
                "evidence": gap.get("evidence", []),
            })
        else:
            record["acquisitions"].append(source_evidence)

    graph_nodes = {node["id"]: node for node in graph["nodes"]}
    incident_edges: Counter[str] = Counter()
    for edge in graph.get("edges", []):
        incident_edges[edge["from"]] += 1
        incident_edges[edge["to"]] += 1

    # Canonical names win over route-graph labels: registry, catalogs and the
    # reinforcement catalog carry the official bilingual names; the graph loop
    # below is the first place some ids appear (armor sets, teleports, ...),
    # so gather the preferred names before it can create a label-only record.
    preferred_names: dict[str, dict[str, str]] = {}
    for entity in registry.get("entities", []):
        preferred_names.setdefault(entity["id"], entity.get("name"))
    for catalog in (locations, gaps):
        for entity in catalog.get("entities", []):
            preferred_names.setdefault(entity["id"], entity.get("name"))
    for armor_set in reinforce.get("armor_sets", []):
        preferred_names.setdefault(armor_set["id"], armor_set.get("name"))
    # Official zh node labels (official-zh-mapping): the mapping carries the
    # authoritative Chinese display for graph nodes; use it for the primary
    # zh name so 5.1-official names are searchable (癫火封印, 月光祭坛, ...).
    zh_mapping_payload = {}
    zh_mapping_path = DATA / "zh-cn" / "official-zh-mapping.json"
    if zh_mapping_path.is_file():
        zh_mapping_payload = json.loads(zh_mapping_path.read_text(encoding="utf-8"))
    zh_node_labels = {
        node_id: (entry.get("label") or {}).get("zh")
        for node_id, entry in (zh_mapping_payload.get("nodes") or {}).items()
        if (entry.get("label") or {}).get("zh")
    }
    # Official map place names (FMG PlaceName bilingual pairs): graph labels
    # that describe a named location get the official name (5.1) so the
    # official Chinese name is searchable even when the label is a derived
    # display summary.
    place_vocab_path = DATA / "entities" / "place-name-vocab.json"
    place_vocab: list[dict[str, Any]] = []
    if place_vocab_path.is_file():
        place_vocab = json.loads(
            place_vocab_path.read_text(encoding="utf-8")
        ).get("records", [])

    graph_relations_by_lot: dict[str, list[dict[str, Any]]] = defaultdict(list)
    graph_relations_by_source: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for relation in graph.get("relations", []):
        lot = relation.get("lot", {}).get("rowId") if isinstance(relation.get("lot"), dict) else None
        if lot is not None:
            graph_relations_by_lot[str(lot)].append(relation)
        if relation.get("from"):
            source_id = entity_aliases.get(str(relation["from"]), str(relation["from"]))
            graph_relations_by_source[source_id].append(relation)

    for node in graph["nodes"]:
        # Merchant interaction nodes are graph route endpoints and package
        # records, not player-visible canonical entities.  Keeping them out
        # avoids inflating the canonical entity denominator.
        if node.get("kind") == "merchant":
            continue
        # `target` nodes with an abstract-layout coordinate are route-graph
        # PLACEHOLDERS, not canonical entities.  Measured: the committed graph has
        # exactly ONE such node (`item_bolt_of_gransax`, kind="target",
        # coordinateType="abstract_layout", carrying zero acquisitions of its own).
        #
        # Materialising it as an entity makes it SHADOW the authoritative mapping:
        # the tracked `formal-route-acquisition-overrides.json` declares it as the
        # route node OF `weapon_bolt_of_gransax`, and this builder registers it as an
        # alias, but `resolve_entity_id` consults the ENTITY table before the alias
        # table, so a query for `item_bolt_of_gransax` returned the placeholder itself
        # instead of canonicalising to the weapon.  Skipping it lets the alias resolve,
        # which is what the tracked input intends.
        #
        # Scoped deliberately narrowly -- kind AND coordinate type -- because the other
        # override route nodes are real `grace`/`boss` nodes and 9 of them carry
        # acquisitions of their own; suppressing those would lose facts.  Measured: this
        # predicate matches exactly ONE node in the committed graph.
        if (node.get("kind") == "target"
                and node.get("coordinateType") == "abstract_layout"):
            continue
        record_id = entity_aliases.get(node["id"], node["id"])
        # Route-graph labels are display shorthand for entities also defined
        # by the canonical registry/catalog.  Preferred canonical names win
        # (5.1 official bilingual names); the graph label remains an alias.
        vocab_match = next(
            (entry for entry in place_vocab
             if str(node.get("label") or "").casefold().startswith(entry["en"].casefold())),
            None,
        )
        zh_label = zh_node_labels.get(record_id) or zh_node_labels.get(record_id)
        if vocab_match:
            zh_label = vocab_match["zh"]
        record_name = preferred_names.get(record_id)             or ({
                "en": vocab_match["en"] if vocab_match else (node.get("label") or node["id"]),
                "zh": zh_label,
            } if zh_label else {
                "en": vocab_match["en"] if vocab_match else (node.get("label") or node["id"]),
            } if vocab_match else {"en": node.get("label") or node["id"]})
        aliases = [node.get("label"), node.get("region"), node.get("floor")]
        if vocab_match:
            aliases.extend([vocab_match["zh"], vocab_match["en"]])
        if zh_label:
            aliases.append(zh_label)
        record = ensure(
            record_id,
            kind=node.get("kind", "other"),
            category=node.get("entityType") or node.get("kind", "other"),
            name=record_name,
            source="graph-v1",
            aliases=aliases,
        )
        technical_node = (
            node.get("coordinateType") in TECHNICAL_NODE_COORDINATE_TYPES
            or node.get("kind") in TECHNICAL_NODE_KINDS
            or node.get("entityType") in TECHNICAL_NODE_ENTITY_TYPES
        )
        if technical_node:
            record.setdefault("properties", {})["technicalNode"] = True
            record["properties"]["technicalNodeType"] = (
                "automatic_acquisition_endpoint"
                if node.get("kind") in TECHNICAL_NODE_KINDS
                or node.get("entityType") in TECHNICAL_NODE_ENTITY_TYPES
                else "route_semantic_node"
            )
            record["properties"]["playerSearchable"] = False
        if vocab_match:
            record.setdefault("sources", []).append("place-name-vocab")
        node_summary = summary_node(node, routeable=bool(incident_edges[node["id"]]))
        record["topology"]["graphNodes"].append(node_summary)
        if record_id != node["id"]:
            record["aliases"].append(node["id"])
            record.setdefault("properties", {}).setdefault("graphNodeAliases", []).append(node["id"])
        if incident_edges[node["id"]]:
            record["topology"]["status"] = "routeable_anchor"
        elif record["topology"]["status"] == "not_bound":
            record["topology"]["status"] = "semantic_graph_node"

    pickup_by_lot: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for binding in pickups.get("bindings", []):
        lot = str(binding["lot"])
        for position in binding.get("positions", []):
            if not position.get("position"):
                continue
            pickup_by_lot[lot].append({
                "kind": "fixed_pickup",
                "lot": binding["lot"],
                "map": position.get("map"),
                "part": position.get("part"),
                "position": position.get("position"),
                "inChest": position.get("inChest"),
                "treasureName": position.get("treasureName"),
            })

    for relation in acquisitions.get("relations", []):
        lot_id = str((relation.get("lot") or {}).get("rowId"))
        endpoints = []
        endpoint_keys = set()
        explicit_semantic_node_ids = set()
        for endpoint in relation.get("endpointInstances", []):
            key = physical_instance_key(endpoint)
            if key not in endpoint_keys:
                endpoint_keys.add(key)
                endpoint = dict(endpoint)
                endpoint.setdefault("physicalInstanceId", physical_instance_id(endpoint))
                endpoints.append(endpoint)
            binding = endpoint.get("topologyBinding") or {}
            for node_id in binding.get("routeNodeIds", []):
                if node_id in graph_nodes:
                    explicit_semantic_node_ids.add(node_id)
            for node_id in binding.get("semanticNodeIds", []):
                if node_id in graph_nodes:
                    explicit_semantic_node_ids.add(node_id)
        for endpoint in pickup_by_lot.get(lot_id, []):
            key = physical_instance_key(endpoint)
            if key not in endpoint_keys:
                endpoint_keys.add(key)
                endpoint = dict(endpoint)
                endpoint.setdefault("physicalInstanceId", physical_instance_id(endpoint))
                endpoints.append(endpoint)
        endpoints.sort(key=lambda endpoint: endpoint.get("physicalInstanceId", physical_instance_id(endpoint)))
        if not endpoints:
            talk_binding = relation.get("talkItemLotBinding") or {}
            if talk_binding.get("map"):
                endpoints.append({
                    "kind": "talk_reward",
                    "map": talk_binding.get("map"),
                    "position": None,
                    "coordinateSpace": "map_identity_only",
                    "topologyBinding": {
                        "status": "coordinate_endpoint",
                        "routeNodeIds": [],
                        "semanticNodeIds": [],
                        "reason": "talk reward bound at map level; the NPC position is not locally bound",
                    },
                    "sourceEvidence": [
                        "talk-item-lot-bindings",
                        f"talk file {talk_binding.get('talkFile')} in {talk_binding.get('map')}",
                    ],
                })
        semantic_node_ids = set(explicit_semantic_node_ids)
        candidate_relations = list(graph_relations_by_lot.get(lot_id, []))
        source_id = relation.get("from")
        if source_id:
            candidate_relations.extend(graph_relations_by_source.get(str(source_id), []))
        for graph_relation in candidate_relations:
            target_id = graph_relation.get("to")
            if target_id in graph_nodes:
                semantic_node_ids.add(target_id)
        route_node_ids = sorted(
            node_id for node_id in semantic_node_ids if incident_edges[node_id]
        )
        semantic_node_ids = sorted(semantic_node_ids)
        if route_node_ids:
            binding_status = "routeable_anchor"
            binding_reason = "获取终点已绑定正式导航节点"
        elif semantic_node_ids:
            binding_status = "semantic_endpoint"
            binding_reason = "获取终点已有语义节点，但尚未绑定正式导航边"
        elif endpoints:
            binding_status = "coordinate_endpoint"
            binding_reason = "已有本地坐标终点，但尚未绑定抽象导航节点"
        else:
            binding_status = "not_bound"
            binding_reason = "已有获取关系，但尚未解析出具体终点"
        topology_binding = {
            "status": binding_status,
            "routeNodeIds": route_node_ids,
            "semanticNodeIds": semantic_node_ids,
            "endpointInstanceCount": len(endpoints),
            "reason": binding_reason,
        }
        for endpoint in endpoints:
            enrich_endpoint(endpoint, topology_map_index)
        topology_binding.update(summarize_endpoint_map_bindings(endpoints))
        compact = compact_acquisition(relation, endpoints, topology_binding)
        for item, first_relation_target in iter_relation_targets(relation.get("items", [])):
            item_id = item.get("item")
            if not item_id:
                continue
            target = ensure(
                item_id,
                kind="unknown",
                name=item.get("name"),
                source="acquisition-registry",
            )
            if first_relation_target:
                target["acquisitions"].append(compact)
            for source_name in (
                item.get("sourceName"),
                item.get("externalSourceName"),
            ):
                if source_name and source_name not in target.get("name", {}).values():
                    target.setdefault("aliases", []).append(source_name)
            if relation.get("from"):
                source = ensure(relation["from"], source="acquisition-registry")
                source.setdefault("acquisitionTargets", []).append({
                    "relationId": relation["id"],
                    "method": relation.get("method"),
                    "target": item_id,
                })
                if relation.get("method") == "purchase":
                    source.setdefault("shopSales", []).append(compact)

    # Formal occurrence routes are an association-only projection, but they
    # are still a required input to the player-facing read model.  Without
    # this join, the route graph can contain a verified acquisition edge while
    # the entity query continues to report only a semantic coordinate
    # endpoint.  Join by canonical entity + real acquisition relation and
    # fail closed on any broken route-node reference or missing relation.
    consumer_isolation = []
    formal_access_by_key: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for binding in formal_access_bindings.get("records", []):
        entity_id = str(binding.get("entityId") or "")
        relation_id = str(binding.get("relationId") or "")
        route_node_id = str(binding.get("routeNodeId") or "")
        if not entity_id or not relation_id or not route_node_id or route_node_id not in graph_nodes or not incident_edges[route_node_id]:
            consumer_isolation.append({"entityId": entity_id, "relationId": relation_id,
                "routeNodeId": route_node_id, "reason": "formal access reference lacks an active graph endpoint"})
            continue
        formal_access_by_key[(entity_id, relation_id)].append(binding)

    for (entity_id, relation_id), bindings in sorted(formal_access_by_key.items()):
        record = records.get(entity_id)
        if record is None:
            consumer_isolation.append({"entityId": entity_id, "relationId": relation_id, "reason": "entity missing"})
            continue
        matching = [
            acquisition
            for acquisition in record.get("acquisitions", [])
            if acquisition.get("id") == relation_id
        ]
        if len(matching) != 1:
            consumer_isolation.append({"entityId": entity_id, "relationId": relation_id, "reason": "relation join missing or ambiguous"})
            continue
        acquisition = matching[0]
        route_node_ids = sorted({str(row["routeNodeId"]) for row in bindings})
        route_conditions_by_node: dict[str, set[str]] = defaultdict(set)
        for row in bindings:
            route_conditions_by_node[str(row["routeNodeId"])].update(
                formal_route_condition_ids.get(str(row.get("routeId")), [])
            )
        endpoint_indexes = {row.get("endpointIndex") for row in bindings}
        endpoints = acquisition.get("endpointInstances", [])
        if any(
            not isinstance(index, int) or index < 0 or index >= len(endpoints)
            for index in endpoint_indexes
        ):
            consumer_isolation.append({"entityId": entity_id, "relationId": relation_id, "reason": "endpoint index out of range"})
            continue
        acquisition["topologyBinding"] = {
            **(acquisition.get("topologyBinding") or {}),
            "status": "routeable_anchor",
            "routeNodeIds": route_node_ids,
            "semanticNodeIds": sorted(
                set((acquisition.get("topologyBinding") or {}).get("semanticNodeIds", []))
                | set(route_node_ids)
            ),
            "reason": "正式 occurrence route access binding",
        }
        if route_conditions_by_node:
            acquisition["topologyBinding"]["routeConditionIdsByNode"] = {
                node_id: sorted(condition_ids)
                for node_id, condition_ids in sorted(route_conditions_by_node.items())
                if condition_ids
            }
        for binding in bindings:
            endpoint = endpoints[binding["endpointIndex"]]
            endpoint_route_conditions = {
                str(binding["routeNodeId"]): formal_route_condition_ids.get(
                    str(binding.get("routeId")), []
                )
            }
            existing_endpoint_binding = endpoint.get("topologyBinding") or {}
            existing_route_conditions = {
                str(node_id): set(values or [])
                for node_id, values in (existing_endpoint_binding.get("routeConditionIdsByNode") or {}).items()
            }
            for node_id, values in endpoint_route_conditions.items():
                existing_route_conditions.setdefault(node_id, set()).update(values)
            endpoint["topologyBinding"] = {
                **existing_endpoint_binding,
                "status": "routeable_anchor",
                "routeNodeIds": sorted(
                    set((endpoint.get("topologyBinding") or {}).get("routeNodeIds", []))
                    | {binding["routeNodeId"]}
                ),
                "semanticNodeIds": sorted(
                    set((endpoint.get("topologyBinding") or {}).get("semanticNodeIds", []))
                    | {binding["routeNodeId"]}
                ),
                "reason": "正式 occurrence route access binding",
            }
            if existing_route_conditions:
                endpoint["topologyBinding"]["routeConditionIdsByNode"] = {
                    node_id: sorted(values)
                    for node_id, values in sorted(existing_route_conditions.items())
                    if values
                }

    for relation in reinforce.get("reinforcements", []):
        source = ensure(relation["from"], source="reinforce-catalog")
        target = ensure(relation["to"], source="reinforce-catalog")
        compact = {
            key: relation[key]
            for key in ("id", "method", "to", "from", "level", "maxLevel", "class", "verification", "evidence")
            if key in relation
        }
        source["reinforcementOutgoing"].append(compact)
        target["reinforcementIncoming"].append(compact)

    for armor_set in reinforce.get("armor_sets", []):
        set_record = ensure(
            armor_set["id"],
            kind="armor_set",
            category="armor_set",
            name=armor_set.get("name"),
            source="reinforce-catalog",
            aliases=CATEGORY_SEARCH_ALIASES.get("armor_set", []),
            properties={
                "groupingBasis": armor_set.get("groupingBasis"),
                "verification": armor_set.get("verification"),
                "setCompleteness": armor_set.get("setCompleteness"),
                "memberSlots": armor_set.get("memberSlots", []),
                "memberSlotCounts": armor_set.get("memberSlotCounts", {}),
            },
            verification=armor_set.get("verification"),
        )
        set_record["members"] = armor_set.get("members", [])
        for member in armor_set.get("members", []):
            member_record = ensure(member["item"], source="reinforce-catalog")
            membership = {"set": armor_set["id"], "name": armor_set.get("name")}
            member_record["setMembership"].append(membership)

    graph_node_summaries = {
        node["id"]: summary_node(node, routeable=bool(incident_edges[node["id"]]))
        for node in graph["nodes"]
    }
    for relation in graph.get("relations", []):
        if relation.get("type") not in {"pickup_at", "boss_located_at", "located_in", "set_member"}:
            continue
        from_id = relation.get("from")
        to_id = relation.get("to")
        record_from_id = entity_aliases.get(from_id, from_id)
        if record_from_id not in records or to_id not in records:
            continue
        attached = {
            "id": relation.get("id"),
            "type": relation.get("type"),
            "to" if from_id in records else "from": to_id if from_id in records else from_id,
            "evidence": relation.get("sourceEvidence", []),
        }
        records[record_from_id]["topology"]["relations"].append(attached)
        # An explicit relation may expose its existing graph target. Labels and
        # shared prefixes cannot create a boss gate or transfer a physical instance.
        target_id = to_id
        if target_id in graph_node_summaries and all(
            node.get("id") != target_id
            for node in records[record_from_id]["topology"]["graphNodes"]
        ):
            records[record_from_id]["topology"]["graphNodes"].append(graph_node_summaries[target_id])

    # Apply tracked formal-route acquisition overrides after all source
    # acquisitions have been materialized.  This is the only place where a
    # manually-evidenced formal route anchor may be added to the generated
    # player index; the source of truth is the small tracked JSON input.
    for override in formal_route_overrides.get("records", []):
        entity_id = override.get("entityId")
        acq_id = override.get("acquisitionId")
        route_nodes = sorted(set(override.get("routeNodeIds") or []))
        if any(nid not in graph_nodes or not incident_edges[nid] for nid in route_nodes):
            consumer_isolation.append({"entityId": entity_id, "relationId": acq_id, "reason": "override lacks active graph endpoint"})
            continue
        if not entity_id or not route_nodes:
            raise ValueError("invalid formal route override record")
        record = records.get(entity_id)
        if record is None:
            raise ValueError(f"formal route override target entity missing: {entity_id}")
        # Register the tracked route node ids as SEARCH ALIASES for this entity.
        #
        # WHY HERE: the override record's `routeNodeIds` are the authored, tracked
        # identity of this acquisition endpoint (the fixture's own note says it "must be
        # rebuilt from this tracked input").  Until now they were consumed ONLY as
        # topology anchors, so a player searching or querying by the route node id
        # (`item_bolt_of_gransax`) never resolved to the canonical entity
        # (`weapon_bolt_of_gransax`) -- the entity query endpoint answered with the
        # alias id itself.  Measured before this change: the served read model's
        # `entity_aliases` table had no such row, so `resolve_entity_id` fell through to
        # "not found" and no canonicalisation happened.
        #
        # WHY NOT IN entity-registry.json: that file's `/entityAliases` is the
        # SPELL/GOODS compatibility table -- `audit-acquisition.py` requires every target
        # to be `kind == "spell"` and pins the count at 212.  Route-node aliases must not
        # go there; `scripts/test-alias-authority.py` guards that boundary.
        #
        # This is the same pattern already used just below for the common alias
        # vocabulary: append to the per-entity `aliases` list, which the read-model
        # builder turns into searchable alias rows.
        for node_id in route_nodes:
            if node_id not in record.setdefault("aliases", []):
                record["aliases"].append(node_id)
        if override.get("graphNodeOverride"):
            for nid in route_nodes:
                if all(g.get("id") != nid for g in record["topology"].get("graphNodes", [])):
                    summary = graph_node_summaries.get(nid)
                    if summary is None:
                        summary = summary_node({"id": nid, "label": nid, "kind": "route_node"}, routeable=True)
                    else:
                        summary = {**summary, "routeable": True}
                    record["topology"].setdefault("graphNodes", []).append(summary)
            record["topology"]["status"] = "routeable_anchor"
            continue
        existing = next(
            (a for a in record["acquisitions"] if a.get("id") == acq_id),
            None,
        )
        binding = {
            "status": "routeable_anchor",
            "routeNodeIds": route_nodes,
            "semanticNodeIds": route_nodes,
            "endpointInstanceCount": len((existing or {}).get("endpointInstances", [])),
            "reason": "获取终点已绑定正式导航节点",
        }
        if existing is not None:
            existing["topologyBinding"] = {
                **(existing.get("topologyBinding") or {}),
                **binding,
            }
        else:
            new_acq = {
                "id": acq_id,
                "from": override.get("from"),
                "method": override.get("method", "pickup"),
                "evidence": override.get("evidence", []),
                "verification": override.get("verification", "formal_route_override"),
                "items": override.get("items", []),
                "topologyBinding": binding,
            }
            for key in ("price", "costType", "stock", "lineupRow", "sellerStatus", "merchantShopBinding"):
                if key in override and override.get(key) is not None:
                    new_acq[key] = override[key]
            record["acquisitions"].append(new_acq)

    # Bell-bearing pre-requisite formal routes.  These are not shop purchases;
    # they make the 15 bell-bearing items formally navigable so the purchase
    # conditions can be satisfied by a real route.
    for bell_rec in bell_bearing_acq.get("records", []):
        entity_id = bell_rec.get("bellBearingId")
        route_node = bell_rec.get("routeNodeId")
        if not entity_id or not route_node:
            # Explicit unresolved bell-bearing endpoint; no fake route is created.
            continue
        record = records.get(entity_id)
        if record is None:
            raise ValueError(f"bell-bearing entity missing: {entity_id}")
        acq_relation_id = bell_rec.get("acquisitionRelationId")
        if acq_relation_id:
            # Promote the real acquisition rather than inventing a relation
            # with endpointInstanceCount=0.
            existing = next((a for a in record["acquisitions"] if a.get("id") == acq_relation_id), None)
            if existing is not None:
                if not existing.get("endpointInstances") and bell_rec.get("endpointKind") == "boss_reward":
                    existing["endpointInstances"] = [{
                        "id": f"boss-reward-endpoint-{route_node}",
                        "kind": "boss_reward_endpoint",
                        "role": "boss_arena_reward_trigger",
                        "formalNodeId": route_node,
                        "endpointStatus": "routeable_anchor",
                        "topologyBinding": {
                            "status": "routeable_anchor",
                            "routeNodeIds": [route_node],
                            "semanticNodeIds": [route_node],
                            "reason": "Boss reward formal endpoint",
                        },
                        "sourceEvidence": bell_rec.get("evidence", []),
                    }]
                existing["topologyBinding"] = {
                    **(existing.get("topologyBinding") or {}),
                    "status": "routeable_anchor",
                    "routeNodeIds": [route_node],
                    "semanticNodeIds": [route_node],
                    "endpointInstanceCount": len(existing.get("endpointInstances", [])),
                    "reason": "铃珠获取已绑定真实获取终点",
                }
            continue
        boss_endpoint_id = bell_rec.get("bossRewardEndpointId")
        if boss_endpoint_id:
            endpoint = next((e for e in boss_reward_endpoints.get("endpoints", []) if e.get("id") == boss_endpoint_id), None)
            if endpoint is None:
                continue
            acq_id = f"bell-bearing-boss-reward-{entity_id}"
            if any(a.get("id") == acq_id for a in record["acquisitions"]):
                continue
            record["acquisitions"].append({
                "id": acq_id,
                "from": None,
                "method": "boss_reward",
                "evidence": bell_rec.get("evidence", []),
                "verification": "boss_reward_endpoint_binding",
                "items": [{"item": entity_id, "name": record.get("name", {}), "num": 1}],
                "endpointInstances": [endpoint],
                "topologyBinding": {
                    "status": "routeable_anchor",
                    "routeNodeIds": [endpoint["formalNodeId"]],
                    "semanticNodeIds": [endpoint["formalNodeId"]],
                    "endpointInstanceCount": 1,
                    "reason": "铃珠 Boss 奖励已绑定真实 Boss 奖励终点",
                },
            })

    # Apply the tracked material-shop batch: every named purchase is bound to
    # its real merchant interaction node.  A merchant node with a formal access
    # edge is routeable; a node without an access edge remains a real endpoint
    # but must not claim routeReady.
    for shop_rel in material_shop_batch.get("canonicalShopRelations", []):
        entity_id = shop_rel.get("itemId")
        relation_id = shop_rel.get("relationId")
        merchant_node = shop_rel.get("endpointId")
        if not entity_id or not relation_id or not merchant_node:
            continue  # unresolved seller remains an explicit gap
        record = records.get(entity_id)
        if record is None:
            continue
        existing = next((a for a in record["acquisitions"] if a.get("id") == relation_id), None)
        if existing is None:
            continue
        has_access = bool(shop_rel.get("hasFormalMerchantAccess"))
        condition_unverified = shop_rel.get("conditionStatus") == "unverified"
        if has_access and not condition_unverified:
            existing["topologyBinding"] = {
                **(existing.get("topologyBinding") or {}),
                "status": "routeable_anchor",
                "routeNodeIds": [merchant_node],
                "semanticNodeIds": [merchant_node],
                "reason": "商店购买已绑定真实商人交互节点且有正式入口",
            }
        else:
            existing["topologyBinding"] = {
                **(existing.get("topologyBinding") or {}),
                "status": "semantic_endpoint",
                "routeNodeIds": [],
                "semanticNodeIds": [merchant_node],
                "reason": "商店购买已绑定真实商人交互节点，但当前条件未验证或尚无正式拓扑入口；不返回 routeReady",
            }
        condition = shop_rel.get("acquisitionCondition")
        existing["acquisitionCondition"] = (
            condition
            if isinstance(condition, dict)
            and condition.get("mode") in {"none", "all_of", "any_of"}
            and isinstance(condition.get("requiredEntityIds"), list)
            else {"mode": "unknown", "requiredEntityIds": []}
        )
        bb = shop_rel.get("requiredBellBearingId")
        if bb:
            existing["requiredBellBearingId"] = bb
            existing["shopCondition"] = {
                "type": "bell_bearing_unlocked",
                "requiredItemId": bb,
                "note": "孪生老妪商店仅在交付对应铃珠后开放该购买行",
            }

    # Enrich occurrences and source-only endpoints as well as acquisition
    # endpoints.  Pickup bindings that are joined from the independent pickup
    # snapshot enter here, so they receive the same exact map/layer evidence
    # without becoming route edges.
    for record in records.values():
        for occurrence in record.get("occurrences", []):
            enrich_endpoint(occurrence, topology_map_index)
            for endpoint in occurrence.get("endpointInstances", []):
                enrich_endpoint(endpoint, topology_map_index)
        for acquisition in record.get("acquisitions", []):
            endpoints = acquisition.get("endpointInstances", [])
            for endpoint in endpoints:
                enrich_endpoint(endpoint, topology_map_index)
            acquisition.setdefault("topologyBinding", {}).update(
                summarize_endpoint_map_bindings(endpoints)
            )
        # Inject category vocabulary at the final normalization boundary.
        # Records can be created by several independent sources; applying the
        # aliases here guarantees that a category query remains searchable
        # even when the record was created before its category-specific pass.
        record["aliases"].extend(CATEGORY_SEARCH_ALIASES.get(record.get("category"), []))
        record["aliases"] = sorted({alias for alias in record["aliases"] if alias and alias not in record["name"].values()})
        record["sources"] = sorted(set(record["sources"]))
        if record.get("verificationStates"):
            record["verificationStates"] = sorted(set(record["verificationStates"]))
        else:
            record.pop("verificationStates", None)
        record["searchText"] = " ".join(
            [record["id"], *record["name"].values(), *record["aliases"], record.get("category") or ""]
        ).casefold()
        record["counts"] = {
            "acquisitions": len(record["acquisitions"]),
            "shopSales": len(record.get("shopSales", [])),
            "occurrences": len(record.get("occurrences", [])),
            "reinforcementOutgoing": len(record["reinforcementOutgoing"]),
            "reinforcementIncoming": len(record["reinforcementIncoming"]),
            "topologyRelations": len(record["topology"]["relations"]),
        }
        record.pop("searchText", None)

    technical_entity_ids = {
        record["id"]
        for record in records.values()
        if record.get("properties", {}).get("technicalNode") is True
    }
    source_only_record_ids = {
        record["id"]
        for record in records.values()
        if record.get("properties", {}).get("sourceOnly") is True
    }
    physical_instance_ids = {
        str(endpoint.get("physicalInstanceId") or physical_instance_id(endpoint))
        for relation in acquisitions.get("relations", [])
        if isinstance(relation, dict)
        for endpoint in relation.get("endpointInstances", [])
        if isinstance(endpoint, dict)
    }
    route_node_ids = {
        node["id"]
        for node in graph.get("nodes", [])
        if incident_edges[node["id"]]
    }
    stats = {
        "entityCount": len(records),
        "normativeEntityCount": len(records) - len(technical_entity_ids) - len(source_only_record_ids),
        "playerSearchableEntityCount": len(records) - len(technical_entity_ids),
        "technicalNodeCount": len(technical_entity_ids),
        "physicalInstanceCount": len(physical_instance_ids),
        "routeNodeCount": len(route_node_ids),
        "sourceEntityCount": len(registry["entities"]),
        "entityAliasCount": len(entity_aliases),
        "sourceOnlyEntityCount": len(source_only_entity_ids),
        "sourceOnlyAcquisitionCount": sum(
            len(records[entity_id]["acquisitions"])
            for entity_id in source_only_entity_ids
        ),
        "sourceOnlyEntityCounts": {
            method: len(entity_ids)
            for method, entity_ids in sorted(source_only_entity_ids_by_method.items())
        },
        "sourceOnlyAcquisitionCounts": {
            method: sum(
                len(records[entity_id]["acquisitions"])
                for entity_id in entity_ids
            )
            for method, entity_ids in sorted(source_only_entity_ids_by_method.items())
        },
        "sourceOnlyOccurrenceCounts": {
            method: sum(
                len(records[entity_id].get("occurrences", []))
                for entity_id in entity_ids
            )
            for method, entity_ids in sorted(source_only_entity_ids_by_method.items())
        },
        "locationCount": len(locations.get("entities", [])) + len(gaps.get("entities", [])),
        "acquisitionRelationCount": len(acquisitions.get("relations", [])),
        "reinforcementRelationCount": len(reinforce.get("reinforcements", [])),
        "routeableAnchorCount": sum(record["topology"]["status"] == "routeable_anchor" for record in records.values()),
        "semanticOnlyCount": sum(record["topology"]["status"] == "semantic_graph_node" for record in records.values()),
        "unboundCount": sum(record["topology"]["status"] == "not_bound" for record in records.values()),
        "kindCounts": dict(Counter(record["kind"] for record in records.values())),
        "categoryCounts": dict(Counter(record["category"] for record in records.values())),
        "weaponFamilyCounts": dict(Counter(
            record.get("properties", {}).get("weaponFamily")
            for record in records.values()
            if record.get("properties", {}).get("weaponFamily")
        )),
        "messageOccurrenceCount": sum(
            len(record.get("occurrences", []))
            for record in records.values()
            if record.get("kind") == "message"
        ),
        "summonEndpointOccurrenceCount": sum(
            len(record.get("occurrences", []))
            for record in records.values()
            if record.get("kind") == "summon_endpoint"
        ),
        "multiplayerSummonPoolCount": sum(
            1 for endpoint in summon_endpoints.get("endpoints", [])
            if endpoint.get("endpointType") == "multiplayer_summon_pool"
        ),
        "spiritAshSummonPointCount": sum(
            1 for endpoint in summon_endpoints.get("endpoints", [])
            if endpoint.get("endpointType") == "spirit_ash_summon_point"
        ),
    }
    acquisition_stats = acquisitions.get("stats", {})
    stats["acquisitionCoverage"] = {
        "drop": {
            key: value for key, value in acquisition_stats.items()
            if key.startswith("drop")
        },
        "pickup": {
            key: value for key, value in acquisition_stats.items()
            if key.startswith("pickup")
        },
        "shop": {
            key: value for key, value in acquisition_stats.items()
            if key.startswith("shop")
        },
        "coverageGapCount": len(acquisitions.get("coverageGaps", [])),
        "sourceExclusionCount": len(acquisitions.get("sourceExclusions", [])),
    }
    stats["topologyMapBinding"] = {
        key: value
        for key, value in acquisition_stats.items()
        if key.startswith("topologyMap")
    }
    # A same-name grace is not a physical boss occurrence. Exact placements
    # remain available through native instance assertions and explicit relations.

    # Boss <-> Remembrance bidirectional pairs (contract 4.4): the boss
    # entity carries the remembrance as its kill reward; the remembrance
    # entity carries the boss source relation.
    pairs_path = DATA / "entities" / "boss-remembrance-pairs.json"
    if pairs_path.is_file():
        for row in json.loads(pairs_path.read_text(encoding="utf-8")).get("records", []):
            boss_record = records.get(row.get("boss"))
            remembrance_record = records.get(row.get("remembrance"))
            if boss_record is None or remembrance_record is None:
                continue
            relation_id = f"boss-reward:{row.get('boss')}:{row.get('remembrance')}"
            boss_rel = {
                "id": relation_id,
                "from": row.get("boss"),
                "method": "boss_reward",
                "items": [{"item": row.get("remembrance"), "name": remembrance_record.get("name"), "num": 1}],
                "endpointInstances": [],
                "topologyBinding": {
                    "status": "coordinate_endpoint",
                    "routeNodeIds": [],
                    "semanticNodeIds": [],
                    "reason": "boss kill reward; arena map binding unresolved at entity level",
                },
                "evidence": row.get("evidence", []),
                "verification": "official_fmg_caption_bidirectional",
            }
            existing = [
                relation for relation in boss_record.get("acquisitions", [])
                if relation.get("id") == relation_id
            ]
            if not existing:
                boss_record.setdefault("acquisitions", []).append(boss_rel)
                boss_record.setdefault("counts", {})["acquisitions"] = len(boss_record["acquisitions"])
            if remembrance_record is not None and not any(
                rel.get("id") == relation_id for rel in remembrance_record.get("acquisitions", [])
            ):
                remembrance_record.setdefault("acquisitions", []).append({
                    "id": relation_id,
                    "from": row.get("boss"),
                    "method": "boss_reward",
                    "items": [{"item": row.get("remembrance"), "name": remembrance_record.get("name"), "num": 1}],
                    "endpointInstances": [],
                    "topologyBinding": {
                        "status": "coordinate_endpoint",
                        "routeNodeIds": [],
                        "semanticNodeIds": [],
                        "reason": "dropped by the final DLC boss",
                    },
                    "evidence": row.get("evidence", []),
                    "verification": "official_fmg_caption_bidirectional",
                })
                remembrance_record.setdefault("counts", {})["acquisitions"] = len(remembrance_record["acquisitions"])

    # Weapon family search aliases so family words (盾牌, ...) surface the
    # whole family like the user expects (ch11 盾牌 word check).
    FAMILY_SEARCH_ALIASES = {
        "shield": ["盾牌", "盾"],
    }
    for record in records.values():
        family = str((record.get("properties") or {}).get("weaponFamily") or "")
        family_aliases = FAMILY_SEARCH_ALIASES.get(family, [])
        if not family_aliases:
            continue
        record.setdefault("properties", {})["familySearchAliases"] = list(family_aliases)
        existing = [str(value) for value in record.get("aliases", [])]
        # Family words always lead the alias list so family-word queries
        # surface the family regardless of alias ordering/truncation.
        record["aliases"] = family_aliases + [value for value in existing]
        record["aliases"] = list(dict.fromkeys(record["aliases"]))

    # Common alias vocabulary: community names register as search aliases
    # without changing canonical names (contract 5.2).
    common_alias_path = DATA / "entities" / "common-alias-vocab.json"
    if common_alias_path.is_file():
        for row in json.loads(common_alias_path.read_text(encoding="utf-8")).get("records", []):
            alias_record = records.get(row.get("entityId"))
            if alias_record is None:
                continue
            for alias in row.get("aliases") or []:
                if alias not in alias_record.get("aliases", []):
                    alias_record.setdefault("aliases", []).append(alias)

    # Official zh label merge: graph-derived entities whose canonical record
    # lacks a zh name take the official-zh-mapping label (level official) so
    # the official Chinese name is both displayed and searchable (5.1).
    for record in records.values():
        label_entry = (zh_mapping_payload.get("nodes") or {}).get(record.get("id"))
        zh_label = ((label_entry or {}).get("label") or {}).get("zh")
        current = record.get("name") or {}
        current_zh = str(current.get("zh") or "")
        current_en = str(current.get("en") or "")
        if not zh_label or (current_zh and current_zh != current_en):
            continue
        name = dict(current)
        name["zh"] = zh_label
        record["name"] = name
        if ((label_entry.get("label") or {}).get("level")) in {"official", "already_zh"}:
            record.setdefault("properties", {})["officialZhName"] = True

    # 5.1 explicit markers for non-official names.  Official bilingual names
    # come from the registry/catalog FMG tables; graph- and instance-derived
    # labels (拾取点, gate names, summon pools, teleports, world states, ...)
    # are display summaries that do not exist as official item names.  A
    # missing official Chinese name is marked the same way.
    OFFICIAL_NAME_SOURCES = {"entity-registry", "location-catalog", "place-name-vocab"}
    for record in records.values():
        name = record.get("name") or {}
        official = bool(set(record.get("sources", [])) & OFFICIAL_NAME_SOURCES)
        props = record.setdefault("properties", {})
        if not official:
            props["officialEnName"] = False
        if not (name.get("zh") or "").strip():
            props["officialZhName"] = False
    # Native field checks enrich detail without modifying routing authorization.
    native_path = ROOT / ".local-work/central-integration/native-facts.json"
    if native_path.is_file():
        native = json.loads(native_path.read_text(encoding="utf-8"))
        for entity_id, facts in native.get("byEntity", {}).items():
            if entity_id in records:
                records[entity_id].setdefault("properties", {})["nativeFacts"] = facts
    payload = {
        "schema": "elden-ring-player-entity-index@1",
        "builtFrom": [
            "entity-registry", "location-catalog", "gap-catalog",
            "acquisition-registry", "pickup-location-bindings",
            "reinforce-catalog", "graph-v1",
            "msb-message-regions",
        "summon-endpoints",
            "local-abstract-topology-graph",
            "formal-acquisition-access-bindings",
            "formal-composable-acquisition-routes-v5",
        ],
        "entityAliases": entity_aliases,
        "stats": stats,
        "coverageGaps": acquisitions.get("coverageGaps", []),
        "onlineSourceGaps": acquisitions.get("onlineSourceGaps", []),
        "verifiedNoDropFacts": acquisitions.get("verifiedNoDropFacts", []),
        "verifiedUnusedMapLotFacts": acquisitions.get("verifiedUnusedMapLotFacts", []),
        "sellerUnresolvedRecords": acquisitions.get("sellerUnresolvedRecords", []),
        "serviceMenuRecords": acquisitions.get("serviceMenuRecords", []),
        "testShopRowRecords": acquisitions.get("testShopRowRecords", []),
        "sourceExclusions": acquisitions.get("sourceExclusions", []),
        "entities": sorted(records.values(), key=lambda record: (record["name"].get("zh", ""), record["id"])),
    }
    isolation_path = ROOT / ".local-work/central-integration/consumer-isolation.json"
    isolation_path.parent.mkdir(parents=True, exist_ok=True)
    isolation_path.write_text(json.dumps(consumer_isolation, ensure_ascii=False, indent=2)+"\n", encoding="utf-8")
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(json.dumps(stats, ensure_ascii=False, indent=2))
    print(f"wrote {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
