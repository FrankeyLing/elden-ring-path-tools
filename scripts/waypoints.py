"""Project reviewed waypoint references without granting step-by-step navigation.
从核验过的地点连接中提取途经点，保留逐步导航的独立证据要求。
"""

from pathlib import Path

from scripts.snapshot_reader import content_digest, read_manifest, within


# Only the approval digest belongs in the tools package. The source edge list stays private.
# 工具包只登记核验文件的摘要，原始连接清单留在私有资料仓。
REVIEW_DIGEST = "c47e4fb1913e31a05f966264b7d9160d937fe79efc178290d4943edb555f6d4d"
WALK_TAGS = {
    "walk", "cross_checked", "backtrack", "branch", "one_way", "vertical", "hazard", "optional",
    "surface", "underground", "lakebed", "rooftop", "legacy", "legacy_entrance", "entrance",
    "bridge", "junction", "landmark", "vertical_region", "boss_approach",
}


def reviewed_waypoints(folder: Path, pointer: dict, graph: dict, registries: dict) -> dict:
    review = read_manifest(within(folder, "waypoint-review.json"))
    if (review.get("schema") != "waypoint-review@1" or review.get("snapshotId") != pointer["snapshotId"]
            or review.get("rulesVersion") != pointer["rulesVersion"]
            or review.get("graph") != pointer["files"]["data/v1/graph-v1.json"]["sha256"]
            or content_digest(review) != REVIEW_DIGEST):
        raise ValueError("Waypoint review does not match the approved generation")

    names = review["nodes"]
    graces = registries["player-guide"]["graces"]
    search = registries["player-search"]
    source_ids = {row["id"] for row in graph["sourceEvidence"]}
    nodes = {row["id"]: row for row in graph["nodes"]}
    edges = {row["id"]: row for row in graph["edges"]}
    if len(edges) != len(graph["edges"]) or len(nodes) != len(graph["nodes"]):
        raise ValueError("Duplicate waypoint evidence identifier")
    indexed = {(a, b) for a, b, requires in search["edges"] if requires == []}

    def verified(row):
        citations = set(row["sourceEvidence"])
        return row["verificationState"] == "online_cross_checked" and len(citations) >= 2 and citations <= source_ids

    def layer(key):
        node = nodes[key]
        if not verified(node) or node.get("isCatalog"):
            raise ValueError(f"Unverified waypoint: {key}")
        if node["kind"] == "grace":
            position = graces[key][3]
            if not position or position[0] not in {"M00", "M01", "M10"} or key in names:
                raise ValueError(f"Missing or shadowed grace: {key}")
            return position[0]
        # This edition uses surface landmarks only. No lift, portal or dialogue can bridge two maps.
        # 本版只采用地表地标，升降机、传送门和对话都不能用来连接两张地图。
        if (node["kind"] not in {"entrance", "landmark"} or node["layer"] != "surface"
                or key not in names or key not in search["labels"] or key in graces):
            raise ValueError(f"Unknown waypoint landmark: {key}")
        return "M10" if node["worldEpoch"] == "shadow_realm" else "M00"

    pairs = set()
    for key in review["edges"]:
        edge = edges[key]
        a, b = edge["from"], edge["to"]
        tags = set(edge["tags"])
        if (not verified(edge) or edge["requires"] != [] or edge["direction"] not in {"forward", "backtrack"}
                or not {"walk", "cross_checked"} <= tags <= WALK_TAGS
                or (a, b) not in indexed or a == b or layer(a) != layer(b)):
            raise ValueError(f"Unsupported waypoint passage: {key}")
        pairs.add((a, b))
    if (not pairs or len(pairs) != len(review["edges"])
            or {key for pair in pairs for key in pair if key not in graces} != names.keys()):
        raise ValueError("Inconsistent waypoint inventory")
    return {"nodes": names, "edges": sorted(pairs)}


def check_waypoint_conflicts(book: dict):
    # A reference must never stand in for a closed passage, including the reverse of a gated walk.
    # 地点提示不能替代未开放的通路，反向经过封印或地形变化处也须检查。
    restrictions = book["restrictions"]
    pairs = {(a, b) for a, b in book["waypoints"]["edges"]}
    for key, (a, b, *_) in book["routes"].items():
        constrained = key in book["crater"] or key in restrictions["gates"] or key in restrictions["returns"]
        if (a, b) in pairs or (constrained and (b, a) in pairs):
            raise ValueError(f"Waypoint overlaps a registered walk: {key}")
