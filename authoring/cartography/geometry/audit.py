"""Verify a catalog against a frozen source generation and the original scenes.
结合冻结的来源版本和原始场景逐个核对目录里的地点。
"""

import argparse
from collections import Counter
from hashlib import file_digest, sha256
import json
import math
from pathlib import Path

from .landings import load_landings, verify_landing
from .objects import require, scene_index, verify_object
from .placements import calibrations, locate


def atlas_offset(assets, layer):
    # Check the crop of each entire sheet independently of the catalog compiler.
    # 按整张底图的裁切原点独立复核目录中的图钉。
    file, width, height, dx, dy = assets[layer]
    path = file.removeprefix("/assets/maps/")
    display_y = dy
    if layer == "M01":
        require(path == "underworld-readable-atlas/underground-native-runtime.webp"
                and (width, height, dx) == (6400, 6912, -512)
                and dy in (-2048, -1536), "unknown underground atlas")
        display_y = -1536
    if (layer == "M10" and path == "elden-ring-game-snapshot-review/tiles/M10/map-runtime.webp"
            and (width, height, dx, dy) == (5120, 6144, -2816, -2560)):
        display_y = -1792
    return dx, display_y


def atlas_point(assets, layer, pixel):
    _, width, height, _, dy = assets[layer]
    dx, display_y = atlas_offset(assets, layer)
    x, y = pixel
    point = [x + dx, y + display_y]
    require(0 <= point[0] < width and 0 <= point[1] < height, "outside atlas")
    return point, display_y != dy


def verify_site(row, site, objects, transforms, assets, landings, published):
    site_id, mid = row["siteId"], site["map"]
    binding, offset = verify_object(objects, row["sourceId"], site_id, site)
    row.update(binding=binding, distanceFromObjectMeters=round(offset, 6))
    group, layer, pixel, tile, goal = locate(transforms, mid, site["position"])
    error = math.dist(pixel, site["pixel"])
    row.update(group=group, layer=layer, pixel=site["pixel"], pixelError=round(error, 7),
               tile=tile, target=goal)
    require(layer == site["panel"], "wrong atlas layer")
    require(error < 0.001, "wrong uncropped pixel")
    point = site["pixel"]
    route = row["routeId"]
    if route:
        row.update(verify_landing(landings[route], site_id, tile, goal))
    if "caravanPixel" in site or "patrolPixel" in site:
        require(route, "missing mobile encounter route")
        stop = site.get("caravanPixel", site.get("patrolPixel"))
        expected = [point[0] + row["stand"][0] - goal[0], point[1] - row["stand"][2] + goal[2]]
        require(math.dist(expected, stop) < 0.001, "misplaced patrol or caravan")
        point = stop
        row["mobile"] = True
    position, shifted = atlas_point(assets, layer, point)
    row.update(point=position, shifted=shifted)
    if published:
        source, rendered = published
        require(source == row["sourceId"], "wrong catalog source")
        require(rendered["access"]["routeId"] == route, "wrong catalog route")
        require(rendered["position"]["layer"] == layer, "wrong catalog layer")
        require(math.dist(rendered["position"]["point"], position) < 0.00001, "wrong catalog pin")


def locations(raw, walks, catalog, transforms, objects, assets, landings):
    published = {}
    for source in catalog["sources"]:
        for rendered in source["sites"]:
            sid = rendered["siteId"]
            require(sid not in published, f"{sid}: duplicate catalog placement")
            published[sid] = source["sourceId"], rendered
    routes = walks["sites"] | walks["partialSites"]
    seen = set()
    for key, source in raw["sources"].items():
        for sid in source["sites"]:
            require(sid not in seen, f"{sid}: duplicate source placement")
            seen.add(sid)
            site = raw["sites"][sid]
            route = routes.get(sid)
            row = dict(siteId=sid, sourceId=key, name=site["name"], map=site["map"], part=site["part"],
                       items={r["item"]: r["name"] for r in source["rewards"]},
                       routeId=route, published=sid in published)
            try:
                verify_site(row, site, objects, transforms, assets, landings, published.get(sid))
                if sid in published:
                    require(sid not in walks["blocked"] and sid not in walks["spawnReviews"]
                            and sid not in walks["archivedPlacements"], "withheld placement in catalog")
                    require(sid in walks["onSite"] or sid in walks["sites"]
                            or walks["transfer"].get(route) == "recorded", "unconfirmed walk")
            except (KeyError, ValueError, TypeError, IndexError) as exc:
                row["rejected"] = str(exc)
            yield row
    require(seen == set(raw["sites"]) and seen.issuperset(published), "unbound placement")


def audit(args):
    catalog_bytes = args.catalog.read_bytes()
    catalog = json.loads(catalog_bytes)

    def read(name):
        payload = (args.data / (name + ".json")).read_bytes()
        require(sha256(payload).hexdigest() == catalog["inputs"][name], f"{name}: changed input")
        document = json.loads(payload)
        require(document["snapshotId"] == catalog["snapshotId"], f"{name}: mixed generation")
        return document

    guide, raw, walks = map(read, ("player-guide", "player-sources", "walk-index"))
    transforms = calibrations(args.anchors, args.tables)
    objects = scene_index(args.scenes, raw["sites"])
    landings = dict(load_landings(args.data, walks))
    args.out.mkdir(parents=True)
    maps = {s["map"] for s in raw["sites"].values()}
    relevant = {mid: transforms[mid] for mid in sorted(maps) if mid in transforms and mid[:3] not in ("m60", "m61")}
    summary = {
        "snapshotId": catalog["snapshotId"], "catalogSha256": sha256(catalog_bytes).hexdigest(),
        "inputs": catalog["inputs"], "maps": len(maps),
        "routes": len(landings), "sites": 0, "published": 0, "shifted": 0, "mobile": 0, "rejected": 0,
        "groups": Counter(), "layers": Counter(), "bindings": Counter(), "actions": Counter(),
        "maxPixelError": 0, "maxGoalErrorMeters": 0,
    }
    with (args.out / "locations.jsonl").open("x", encoding="utf8", newline="\n") as stream:
        for row in locations(raw, walks, catalog, transforms, objects, guide["assets"], landings):
            stream.write(json.dumps(row, ensure_ascii=False, allow_nan=False, separators=(",", ":")) + "\n")
            summary["sites"] += 1
            for key in ("shifted", "mobile", "published"):
                summary[key] += bool(row.get(key))
            summary["rejected"] += "rejected" in row
            for key in ("group", "layer", "binding", "action"):
                if key in row:
                    summary[key + "s"][row[key]] += 1
            summary["maxPixelError"] = max(summary["maxPixelError"], row.get("pixelError", 0))
            summary["maxGoalErrorMeters"] = max(summary["maxGoalErrorMeters"], row.get("goalErrorMeters", 0))

    def write(name, data):
        text = json.dumps(data, sort_keys=True, ensure_ascii=False, allow_nan=False, indent=2)
        (args.out / f"{name}.json").write_text(text + "\n", encoding="utf8", newline="\n")

    write("transforms", relevant)
    write("routes", {k: r["digest"] for k, r in landings.items()})
    summary["reports"] = {}
    for name in ("locations.jsonl", "transforms.json", "routes.json"):
        with (args.out / name).open("rb") as stream:
            summary["reports"][name] = file_digest(stream, "sha256").hexdigest()
    write("summary", summary)
    print(json.dumps(summary, ensure_ascii=False))
    return int(summary["rejected"] != 0)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("data", "catalog", "anchors", "tables", "out"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--scenes", type=Path, action="append", required=True)
    return audit(parser.parse_args())


if __name__ == "__main__":
    raise SystemExit(main())
