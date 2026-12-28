"""Project verified terrain objects onto the same sheets as walking directions.
按步行路线使用的坐标系将已核验的地形对象定位到底图。
"""
from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor, as_completed
from hashlib import sha256
import math
from pathlib import Path
import re

import orjson

from scripts.map_calibration import route_frame, route_frames, xyz
from .audit import atlas_offset, atlas_point
from .placements import locate
from .terrain import BAND_HEIGHT, CONTOUR_INTERVAL, render


def _round(values):
    return [round(x, 6) for x in values]


def tile_entry(row, artifact, assets, frames):
    key = row["tile"]
    frame = route_frame(frames, key)
    layer = frame["layer"]
    dx, dy = atlas_offset(assets, layer)
    ox, oy = frame["point"]
    # The object origin is a corner of its mesh, not the centre of the atlas grid cell.
    # 对象原点取自网格边界，不能用底图格子的中心代替。
    x, y = ox + dx, oy + dy
    u, _, v = artifact["origin"]
    x0, h0, z0 = artifact["low"]
    x1, h1, z1 = artifact["high"]
    bounds = [x + x0, y - z1, x + x1, y - z0]
    kind = "outside" if key.startswith(("m60_", "m61_")) else "below" if key.startswith("m12_") else "scene"
    alternate = kind == "outside" and key.endswith("_10")
    group = f"{kind}-{layer}" + ("-alternate" if alternate else "")
    if (key != artifact["id"] or row["group"] != group
            or not all(math.isclose(a, b, abs_tol=1e-6, rel_tol=0)
                       for a, b in zip(bounds + [h0, h1], row["bounds"] + row["height"], strict=True))):
        raise ValueError(f"Terrain calibration mismatch: {key}, {bounds}, {row['bounds']}")
    return dict(id=key, layer=layer, kind=kind, variant="alternate" if alternate else "base",
                frame=_round([x, y]), point=_round([x + u, y - v]),
                bounds=_round(bounds), height=_round([h0, h1]),
                sha256=artifact["sha256"], size=artifact["size"])


def catalog(rows, artifacts, expected, assets, frames):
    tiles = []
    if not rows or rows.keys() != artifacts.keys() or rows.keys() != expected.keys():
        raise ValueError("Incomplete terrain inventory")
    for key in sorted(rows):
        obj, reference = artifacts[key], expected[key]
        if obj["sha256"] != reference["hashAll"] or obj["size"] != reference["both"]:
            raise ValueError(f"Unverified object: {key}")
        tiles.append(tile_entry(rows[key], obj, assets, frames))
    atlas = {layer: assets[layer][1:3] for layer in sorted({r["layer"] for r in tiles})}
    return dict(version=1, interval=BAND_HEIGHT, contours=CONTOUR_INTERVAL, atlas=atlas, tiles=tiles)


def grace_frames(tiles, guide, placements, entities):
    """Check entity identity, reviewed position and terrain frame before exposing a grace.
    核对实体身份、已审地点和地形坐标系后才登记赐福。
    """
    def read(name):
        return orjson.loads((entities / name).read_bytes())

    def add(key, row):
        if key in by_key:
            raise ValueError(f"Duplicate grace identity: {key}")
        by_key[key] = row

    by_key = {}
    for record in read("v1/entities/formal-map-anchor-index.json")["records"]:
        if record["bindingStatus"] == "exact" and record["formalNodeId"] in guide["graces"]:
            add(record["formalNodeId"], record["gameWorld"])
    for key, record in read("walk-divine-graces.json").items():
        if record["bindingStatus"] == "exact":
            add(key, record["gameWorld"])
    local = read("v1/entities/local-grace-positions.json")["records"]
    for key, row in placements["placements"].items():
        match, = (r for r in local if (r["map_id"], r["entity_id"]) == (row["map"], row["entity"]))
        add(key, dict(mapId=row["map"], entityId=row["entity"], position=match["position"]))
    updates = placements["placements"] | placements["corrections"]
    pins = {key: v[3] for key, v in guide["graces"].items() if v[3]}
    for key, row in updates.items():
        obj = by_key[key]
        if (obj["mapId"], obj["entityId"]) != (row["map"], row["entity"]) or pins.get(key) != row.get("prior"):
            raise ValueError(f"Unverified correction: {key}")
        pins[key] = row["point"]
    if by_key.keys() != pins.keys() or pins.keys() & placements["aliases"].keys():
        raise ValueError("Unexpected grace coverage")
    lookup = {row["id"]: row for row in tiles}
    result = {}
    for key, row in sorted(by_key.items()):
        tile = row["mapId"]
        point = xyz(row["position"])
        if point is None or not all(math.isfinite(x) for x in point):
            raise ValueError(f"Invalid grace coordinates: {key}")
        if tile.startswith(("m60_", "m61_")):
            # A grace can be recorded in a 1,024-metre parent block. Match its actual walking tile.
            # 赐福可能登记在边长 1024 米的大区块中，按实际位置查找对应的步行地块。
            _, _, _, tile, point = locate({}, tile, point)
        if tile not in lookup:
            continue
        entry = lookup[tile]
        x, height, z = point
        fx, fy = entry["frame"]
        layer, u, v = pins[key]
        pixel, _ = atlas_point(guide["assets"], layer, (u, v))
        if (layer != entry["layer"] or math.dist(pixel, [fx + x, fy - z]) > .1
                or not entry["height"][0] - .1 <= height <= entry["height"][1] + .1):
            raise ValueError(f"Grace outside its terrain frame: {key}")
        result[key] = [tile, round(height, 3)]
    return result


def _read(path):
    return orjson.loads(path.read_bytes())


def _inventory(survey, physical):
    rows = {}
    for record in _read(survey / "calibration.json"):
        if record["visible"]:
            key = record["tile"]
            if not re.fullmatch(r"m[0-9]{2}(?:_[0-9]{2}){3}", key) or key in rows:
                raise ValueError(f"Invalid or duplicate tile: {key}")
            rows[key] = record
    expected = _read(survey / "all-results.json")
    inventory = _read(physical / "full.json")
    if not rows or rows.keys() != expected.keys():
        raise ValueError("Survey and visible tiles disagree")
    for key, row in rows.items():
        source = inventory[key]
        ref = expected[key]
        if (source["mid"] != key or ref["tile"] != key or source["count"] != row["faces"]
                or row["faces"] != ref["faces"] or not re.fullmatch("[0-9a-f]{64}", source["digest"])
                or not re.fullmatch("[0-9a-f]{64}", ref["hashAll"])):
            raise ValueError(f"Unaudited terrain mesh: {key}")
    return rows, expected, inventory


def with_passages(index: dict, review: dict) -> dict:
    """Bind reviewed preview points to their actual sheets without changing the walk graph.
    把预览点登记到实际地块，不改动步行路网。
    """
    tiles = {t["id"]: t for t in index["tiles"]}
    rooms = {k for k, t in tiles.items() if t["kind"] != "outside"}
    if not (isinstance(review, dict) and set(review) == {"names", "links"}
            and isinstance(review["links"], list) and isinstance(review["names"], dict)
            and set(review["names"]) == rooms):
        raise ValueError("Missing or unknown room")
    if any(not isinstance(s, str) or not s.strip() for s in review["names"].values()):
        raise ValueError("Empty room name")
    seen = set()
    for kind, start, end in review["links"]:
        if kind not in {"loading", "map_edge", "portal", "waygate", "event_lift", "paired_lift",
                        "coffin", "stone_steps", "encounter_gate"}:
            raise ValueError("Unknown map passage")
        pair = frozenset((tuple(start), tuple(end)))
        if start[0] == end[0] or pair in seen:
            raise ValueError("Duplicate map passage")
        seen.add(pair)
        for key, x, y, h in (start, end):
            tile = tiles.get(key)
            if not tile or not all(type(v) in (int, float) and math.isfinite(v) for v in (x, y, h)):
                raise ValueError("Invalid passage position")
            left, top, right, bottom = tile["bounds"]
            low, high = tile["height"]
            if not (left - .1 <= x <= right + .1 and top - .1 <= y <= bottom + .1 and low - .1 <= h <= high + .1):
                raise ValueError(f"Passage outside terrain: {key}")
    return {**index, "passages": review}


def build(*, physical: Path, survey: Path, runtime: Path, data: Path, waypoints: Path,
          output: Path, workers: int, passages: Path | None = None):
    if workers < 1:
        raise ValueError("At least one worker is required")
    rows, expected, inventory = _inventory(survey, physical)
    guide = _read(runtime / "player-guide.json")
    frames = route_frames(_read(runtime / "player-sources.json")["sites"].values())
    placements = _read(waypoints)["placements"]
    if (placements["snapshotId"] != guide["snapshotId"] or placements["rulesVersion"] != guide["rulesVersion"]):
        raise ValueError("Terrain and grace snapshots disagree")
    for key in rows:
        route_frame(frames, key)

    # Only the parent writes objects. Equal variants still undergo independent geometry checks.
    # 仅由主进程写入文件。内容相同的场景变体也逐一核验。
    output.mkdir(parents=True, exist_ok=False)
    folder = output / "objects"
    folder.mkdir()
    artifacts, hashes = {}, set()
    order = sorted(rows, key=lambda key: -rows[key]["faces"])
    with ProcessPoolExecutor(max_workers=workers) as executor:
        jobs = [executor.submit(render, physical / "cache" / (key + ".npz"),
                                expected[key], inventory[key]["digest"]) for key in order]
        try:
            for job in as_completed(jobs):
                obj, payload = job.result()
                digest = obj["sha256"]
                if digest not in hashes:
                    target = folder / (digest + ".gz")
                    with target.open("xb") as stream:
                        stream.write(payload)
                    if sha256(target.read_bytes()).hexdigest() != digest:
                        raise ValueError(f"Corrupt terrain object: {digest}")
                    hashes.add(digest)
                artifacts[obj["id"]] = obj
                if len(artifacts) % 50 == 0:
                    print(f"{len(artifacts)}/{len(rows)}", flush=True)
        except BaseException:
            for job in jobs:
                job.cancel()
            raise

    index = catalog(rows, artifacts, expected, guide["assets"], frames)
    index["graces"] = grace_frames(index["tiles"], guide, placements, data)
    if passages is not None:
        index = with_passages(index, _read(passages))
    encoded = orjson.dumps(index)
    (output / "index.json").write_bytes(encoded)
    return dict(tiles=len(rows), objects=len(hashes), graces=len(index["graces"]),
                indexBytes=len(encoded), sha256=sha256(encoded).hexdigest())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for field in ("physical", "survey", "runtime", "data", "waypoints", "output"):
        parser.add_argument("--" + field, type=Path, required=True)
    parser.add_argument("--passages", type=Path, help="Reviewed local map transitions")
    parser.add_argument("--workers", type=int, required=True)
    print(orjson.dumps(build(**vars(parser.parse_args()))).decode())


if __name__ == "__main__":
    main()
