"""Inspect map evidence, events and gaps in an offline data directory.
离线核对地图、事件与断路证据。
"""

import argparse
import json
import re
import sys
import zlib
from pathlib import Path

from scripts.snapshot_reader import active_artifact_path_from_manifest, load_active_artifact_manifest
from .diagnostics import catalog, maps, topology


# Restrict file lookup to known projections, including for programmatic callers.
# 命令行和程序调用都只能查询已登记的资料。
INDICES = {
    "abstract-native-topology": "entities/abstract-native-topology.json",
    "abstract-topology-candidates": "entities/abstract-topology-candidates.json",
    "acquisition-topology-bridge": "entities/acquisition-topology-bridge.json",
    "catalog/route-assessments": "entities/er-guide-route-assessments.json",
    "catalog/route-legs": "entities/er-guide-route-legs.json",
    "catalog/route-target-groups": "entities/er-guide-route-target-groups.json",
    "local-abstract-topology": "entities/local-abstract-entity-topology.json",
    "local-abstract-topology-graph": "entities/local-abstract-topology-graph.json",
    "local-emevd/condition-group-semantics": "entities/local-emevd-condition-group-semantics.json",
    "local-emevd/guard-atoms": "entities/local-emevd-guard-atoms.json",
    "local-emevd/guard-expressions": "entities/local-emevd-guard-expressions.json",
    "local-emevd/guard-traces": "entities/local-emevd-guard-traces.json",
    "local-emevd/index": "entities/local-emevd-semantic-index.json",
    "local-emevd/objact-param": "entities/local-objact-param-index.json",
    "local-emevd/warp-candidates": "entities/local-emevd-warp-candidates.json",
    "local-fmg/index": "entities/local-fmg-semantic-index.json",
    "local-map-coverage/classification": "entities/local-map-coverage-classification.json",
    "local-msbe-native-endpoint-bindings": "entities/local-msbe-native-endpoint-bindings.json",
    "local-msbe/index": "entities/local-msbe-map-index.json",
    "local-native-msbe-model-bindings": "entities/local-native-msbe-model-bindings.json",
    "local-native-topology-evidence-chain": "entities/local-native-topology-evidence-chain.json",
    "local-native-topology-graph": "entities/local-native-topology-graph.json",
    "local-nva/boundary-pairs": "entities/local-nva-boundary-pair-index.json",
    "local-nva/connectivity": "entities/local-nva-connectivity-candidates.json",
    "local-nva/coverage": "entities/local-nva-coverage-audit.json",
    "local-nva/index": "entities/local-nva-navmesh-index.json",
    "local-nvmhktbnd/hkx2-geometry": "entities/local-nvmhktbnd-hkx2-geometry-index.json",
    "local-nvmhktbnd/index": "entities/local-nvmhktbnd-index.json",
    "local-topology": "entities/local-explicit-topology.json",
    "local-transition-audit": "entities/local-transition-audit.json",
    "local-transition-audit/guarded-candidates": "entities/local-guarded-transition-candidates.json",
    "online-index": "source-snapshots/mapforgoblins-online-index-20260818.json",
    "online-map-keys": "source-snapshots/mapforgoblins-map-key-index-20260818.json",
}

MAP_VIEWS = {
    name + "/map": name
    for name in (*maps.INDICES, *maps.BINDINGS, *maps.PROJECTIONS)
}
TOPICS = sorted({
    *INDICES, *MAP_VIEWS, *catalog.QUERIES,
    "local-msbe/map", "local-emevd/map", "local-msbe/layers",
    "acquisition-topology-bridge/map", "acquisition-topology-bridge/relation",
    "abstract-topology-candidates/path", "abstract-topology-route", "abstract-topology-route-maps",
})
BRIDGE = "entities/acquisition-topology-bridge.json"
GRAPH = "entities/abstract-topology-route-graph.json"
MAP_ID = re.compile(r"m[0-9]+_[0-9]+_[0-9]+_[0-9]+", re.IGNORECASE)


def _map_id(value, *, events=False):
    if not (value and MAP_ID.fullmatch(value) or events and value in {"common", "common_func"}):
        raise ValueError(f"Invalid map identifier: {value!r}")
    return value


class Evidence:
    def __init__(self, root: Path, snapshots: Path | None = None):
        self.root = root.resolve(strict=True)
        self.data = self.root / "data/v1"
        self.snapshots = snapshots
        # Capture once so graph and bridge reads cannot cross a generation change.
        # 一次固定活动清单，防止连通图和获取关系来自不同版本。
        self.manifest = load_active_artifact_manifest(self.root)

    def _read(self, relative):
        path = self.data / relative
        if relative in {GRAPH, BRIDGE}:
            path = active_artifact_path_from_manifest(self.root, self.manifest, 'data/v1/' + relative)
        return json.loads(path.read_bytes())

    def _snapshot(self, topic, map_id):
        if not self.snapshots:
            raise ValueError("Raw map and event records require --snapshots")
        events = topic == "local-emevd/map"
        key = _map_id(map_id, events=events)
        folder = "parsed-emevd-semantic/references" if events else "parsed-mapstudio-all-extra2/maps"
        return json.loads((self.snapshots / "extracted" / folder / (key + ".json")).read_bytes())

    def query(self, topic, **options):
        if topic not in TOPICS:
            raise ValueError(f"Unknown evidence topic: {topic}")
        if "limit" in options:
            maximum = 50000 if topic == "catalog/coordinate-map" else 1000
            if not 1 <= options["limit"] <= maximum:
                raise ValueError(f"limit must be between 1 and {maximum}")
        if topic in catalog.QUERIES:
            if topic == "catalog/coordinate-map":
                _map_id(options.get("map_id"))
            return catalog.QUERIES[topic](self.data, **options)
        if topic in {"abstract-topology-candidates/path", "abstract-topology-route"}:
            source = _map_id(options.pop("from_map_id", None))
            target = _map_id(options.pop("to_map_id", None))
            if not 1 <= options.get("max_hops", 2000) <= 5000 or not 1 <= options.get("max_nodes", 10000) <= 50000:
                raise ValueError("Search budget outside supported range")
            candidate = topic == "abstract-topology-candidates/path"
            data = self._read(INDICES["abstract-topology-candidates"] if candidate else GRAPH)
            return topology.trace(data, source, target, candidate=candidate, **options)
        if topic == "acquisition-topology-bridge/relation":
            if not options.get("relation_id") or options.keys() - {"relation_id", "limit"}:
                raise ValueError("Expected a relation identifier and optional limit")
            return topology.bridge(self._read(BRIDGE), **options)
        if topic == "acquisition-topology-bridge/map":
            _map_id(options.get("map_id"))
            return topology.bridge(self._read(BRIDGE), **options)

        map_id = options.pop("map_id", None)
        if options or map_id is not None and topic in {*INDICES, "abstract-topology-route-maps"}:
            raise ValueError(f"Unexpected options for {topic}")
        if topic in INDICES:
            return self._read(INDICES[topic])
        if topic == "abstract-topology-route-maps":
            return topology.map_index(self._read(GRAPH))
        if topic in {"local-msbe/map", "local-emevd/map"}:
            return self._snapshot(topic, map_id)
        if topic == "local-msbe/layers":
            if map_id is not None:
                _map_id(map_id)
            return maps.layers(self._read("entities/local-msbe-layer-index.json"), map_id)
        name = MAP_VIEWS[topic]
        index = name if name in INDICES else name + "/index"
        _map_id(map_id)
        return maps.project(self._read(INDICES[index]), map_id, name)


def main():
    parser = argparse.ArgumentParser(description=__doc__, argument_default=argparse.SUPPRESS)
    parser.add_argument("--root", type=Path, required=True, help="Directory containing data/v1 and any active manifest")
    parser.add_argument("--snapshots", type=Path, help="Directory containing extracted map and event inputs")
    parser.add_argument("topic", choices=TOPICS)
    for name in ("map-id", "from-map-id", "to-map-id", "relation-id", "method", "q", "category",
                 "formal-id", "coverage", "kind", "source", "snapshot"):
        parser.add_argument("--" + name)
    for name in ("limit", "max-hops", "max-nodes"):
        parser.add_argument("--" + name, type=int)
    parser.add_argument("--include-dummy", action="store_true")
    args = vars(parser.parse_args())
    try:
        evidence = Evidence(args.pop("root"), args.pop("snapshots", None))
        result = evidence.query(args.pop("topic"), **args)
    except (OSError, ValueError, TypeError, KeyError, IndexError, zlib.error) as error:
        parser.error(str(error))
    json.dump(result, sys.stdout, ensure_ascii=False, separators=(",", ":"))
    print()


if __name__ == "__main__":
    main()
