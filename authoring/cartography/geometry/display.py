#!/usr/bin/env python3
"""Build simplified routes from ordered edges and exact anchors in one edition.
Reuse a road when endpoints, direction, mechanism and conditions match.
Report invalid links individually and mark transfers separately from walking.

用同一版本的有序路线边与精确锚点生成简图。
端点、方向、机制和通行条件相同的路段可供多条路线共用。
逐条报告异常连接，并单独标明换乘动作。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
from pathlib import Path
from typing import Any

ROOT = Path.cwd().resolve(strict=True)
from cartography.geometry.shared import edge_key  # noqa: E402

ENTITIES = ROOT / "data" / "v1" / "entities"
GRAPH = ROOT / "data" / "v1" / "graph-v1.json"
REGISTRY = ENTITIES / "formal-composable-acquisition-routes-v5.json"
ANCHORS = ENTITIES / "route-map-anchor-bindings.json"
SHARED_TOPOLOGY = ENTITIES / "shared-topology-v1.json"
OUTPUT = ENTITIES / "route-display-geometry-v1.json"
SCHEMA = "elden-ring-route-display-geometry@1"

#: Show jumps, lifts and similar movements separately from ordinary walking segments.
#: 跳跃、升降机等动作单独标注，以免玩家误以为可以步行直达。
VERTICAL_MECHANISMS = {
    "jump_down", "ladder", "lift", "stairs", "portal", "spirit_spring",
    "sealed_chest", "chest", "locked_door",
}
#: These mechanisms can connect distinct map instances.
#: 这些通行机制允许跨地图实例移动。
CROSS_MAP_MECHANISMS = {"portal", "spirit_spring"}

#: The cutoff separates measured links (3.5–181.4 pixels) from two false links
#: across continents (3,037 and 4,933 pixels).
#: 样本中有效路段长 3.5 至 181.4 个像素。两条误连大陆两端的路段长 3,037 和 4,933 个像素，
#: 因此阈值取在两组之间。
MAX_LINK_PIXELS = 400.0


def _load(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _anchor_index(payload: dict[str, Any]) -> dict[str, dict[str, Any]]:
    index: dict[str, dict[str, Any]] = {}
    for record in payload.get("records") or []:
        node_id = record.get("routeNodeId")
        if isinstance(node_id, str) and node_id:
            index[node_id] = record
    return index


def _anchor_point(record: dict[str, Any] | None) -> dict[str, Any] | None:
    """Return the display point only when the anchor is exact.
    只有精确匹配的锚点才返回显示坐标。
    """
    if not isinstance(record, dict) or record.get("bindingStatus") != "exact":
        return None
    point = record.get("marker") or record.get("anchor")
    if not isinstance(point, dict):
        return None
    pixel = point.get("pixel")
    master = point.get("master")
    if (not isinstance(pixel, dict) or pixel.get("x") is None or pixel.get("y") is None
            or not isinstance(master, str) or not master):
        return None
    return {
        "master": master,
        "x": float(pixel["x"]),
        "y": float(pixel["y"]),
        "anchorId": point.get("id"),
        "precision": point.get("precision"),
        "sourceType": point.get("sourceType") or "online_marker",
        "projectionId": point.get("projectionId"),
    }


def _map_id(record: dict[str, Any] | None) -> str | None:
    if not isinstance(record, dict):
        return None
    game = record.get("gameWorld")
    if not isinstance(game, dict):
        return None
    value = game.get("mapId")
    if not isinstance(value, str) or not value:
        return None
    for suffix in (".msb.dcx", "_msb_dcx", ".dcx"):
        if value.endswith(suffix):
            value = value[: -len(suffix)]
    return value


def _game_position(record: dict[str, Any] | None) -> dict[str, float] | None:
    if not isinstance(record, dict):
        return None
    game = record.get("gameWorld")
    if not isinstance(game, dict):
        return None
    position = game.get("position")
    if not isinstance(position, dict):
        return None
    try:
        return {axis: float(position[axis]) for axis in ("x", "y", "z")}
    except (KeyError, TypeError, ValueError):
        return None


def _distance(a: dict[str, float], b: dict[str, float]) -> float:
    return math.sqrt(sum((a[axis] - b[axis]) ** 2 for axis in ("x", "y", "z")))


def road_identity(edge: dict[str, Any]) -> str:
    """Identify a physical road independently of the items reached along it.
    用路段本身识别道路，使沿途不同物品可以共用同一路段。
    """
    return "road:" + edge_key({
        "fromNodeId": edge.get("from"),
        "toNodeId": edge.get("to"),
        "fromMapId": edge.get("fromMapId"),
        "toMapId": edge.get("toMapId"),
        "mechanism": edge.get("mechanism"),
        "direction": edge.get("direction") or "forward",
        "conditionStatus": ("required" if edge.get("requires") else "none_known"),
        "requires": list(edge.get("requires") or []),
    })


def render_kind(mechanism: str | None) -> str:
    """Classify compound movements by their components so stairs and doors remain visible.
    逐项识别组合动作中的楼梯和门等机制，避免把整段误标为普通步行。
    """
    text = (mechanism or "").lower()
    if "portal" in text or "spirit_spring" in text:
        return "teleport_link"
    if any(word in text for word in ("jump", "ladder", "lift", "stairs")):
        return "vertical_link"
    if any(word in text for word in ("chest", "locked_door", "sealed")):
        return "interact_link"
    return "walk_link"


def build() -> dict[str, Any]:
    graph = _load(GRAPH)
    registry = _load(REGISTRY)
    shared_topology = _load(SHARED_TOPOLOGY)
    anchors = _anchor_index(_load(ANCHORS))
    edge_by_id = {edge.get("id"): edge for edge in graph.get("edges") or []}
    node_by_id = {node.get("id"): node for node in graph.get("nodes") or []}

    roads: dict[str, dict[str, Any]] = {}
    blocked: list[dict[str, Any]] = []
    routes: list[dict[str, Any]] = []
    for route in registry.get("routes") or []:
        route_id = route.get("routeId")
        road_ids: list[str] = []
        covered = 0
        link_count = 0
        for edge_id in route.get("pathEdgeIds") or []:
            edge = edge_by_id.get(edge_id)
            if not isinstance(edge, dict):
                blocked.append({"routeId": route_id, "edgeId": edge_id,
                                "reason": "path_edge_not_in_graph"})
                continue
            road_id = road_identity(edge)
            road = roads.get(road_id)
            if road is None:
                road = _build_road(road_id, edge_id, edge, anchors, node_by_id)
                roads[road_id] = road
            road_ids.append(road_id)
            status = road.get("status")
            if status in ("drawable", "cross_plane_link"):
                covered += 1
            if status == "cross_plane_link":
                link_count += 1
        total_edges = len(route.get("pathEdgeIds") or [])
        if road_ids and covered == total_edges:
            route_status = "linked" if link_count else "drawable"
        else:
            route_status = "blocked"
        routes.append({
            "routeId": route_id,
            "relationId": route.get("relationId"),
            "entityIds": list(route.get("entityIds") or []),
            "mapId": route.get("mapId"),
            "roadIds": road_ids,
            "crossPlaneLinkCount": link_count,
            "status": route_status,
        })

    # Shared scenes reference the same road record across all acquisition instances.
    # 同一场景的多个获取实例可以引用同一条道路记录。
    shared_routes: list[dict[str, Any]] = []
    for scene in shared_topology.get("scenes") or []:
        scene_id = scene.get("sceneId")
        for query in scene.get("queries") or []:
            step_nodes = [query.get("startNodeId")]
            road_ids = []
            unplaced: list[str] = []
            for edge_id in query.get("pathEdgeIds") or []:
                edge = edge_by_id.get(edge_id)
                if not isinstance(edge, dict):
                    unplaced.append(edge_id)
                    continue
                road_id = road_identity(edge)
                road = roads.get(road_id)
                if road is None:
                    road = _build_road(road_id, edge_id, edge, anchors, node_by_id)
                    roads[road_id] = road
                road_ids.append(road_id)
                if road.get("status") not in ("drawable", "cross_plane_link"):
                    unplaced.append(edge.get("to"))
                step_nodes.append(edge.get("to"))
            covered_count = sum(1 for rid in road_ids
                                if roads.get(rid, {}).get("status")
                                in ("drawable", "cross_plane_link"))
            line_count = sum(1 for rid in road_ids
                             if roads.get(rid, {}).get("status") == "drawable")
            shared_routes.append({
                "sceneId": scene_id,
                "queryId": query.get("queryId"),
                "entityId": query.get("entityId"),
                "startNodeId": query.get("startNodeId"),
                "endNodeId": query.get("endNodeId"),
                "stepNodeIds": step_nodes,
                "unplacedStepNodeIds": unplaced,
                "roadIds": road_ids,
                "status": ("drawable" if road_ids and line_count == len(road_ids)
                           else "linked" if road_ids and covered_count == len(road_ids)
                           else "partial" if covered_count else "blocked"),
            })

    drawable = {key: value for key, value in roads.items() if value.get("status") == "drawable"}
    links = {key: value for key, value in roads.items()
             if value.get("status") == "cross_plane_link"}
    rejected = {key: value for key, value in roads.items()
                if value.get("status") not in ("drawable", "cross_plane_link")}
    for road in list(drawable.values()) + list(links.values()):
        users = [row["routeId"] for row in routes if road["roadId"] in row["roadIds"]]
        users += [row["queryId"] for row in shared_routes if road["roadId"] in row["roadIds"]]
        road["usedByRouteCount"] = len(users)
        road["usedBy"] = sorted(users)[:8]
    payload = {
        "schema": SCHEMA,
        "routeDisplayPolicy": {
            "displaySpace": "master_tile_pixel",
            "meaning": ("simplified evidence-backed display line; it is NOT verified "
                        "per-metre walking geometry"),
            "sharing": ("one record per stable road identity; acquisition instances "
                        "reference roadIds and never copy the coordinate array"),
            "crossPlanePolicy": ("two exact anchors on different master tiles are published "
                                 "as a cross-plane link: both ends are located on their own "
                                 "basemap and NO line is drawn between them"),
            "separateMechanisms": sorted(VERTICAL_MECHANISMS | CROSS_MAP_MECHANISMS),
            "maxLinkPixels": MAX_LINK_PIXELS,
        },
        "summary": {
            "routeCount": len(routes),
            "drawableRouteCount": sum(1 for row in routes if row["status"] == "drawable"),
            "linkedRouteCount": sum(1 for row in routes if row["status"] == "linked"),
            "expressibleRouteCount": sum(1 for row in routes
                                         if row["status"] in ("drawable", "linked")),
            "blockedRouteCount": sum(1 for row in routes if row["status"] == "blocked"),
            "sharedRouteCount": len(shared_routes),
            "sharedDrawableRouteCount": sum(1 for row in shared_routes
                                            if row["status"] == "drawable"),
            "roadCount": len(drawable),
            "crossPlaneLinkCount": len(links),
            "rejectedRoadCount": len(rejected),
            "sharedRoadCount": sum(1 for road in drawable.values()
                                   if road.get("usedByRouteCount", 0) > 1),
            "renderedBytes": 0,
        },
        "roads": [drawable[key] for key in sorted(drawable)],
        "crossPlaneLinks": [links[key] for key in sorted(links)],
        "rejectedRoads": [rejected[key] for key in sorted(rejected)],
        "routes": routes,
        "sharedRoutes": shared_routes,
    }
    payload["summary"]["renderedBytes"] = len(
        json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    return payload


def _plane_of(node_by_id: dict[str, Any], node_id: Any) -> dict[str, Any]:
    """Use layer and world epoch. The floor field can contain an object name instead of a floor
    number.
    只采用图层与世界阶段信息，因为 floor 字段可能存放物件名。
    """
    node = node_by_id.get(node_id) if isinstance(node_id, str) else None
    if not isinstance(node, dict):
        return {}
    facts: dict[str, Any] = {}
    layer = node.get("layer")
    if isinstance(layer, str) and layer:
        facts["layer"] = layer
    epoch = node.get("worldEpoch")
    if isinstance(epoch, str) and epoch:
        facts["worldEpoch"] = epoch
    return facts


def _build_road(road_id: str, edge_id: str, edge: dict[str, Any],
                anchors: dict[str, dict[str, Any]],
                node_by_id: dict[str, Any] | None = None) -> dict[str, Any]:
    from_node, to_node = edge.get("from"), edge.get("to")
    mechanism = edge.get("mechanism")
    node_by_id = node_by_id or {}
    from_plane = _plane_of(node_by_id, from_node)
    to_plane = _plane_of(node_by_id, to_node)
    plane = {}
    if from_plane and from_plane == to_plane:
        plane = dict(from_plane)
    elif from_plane or to_plane:
        # Preserve both ends of a transition when their states differ.
        # 两端状态不同时，保留完整的状态转换信息。
        plane = {"planeTransition": {"from": from_plane, "to": to_plane}}
    base = {
        "roadId": road_id,
        "edgeIds": [edge_id],
        "fromNodeId": from_node,
        "toNodeId": to_node,
        "mechanism": mechanism,
        "renderKind": render_kind(mechanism),
        **plane,
        "direction": edge.get("direction") or "forward",
        "conditionStatus": "required" if edge.get("requires") else "none_known",
        "requires": list(edge.get("requires") or []),
        "sourceEvidence": list(edge.get("sourceEvidence") or [])[:4],
    }
    from_record, to_record = anchors.get(from_node), anchors.get(to_node)
    from_point, to_point = _anchor_point(from_record), _anchor_point(to_record)
    if from_point is None or to_point is None:
        missing = [name for name, point in (("from", from_point), ("to", to_point))
                   if point is None]
        return {**base, "status": "rejected", "reason": "endpoint_has_no_exact_anchor",
                "missingEndpoints": missing}
    if from_point["master"] != to_point["master"]:
        # Link different basemaps by marked endpoints. A continuous line would imply a walk across
        # planes.
        # 两端位于不同底图时，分别标记出入点和换层方式，以免连线误导玩家跨层步行。
        return {
            **base,
            "status": "cross_plane_link",
            "crossPlaneExpression": "two_located_ends_no_walking_line",
            "fromAnchor": {"master": from_point["master"],
                           "pixel": {"x": from_point["x"], "y": from_point["y"]},
                           "anchorId": from_point["anchorId"],
                           "sourceType": from_point["sourceType"],
                           "precision": from_point["precision"],
                           "projectionId": from_point["projectionId"]},
            "toAnchor": {"master": to_point["master"],
                         "pixel": {"x": to_point["x"], "y": to_point["y"]},
                         "anchorId": to_point["anchorId"],
                         "sourceType": to_point["sourceType"],
                         "precision": to_point["precision"],
                         "projectionId": to_point["projectionId"]},
            "masters": sorted({from_point["master"], to_point["master"]}),
            "fromMapId": _map_id(from_record),
            "toMapId": _map_id(to_record),
            "verifiedWalkingGeometry": False,
            "oneWay": mechanism in {"jump_down", "portal"},
        }
    from_map, to_map = _map_id(from_record), _map_id(to_record)
    cross_map_instance = bool(from_map and to_map and from_map != to_map)
    pixel_distance = math.hypot(from_point["x"] - to_point["x"], from_point["y"] - to_point["y"])
    from_position, to_position = _game_position(from_record), _game_position(to_record)
    native_distance = (_distance(from_position, to_position)
                       if from_position and to_position else None)
    if (render_kind(mechanism) != "teleport_link" and pixel_distance > MAX_LINK_PIXELS):
        return {**base, "status": "rejected", "reason": "anchor_distance_implausible",
                "pixelDistance": round(pixel_distance, 1),
                "nativeDistance": round(native_distance, 1) if native_distance is not None else None}
    return {
        **base,
        "status": "drawable",
        "master": from_point["master"],
        "fromMapId": from_map,
        "toMapId": to_map,
        "crossMapInstance": cross_map_instance,
        "fromPixel": {"x": from_point["x"], "y": from_point["y"]},
        "toPixel": {"x": to_point["x"], "y": to_point["y"]},
        "pixelDistance": round(pixel_distance, 3),
        "nativeDistance": round(native_distance, 3) if native_distance is not None else None,
        "geometryClass": "simplified_anchor_pair",
        "verifiedWalkingGeometry": False,
        "oneWay": mechanism in {"jump_down", "portal"},
        "endpointAnchors": {
            "from": {"anchorId": from_point["anchorId"], "sourceType": from_point["sourceType"],
                     "precision": from_point["precision"], "projectionId": from_point["projectionId"]},
            "to": {"anchorId": to_point["anchorId"], "sourceType": to_point["sourceType"],
                   "precision": to_point["precision"], "projectionId": to_point["projectionId"]},
        },
    }


def write_output(payload: dict[str, Any], path: Any = None) -> Path:
    """Serialize once for every entry point and replace the staged file atomically to keep
    snapshots reproducible.
    各入口共用同一套序列化逻辑，写完后再原子替换目标文件，确保快照可复现。
    """
    target = Path(path or OUTPUT)
    target.parent.mkdir(parents=True, exist_ok=True)
    staged = target.with_name(target.name + ".staged")
    staged.write_text(json.dumps(payload, ensure_ascii=False, indent=1, sort_keys=True) + "\n",
                      encoding="utf-8", newline="\n")
    os.replace(staged, target)
    return target


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="build-route-display-geometry.py")
    parser.add_argument("--out", default=str(OUTPUT))
    parser.add_argument("--emit-report", action="store_true")
    args = parser.parse_args(argv)
    payload = build()
    out = write_output(payload, args.out)
    digest = hashlib.sha256(out.read_bytes()).hexdigest()
    summary = dict(payload["summary"])
    summary["output"] = str(out.relative_to(ROOT)).replace("\\", "/")
    summary["sha256"] = digest
    print(json.dumps(summary, ensure_ascii=False, indent=1))
    if args.emit_report:
        for road in payload["rejectedRoads"]:
            print("REJECTED", road["roadId"][:24], road.get("reason"),
                  road.get("fromNodeId"), "->", road.get("toNodeId"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
