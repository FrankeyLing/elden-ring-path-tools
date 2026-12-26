"""Inspect evidence attached to an individual map.
核对一张地图对应的原始证据。
"""

from typing import NamedTuple


class MapIndex(NamedTuple):
    schema: str
    section: str
    present: str
    absent: str
    field: str = "map_id"


INDICES = {
    "local-nva": MapIndex(
        "local-nva-navmesh", "records",
        "local_nva_oodle_decoded_exact", "local_nva_file_absent",
    ),
    "local-nva/connectivity": MapIndex(
        "local-nva-connectivity", "maps",
        "local_nva_connectivity_candidate_exact", "local_nva_connectivity_candidate_absent",
    ),
    "local-nva/boundary-pairs": MapIndex(
        "local-nva-boundary-pair", "maps",
        "local_nva_boundary_pair_exact_with_hkx2_conflict_audit", "local_nva_boundary_pair_map_absent",
    ),
    "local-map-coverage/classification": MapIndex(
        "local-map-coverage-classification", "records",
        "local_map_coverage_classification_exact", "local_map_coverage_classification_absent",
    ),
    "local-nvmhktbnd": MapIndex(
        "local-nvmhktbnd", "records",
        "local_nvmhktbnd_bnd4_tag0_indexed", "local_nvmhktbnd_file_absent",
    ),
    "local-nvmhktbnd/hkx2-geometry": MapIndex(
        "local-nvmhktbnd-hkx2-geometry", "records",
        "local_nvmhktbnd_hkx2_geometry_deserialized", "local_nvmhktbnd_geometry_record_absent", "MapId",
    ),
    "local-native-topology-evidence-chain": MapIndex(
        "local-native-topology-evidence-chain", "maps",
        "local_native_nva_to_hkx2_evidence_chain_joined", "local_native_topology_evidence_map_absent",
    ),
}


def indexed(data, map_id, topic):
    spec = INDICES[topic]
    record = next((row for row in data[spec.section] if row.get(spec.field) == map_id), None)
    result = {
        "schema": f"elden-ring-{spec.schema}-map@1",
        "map_id": map_id,
        "record_present": record is not None,
        "routeable": False,
        "verification_state": spec.present if record is not None else spec.absent,
    }
    if record is not None or topic == "local-map-coverage/classification":
        result.update(record=record, model=data.get("model", {}))
    return result


BINDINGS = {
    "local-native-msbe-model-bindings": "local_native_to_msbe_model_identity_map",
    "local-msbe-native-endpoint-bindings": "local_msbe_connect_collision_to_nva_candidates_map",
}


def bindings(data, map_id, topic):
    records = [row for row in data["records"] if row.get("map_id") == map_id]
    row = next((row for row in data["maps"] if row.get("map_id") == map_id), None)
    return {
        "schema": f"elden-ring-{topic}-map@1",
        "map_id": map_id,
        "map": row,
        "record_present": row is not None,
        "records": records,
        "record_count": len(records),
        "model": data.get("model", {}),
        "routeable": False,
        "verification_state": BINDINGS[topic] + ("_exact" if row is not None else "_absent"),
    }


def transitions(data, map_id):
    def incident(section):
        return [
            row for row in data.get(section, [])
            if any(row.get(side, {}).get("map_id") == map_id for side in ("from", "to"))
        ]

    return {
        "schema": "elden-ring-local-transition-audit-map@1",
        "map_id": map_id,
        "endpoint_pairs": incident("endpoint_pairs"),
        "scripted_warp_bindings": incident("scripted_warp_bindings"),
        "scripted_map_warp_bindings": incident("scripted_map_warp_bindings"),
        "interaction_candidates": [
            row for row in data.get("interaction_candidates", []) if row.get("map_id") == map_id
        ],
        "model": data.get("model", {}),
        "verification_state": "local_msbe_verified",
    }


def layers(data, map_id):
    records = [row for row in data.get("records", []) if not map_id or row.get("map_id") == map_id]
    map_coverage = [
        row
        for row in data.get("map_layer_coverage", [])
        if not map_id or row.get("map_id") == map_id
    ]
    return {
        "schema": "elden-ring-local-msbe-layer-index-query@1",
        "map_id": map_id or None,
        "records": records,
        "map_layer_coverage": map_coverage,
        "record_count": len(records),
        "distinct_layer_values": len({row.get("map_studio_layer") for row in records}),
        "model": data.get("model", {}),
        "routeable": False,
        "verification_state": "local_msbe_verified",
    }


def native_graph(data, map_id):
    map_record = next(
        (row for row in data.get("maps", []) if row.get("map_id") == map_id),
        None,
    )
    nodes = [row for row in data.get("nodes", []) if row.get("map_id") == map_id]
    edges = [row for row in data.get("edges", []) if row.get("from_map_id") == map_id]
    connector_edges = [
        row for row in data.get("connector_edges", [])
        if row.get("from_map_id") == map_id
    ]
    cross_layer_relations = [
        row for row in data.get("cross_layer_relations", [])
        if row.get("from_map_id") == map_id
    ]
    if map_record is None:
        return {
            "schema": "elden-ring-local-native-topology-graph-map@1",
            "map_id": map_id,
            "record_present": False,
            "nodes": [],
            "edges": [],
            "connector_edges": [],
            "cross_layer_relations": [],
            "routeable": False,
            "verification_state": "local_native_topology_graph_map_absent",
        }
    return {
        "schema": "elden-ring-local-native-topology-graph-map@1",
        "map_id": map_id,
        "record_present": True,
        "map": map_record,
        "nodes": nodes,
        "edges": edges,
        "connector_edges": connector_edges,
        "cross_layer_relations": cross_layer_relations,
        "node_count": len(nodes),
        "edge_count": len(edges),
        "connector_edge_count": len(connector_edges),
        "cross_layer_relation_count": len(cross_layer_relations),
        "model": data.get("model", {}),
        "routeable": False,
        "verification_state": "local_native_nva_boundary_graph_exact",
    }


def local_topology(data, map_id):
    map_node_id = f"local_map_{map_id}"
    map_node = next((node for node in data.get("nodes", []) if node.get("id") == map_node_id), None)
    if map_node is None:
        raise FileNotFoundError(f"local abstract topology map not found: {map_id}")
    candidate_nodes = [node for node in data.get("nodes", []) if node.get("map_id") == map_id]
    candidate_ids = {node.get("id") for node in candidate_nodes}
    structural_edges = [
        edge for edge in data.get("structural_edges", []) if edge.get("from") == map_node_id
    ]
    relations = [
        relation
        for relation in data.get("relations", [])
        if relation.get("from") in candidate_ids | {map_node_id}
        or relation.get("to") in candidate_ids | {map_node_id}
    ]
    return {
        "schema": "elden-ring-local-abstract-entity-topology-map@1",
        "map_id": map_id,
        "map": map_node,
        "candidate_nodes": candidate_nodes,
        "structural_edges": structural_edges,
        "relations": relations,
        "model": data.get("model", {}),
        "verification_state": "local_msbe_verified",
    }


def local_graph(data, map_id):
    map_node_id = f"local_map_{map_id}"
    map_node = next((node for node in data["nodes"] if node.get("id") == map_node_id), None)
    if map_node is None:
        raise FileNotFoundError(f"Local abstract graph map not found: {map_id}")
    local_nodes = [node for node in data["nodes"] if node.get("map_id") == map_id]
    node_ids = {node["id"] for node in local_nodes} | {map_node_id}

    def incident(row):
        return row.get("from") in node_ids or row.get("to") in node_ids

    def crossing(row):
        return incident(row) or map_id in (row.get("from_map_id"), row.get("to_map_id"))

    edges = [row for row in data.get("edges", []) if crossing(row)]
    linked = {row[key] for row in edges for key in ("from", "to") if row.get(key)} - node_ids
    neighbors = [node for node in data["nodes"] if node["id"] in linked]

    # Preserve references across map boundaries, including unresolved interactions.
    # 保留跨图引用和待查的交互记录。
    result = {
        "schema": "elden-ring-local-abstract-topology-graph-map@1",
        "map_id": map_id,
        "map": map_node,
        "candidate_nodes": [node for node in local_nodes if node["id"] != map_node_id],
        "nodes": local_nodes + neighbors,
        "edges": edges,
        "structural_edges": [row for row in edges if row.get("edge_family") == "native_msbe_map_declaration"],
        "interaction_map_identity_relations": [
            row for row in data.get("interaction_map_identity_relations", []) if crossing(row)
        ],
        "status": data.get("status", {}),
        "model": data.get("model", {}),
        "verification_state": "local_msbe_verified_merged_abstract_topology",
    }
    for name in (
        "relations", "layer_relations", "layer_membership_relations", "interaction_relations",
        "interaction_mechanism_pair_relations", "interaction_transport_relations",
        "native_identity_relations", "native_identity_layer_relations",
    ):
        result[name] = [row for row in data.get(name, []) if incident(row)]
    for name in (
        "layer_coverage", "interaction_relation_unresolved", "interaction_transport_unresolved",
        "interaction_map_identity_unresolved", "objact_state_evidence",
    ):
        result[name] = [row for row in data.get(name, []) if row.get("map_id") == map_id]
    return result


def candidate(data, map_id):
    node = next((row for row in data.get("nodes", []) if row.get("mapId") == map_id), None)
    if node is None:
        raise FileNotFoundError(f"abstract topology candidate map not found: {map_id}")
    adjacency = data.get("adjacency", {}).get(map_id, {})
    edge_ids = set(adjacency.get("outgoingEdgeIds", [])) | set(adjacency.get("incomingEdgeIds", []))
    edges = [edge for edge in data.get("edges", []) if edge.get("id") in edge_ids]
    transports = [row for row in data.get("transportRelations", []) if row.get("id") in edge_ids]
    layer_ids = set(node.get("layerIds", []))
    layers = [row for row in data.get("layers", []) if row.get("id") in layer_ids]
    layer_relations = [
        row for row in data.get("layerRelations", [])
        if row.get("fromMapId") == map_id or row.get("layerId") in layer_ids
    ]
    return {
        "schema": "elden-ring-abstract-topology-candidates-map@2",
        "mapId": map_id,
        "node": node,
        "layers": layers,
        "layerRelations": layer_relations,
        "adjacency": adjacency,
        "edges": edges,
        "transportRelations": transports,
        "routeable": False,
        "status": data.get("status"),
        "note": "请在正式规划器中核对方向、通行条件和端点。",
    }


def native(data, map_id):
    coverage = next(
        (row for row in data.get("mapCoverage", []) if row.get("mapId") == map_id),
        None,
    )
    if coverage is None:
        return {
            "schema": "elden-ring-abstract-native-topology-map@1",
            "found": False,
            "mapId": map_id,
            "reason": "map_not_in_native_coverage_index",
            "routeable": False,
        }
    nodes = [row for row in data.get("nodes", []) if row.get("mapId") == map_id]
    node_ids = {row.get("id") for row in nodes}
    edges = [
        row for row in data.get("edges", [])
        if row.get("from") in node_ids or row.get("to") in node_ids
    ]
    bindings = [
        row for row in data.get("bindings", [])
        if row.get("fromMapId") == map_id or row.get("toMapId") == map_id
    ]
    return {
        "schema": "elden-ring-abstract-native-topology-map@1",
        "found": True,
        "mapId": map_id,
        "coverage": coverage,
        "nodes": nodes,
        "edges": edges,
        "bindings": bindings,
        "routeable": False,
        "note": "原生分区和身份映射用于核对地图之间的连接。",
    }


PROJECTIONS = {
    "local-native-topology-graph": native_graph,
    "local-abstract-topology": local_topology,
    "local-abstract-topology-graph": local_graph,
    "abstract-topology-candidates": candidate,
    "abstract-native-topology": native,
    "local-transition-audit": transitions,
}


def project(data, map_id, topic):
    if topic in INDICES:
        return indexed(data, map_id, topic)
    if topic in BINDINGS:
        return bindings(data, map_id, topic)
    return PROJECTIONS[topic](data, map_id)
