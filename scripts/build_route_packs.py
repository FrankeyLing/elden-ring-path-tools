"""Assemble immutable player resources from a single, frozen walk export.
将一份已经冻结的步行导出装成不可变的玩家资源包。
"""
from __future__ import annotations

import argparse
from collections import defaultdict
from dataclasses import dataclass
import gzip
from hashlib import sha256
import json
from pathlib import Path
from typing import Iterable

from player_delivery import MAP_PREFIX, map_root, map_urls, read_registries, read_walk
from scripts.connection_proofs import check_connection, load_connections
from scripts.editions import TOOL_VERSION
from scripts.featured import describe_pickups, load_featured
from scripts.grace_policy import bind_grace_policies, map_audit
from scripts.map_calibration import route_frames
from scripts.pickup_branches import outlet_evidence
from scripts.pickup_ground import rebind_origins
from scripts.player_projection import player_registries, player_starts, player_trace, project_placements
from scripts.snapshot_reader import (
    active_artifact_path_from_manifest, canonical_bytes, load_active_artifact_manifest, within,
)
from scripts.surveyed_pickups import apply_pickup, project_departure, project_stops, register_pickups
from scripts.walk_restrictions import WalkRestrictions, WalkReview, register_landings
from scripts.waypoints import (WaypointReview, bind_capital_pickups, bind_trails, check_waypoint_conflicts,
                               register_approaches, register_crossings)

DEFAULT_TARGET = 1_048_576
FORMAT = 1


def digest(content: bytes) -> str:
    return sha256(content).hexdigest()


def store(root: Path, content: bytes) -> dict:
    key = digest(content)
    dest = root / "objects" / (key + ".bin")
    if dest.exists():
        if dest.read_bytes() != content:
            raise ValueError(f"Damaged object {key}")
    else:
        dest.write_bytes(content)
    return {"sha256": key, "size": len(content)}


@dataclass(frozen=True)
class Walk:
    origin: str
    key: str
    body: bytes
    original: bytes | None = None


def groups(walks: Iterable[Walk], target: int):
    """Keep a walk intact even if it exceeds the target.
    单条路线即使超过目标大小也须完整成包。
    """
    batch = []
    size = 0
    for walk in walks:
        if batch and (batch[0].origin != walk.origin or size + len(walk.body) > target):
            yield batch
            batch, size = [], 0
        batch.append(walk)
        size += len(walk.body)
    if batch:
        yield batch


def write_routes(root: Path, walks: Iterable[Walk], target: int, resources: dict, *, connections=None) -> dict:
    buckets = defaultdict(dict)
    n = packs = largest = raw = packed = oversize = 0
    for batch in groups(walks, target):
        content = b"".join(w.body for w in batch)
        pack = store(root, gzip.compress(content, compresslevel=6, mtime=0))
        raw += len(content)
        packed += pack["size"]
        largest = max(largest, pack["size"])
        oversize += int(len(content) > target)
        packs += 1
        offset = 0
        for walk in batch:
            bucket = buckets[digest(walk.key.encode())[:2]]
            if walk.key in bucket:
                raise ValueError(f"Duplicate route {walk.key}")
            checksum = digest(walk.body)
            if connections is not None and walk.key in connections:
                source = walk.original or walk.body
                check_connection(connections[walk.key], digest(source), json.loads(source))
            bucket[walk.key] = {
                "origin": walk.origin, "pack": pack, "unpacked": len(content),
                "offset": offset, "size": len(walk.body), "sha256": checksum,
            }
            offset += len(walk.body)
            n += 1
        if packs % 250 == 0:
            print(f"routes={n} packs={packs} raw={raw} compressed={packed}", flush=True)
    for prefix, entries in sorted(buckets.items()):
        resources["routes/" + prefix] = store(root, canonical_bytes(entries))
        if connections is not None:
            # Verify the original above, then bind the same directions to the emitted bytes.
            # 先核对原路，再把同一组通行方向绑定到玩家实际读取的字节。
            selected = {key: {**connections[key], "digest": row["sha256"]}
                        for key, row in entries.items() if key in connections}
            if selected:
                payload = canonical_bytes(selected)
                if len(payload) > 64 * 1024 * 1024:
                    raise ValueError(f"Junction bucket too large: {prefix}")
                resources["connections/" + prefix] = compressed_registry(root, payload)
    return dict(routes=n, packs=packs, originalBytes=raw, compressedBytes=packed,
                largestPack=largest, oversizedWalks=oversize, target=target)


def iter_walks(root: Path, starts: dict, guides: dict, snapshot: str, expected=None, *,
               frames=None, restrictions=None, crossings=None):
    departures = restrictions.departures if restrictions else {}
    if departures.keys() - starts.keys():
        raise ValueError("Missing reviewed pickup departure")
    for key in sorted(starts, key=lambda k: (starts[k], k)):
        origin = starts[key]
        # Read the frozen route under its old grace, then pack the new approach with its true neighbours.
        # 按原赐福核对冻结路线，再按新赐福将同一入口的步道放入同一分包。
        pickup = restrictions.review.pickups.get(key, {}) if restrictions else {}
        source_origin = pickup["priorOrigin"] if "groundApproach" in pickup else origin
        raw = canonical_bytes(crossings[key]) if crossings and key in crossings else read_walk(
            root, key, source_origin, snapshot, guides)
        if expected is not None and key in expected and digest(raw) != expected[key]:
            raise ValueError(f"Audited walk changed: {key}")
        if frames is not None:
            route = json.loads(raw)
            if restrictions is not None:
                if key in restrictions.review.pickups:
                    apply_pickup(route, digest(raw), restrictions.proofs, pickup)
                    if route["origin"] != origin:
                        raise ValueError(f"Unbound pickup origin: {key}")
                    raw = canonical_bytes(route)
                restrictions.collect(route)
            projected = player_trace(route, frames)
            if "outlet" in pickup:
                outlet = pickup["outlet"]
                evidence = outlet_evidence(projected, restrictions.proofs[key], outlet)
                projected["outlet"] = dict(trace=player_trace(outlet["raw"]), evidence=evidence)
            if restrictions is not None and key in restrictions.review.stationary:
                project_stops(projected, digest(raw), restrictions.review.stationary[key])
            if key in departures:
                project_departure(projected, route, departures[key], restrictions.proofs[key])
            yield Walk(origin, key, canonical_bytes(projected), raw)
        else:
            yield Walk(origin, key, raw)


def attach_catalog(source: Path, catalog: Path, pointer: dict) -> tuple[bytes, dict]:
    """Bind the search projection to the exact registers used for staging.
    目录必须来自本次装配所用的同一组登记表。
    """
    raw = catalog.read_bytes()
    doc = json.loads(raw)
    if (doc.get("format") != 1 or doc.get("audience") != "internal"
            or doc.get("snapshotId") != pointer["snapshotId"]
            or doc.get("rulesVersion") != pointer["rulesVersion"]):
        raise ValueError("Incompatible search catalog")
    expected = {stem: digest(within(source, f"data/{stem}.json").read_bytes())
                for stem in ("player-guide", "player-sources", "walk-index")}
    if doc.get("inputs") != expected:
        raise ValueError("Catalog input changed")
    return raw, doc


def compressed_registry(output: Path, raw: bytes) -> dict:
    return {**store(output, gzip.compress(raw, compresslevel=6, mtime=0)), "codec": "gzip",
            "unpacked": len(raw), "contentSha256": digest(raw)}


def attach_terrain(output: Path, source: Path, assets: dict, resources: dict) -> None:
    """Bind the relief to the same sheets and content store as the walks.
    局部地形与步行路线共用地图坐标和内容仓库。
    """
    raw = (source / "index.json").read_bytes()
    index = json.loads(raw)
    if index.get("version") != 1 or index.get("atlas") != {key: list(row[1:3]) for key, row in assets.items()}:
        raise ValueError("Terrain projection differs from this atlas")
    tiles = index.get("tiles")
    if not tiles or len({row["id"] for row in tiles}) != len(tiles):
        raise ValueError("Empty or duplicated terrain entries")
    for tile in tiles:
        key = tile["sha256"]
        if len(key) != 64 or any(c not in "0123456789abcdef" for c in key) or tile["layer"] not in assets:
            raise ValueError("Invalid terrain reference")
        name = "terrain/" + key
        if name not in resources:
            packed = (source / "objects" / (key + ".gz")).read_bytes()
            if digest(packed) != key:
                raise ValueError(f"Terrain digest mismatch: {tile['id']}")
            body = gzip.decompress(packed)
            if not 0 < len(body) <= 64 * 1024 * 1024 or not json.loads(body).get("layers"):
                raise ValueError(f"Invalid relief: {tile['id']}")
            resources[name] = {**store(output, packed), "codec": "gzip",
                               "unpacked": len(body), "contentSha256": digest(body)}
        if resources[name]["size"] != tile["size"]:
            raise ValueError(f"Incorrect terrain size: {tile['id']}")
    resources["terrain/index"] = compressed_registry(output, raw)


def publication_inputs(path: Path, guide: dict, catalog: dict, content: str, *, source_maps: Path):
    """Bind every published layer to the reviewed catalog and the exact image bytes.
    将发布图层逐一绑定到核准的目录和底图文件。
    """
    plan = json.loads(path.read_bytes())
    if (plan.get("schema") != "player-publication@1" or plan.get("snapshotId") != guide["snapshotId"]
            or plan.get("catalog") != content or plan.get("audience") != "public"):
        raise ValueError("Publication does not match the reviewed catalog")
    inventory = plan["items"]
    available = set()
    for source in catalog["sources"]:
        if not source["sites"] and source["taskClaimId"] and source["action"] and source["finish"]:
            available.update(source["items"])
        for site in source["sites"]:
            available.update(site.get("eligibleItems", source["items"]))
    if (not available or sorted(available) != sorted(inventory)
            or sorted(inventory) != sorted(row["id"] for row in catalog["items"])):
        raise ValueError("Every launch item needs an acquisition")
    if plan["maps"].keys() != guide["assets"].keys():
        raise ValueError("Incomplete public map set")
    layers = {}
    for layer, entry in plan["maps"].items():
        url = guide["assets"][layer][0]
        name = url.removeprefix(MAP_PREFIX)
        source = within(source_maps, name).read_bytes()
        if entry["origin"] == "game-map" and entry["file"] == name:
            image = source
        elif entry["origin"] == "original":
            image = within(path.parent, entry["file"]).read_bytes()
            if image == source:
                raise ValueError(f"Game map declared as original: {layer}")
        else:
            raise ValueError(f"Unexpected map source: {layer}")
        if digest(image) != entry["sha256"] or image[:4] != b"RIFF" or image[8:12] != b"WEBP":
            raise ValueError(f"Unverified map: {layer}")
        layers[url] = image
    return layers


def assemble(source: Path, output: Path, target: int, program_version: str, *,
             catalog: Path | None = None, audit: Path | None = None, itineraries: Path | None = None,
             connections: Path | None = None, player_only: bool = False, publication: Path | None = None,
             walk_review: Path | None = None, terrain: Path | None = None):
    source = source.resolve(strict=True)
    output = output.resolve()
    if output == source or output.is_relative_to(source) or target < 1 or not program_version.strip():
        raise ValueError("Use a separate empty destination, a positive target and a program version")
    if publication and not player_only:
        raise ValueError("Only player resources can be published")
    if walk_review and (publication or not player_only):
        raise ValueError("--walk-review is only for player builds without --publication")
    if publication:
        publication = publication.resolve(strict=True)
        walk_review = within(publication.parent, "walk-review.json")
    if player_only and not walk_review:
        raise ValueError("Player builds require --walk-review or --publication")
    if player_only and (itineraries is None or connections is None):
        raise ValueError("Player builds require itineraries and junction proofs")
    if itineraries is not None and audit is None:
        raise ValueError("Featured itineraries need a map audit")
    if connections is not None and audit is None:
        raise ValueError("Junctions need a map audit")
    if audit is not None and catalog is None:
        raise ValueError("Map audit needs a catalog")
    pointer = load_active_artifact_manifest(source)
    if not pointer:
        raise FileNotFoundError("Missing input generation")
    review = WalkReview.read(walk_review, pointer["snapshotId"]) if walk_review else None
    for name in pointer["files"]:
        active_artifact_path_from_manifest(source, pointer, name)
    registries, starts = read_registries(source, pointer)
    found = {p.stem.removeprefix("route-") for p in (source / "data").glob("route-*.json")}
    if starts.keys() != found:
        raise ValueError(f"Unmatched walk files: {sorted(starts.keys() ^ found)[:10]}")
    paths = WaypointReview()
    if audit is not None:
        folder = walk_review.resolve().parent if walk_review else None
        paths = bind_grace_policies(source, pointer, registries, folder)
    output.mkdir(parents=True, exist_ok=True)
    if any(output.iterdir()):
        raise FileExistsError(output)
    (output / "objects").mkdir()
    resources = {}
    guide = registries["player-guide"]
    expected = None
    if catalog is not None:
        raw, directory = attach_catalog(source, catalog, pointer)
    evidence = {}
    if audit is not None:
        evidence["mapAudit"] = map_audit(audit, pointer["snapshotId"], digest(raw),
                                         catalog=catalog)
    if itineraries is not None:
        def read_route(key, origin):
            return read_walk(source, key, origin, pointer["snapshotId"], guide["guides"])

        featured, stamp, expected = load_featured(
            itineraries, audit, evidence["mapAudit"], registries, directory, read_route,
        )
        evidence["itineraryAudit"] = stamp
    proofs = None
    if connections is not None:
        proofs, evidence["connectionAudit"] = load_connections(connections, source, registries, evidence["mapAudit"])
    # Authenticate the frozen directory and images before projecting any player coordinates.
    # 先核对冻结目录与底图原件，再换算玩家看到的位置。
    urls = map_urls(source)
    images = map_root(source)
    if publication:
        layers = publication_inputs(publication, guide, directory, digest(raw), source_maps=images)
        if layers.keys() != urls:
            raise ValueError("Published map paths do not match the active guide")
    else:
        layers = {url: within(images, url.removeprefix(MAP_PREFIX)).read_bytes() for url in urls}
    frames = None
    crossings = {}
    if itineraries is not None:
        if player_only:
            describe_pickups(paths.pickups, directory, featured)
        resources["featured"] = compressed_registry(output, canonical_bytes(featured))
    if player_only:
        if paths.placements is not None:
            project_placements(registries, directory, paths.placements, layers, paths.crossings)
        frames = route_frames(registries["player-sources"]["sites"].values())
        crossings = register_crossings(paths.crossings, registries, proofs, frames)
        register_pickups(review.pickups, directory, featured, stationary=review.stationary)
        register_landings(review, directory, proofs)
        rebind_origins(review.pickups, starts, registries["grace-walks"]["routes"], registries["walk-index"]["notices"])
        starts.update({key: trace["origin"] for key, trace in crossings.items()})
        fragments = register_approaches(paths.approaches, registries, proofs, frames, pickups=review.pickups)
        if starts.keys() & fragments.keys():
            raise ValueError("Approach shadows an existing route")
        bind_capital_pickups(registries, directory)
        starts = player_starts(registries, directory, starts, proofs)
        crossings.update(fragments)
        starts.update({key: trace["origin"] for key, trace in fragments.items()})
        registries = player_registries(registries, directory, featured)
        evidence["projection"] = "player"
    if publication:
        visible = {k: v for k, v in directory.items() if k not in ("inputs", "evidence")}
        raw = canonical_bytes({**visible, "audience": "public"})
    elif paths.placements is not None or paths.pickups or (review and (review.pickups or review.stationary)):
        raw = canonical_bytes(directory)
    if catalog is not None:
        resources["catalog"] = compressed_registry(output, raw)
    for url in sorted(urls):
        name = url.removeprefix(MAP_PREFIX)
        resources["maps/" + name] = store(output, layers[url])
    if terrain is not None:
        attach_terrain(output, terrain, guide["assets"], resources)
    # Collect conditions from the same stream that writes the selected player routes.
    # 装包时逐条提取入选路线的条件，写完路线后再保存登记表。
    restrictions = WalkRestrictions(registries, proofs, review, crossings=paths.crossings) if review else None
    walks = iter_walks(source, starts, guide["guides"], pointer["snapshotId"], expected,
                       frames=frames, restrictions=restrictions, crossings=crossings)
    stats = write_routes(output, walks, target, resources, connections=proofs)
    if restrictions is not None:
        book = registries["grace-walks"]
        book["restrictions"] = restrictions.export(catalog=directory)
        bind_trails(book, starts, proofs, guide["graces"])
        check_waypoint_conflicts(book)
    encode = compressed_registry if player_only else store
    for stem, registry in registries.items():
        registry.pop("activationSequence", None)
        resources[stem] = encode(output, canonical_bytes(registry))
    if pointer != load_active_artifact_manifest(source):
        raise RuntimeError("Input generation changed during assembly")
    manifest = canonical_bytes({
        "formatVersion": FORMAT, "minReaderVersion": FORMAT, "audience": "public" if publication else "internal",
        "snapshotId": pointer["snapshotId"], "rulesVersion": pointer["rulesVersion"],
        "programVersion": program_version, "toolVersion": TOOL_VERSION,
        "resources": resources, "statistics": stats, **evidence,
    })
    (output / "manifest.json").write_bytes(manifest)
    return {**stats, "manifest": digest(manifest), "manifestBytes": len(manifest),
            "resourceBytes": sum(entry["size"] for entry in resources.values())}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--target", type=int, default=DEFAULT_TARGET)
    parser.add_argument("--program-version", required=True)
    parser.add_argument("--catalog", type=Path)
    parser.add_argument("--audit", type=Path)
    parser.add_argument("--itineraries", type=Path)
    parser.add_argument("--connections", type=Path)
    parser.add_argument("--player-only", action="store_true", help="Exclude audit data from player resources")
    parser.add_argument("--publication", type=Path, help="Reviewed public item list and map bindings")
    parser.add_argument("--walk-review", type=Path, help="Private walk review for internal player builds")
    parser.add_argument("--terrain", type=Path, help="Calibrated terrain directory with index.json and objects/")
    args = parser.parse_args()
    print(json.dumps(assemble(args.root, args.output, args.target, args.program_version,
                              catalog=args.catalog, audit=args.audit, itineraries=args.itineraries,
                              connections=args.connections, player_only=args.player_only,
                              publication=args.publication, walk_review=args.walk_review, terrain=args.terrain), sort_keys=True))


if __name__ == "__main__":
    main()
