"""Join registered historical picks to an audited location, without coordinate search.
通过已登记的地点编号接续旧精选路线，禁止按坐标猜测目标。
"""

from collections import Counter
from hashlib import sha256
from itertools import pairwise
import json
import math
import re

from cartography.geometry.objects import require

from .actions import describe, landmarks
from .returning import return_route
from .terrain import read_faces, verify_corridor, world


def _read(path, expected):
    data = path.read_bytes()
    require(sha256(data).hexdigest() == expected, f"{path.name}: changed input")
    return data


def _inputs(data, audit, registry):
    summary = json.loads((audit / "summary.json").read_bytes())
    require(summary["rejected"] == 0 and summary["snapshotId"] == registry["snapshotId"],
            "unverified location generation")
    reports = summary["reports"]
    locations = _read(audit / "locations.jsonl", reports["locations.jsonl"])
    targets = {s["siteId"] for s in registry["scenes"].values()}
    verified = {row["siteId"]: row for row in map(json.loads, locations.splitlines())
                if row["siteId"] in targets and row["published"]}
    require(targets == set(verified), "missing or withheld location")
    routes = json.loads(_read(audit / "routes.json", reports["routes.json"]))
    for key, value in summary["inputs"].items():
        require(registry["inputs"][key] == value, f"{key}: mismatched location inputs")

    def read(stem):
        doc = json.loads(_read(data / (stem + ".json"), registry["inputs"][stem]))
        require(doc["snapshotId"] == summary["snapshotId"], f"{stem}: wrong generation")
        return doc

    guide = read("player-guide")
    trails = read("player-trails")
    catalog = read("player-sources")
    entries = guide["guides"] | trails["items"]
    require(len(entries) == len(guide["guides"]) + len(trails["items"])
            and entries.keys() == registry["scenes"].keys(), "legacy pick missing or duplicated")
    return guide, entries, catalog["sources"], verified, routes


def _route(data, key, digest, version):
    require(re.fullmatch("[a-z0-9-]+", key), "invalid route key")
    record = json.loads(_read(data / f"route-{key}.json", digest))
    require(record["id"] == key and record["version"] == version, f"{key}: stale route")
    return record


def _check_source(key, entry, scene, source, location, old, current):
    require(key in source["guideKeys"] and location["siteId"] in source["sites"], "wrong pickup site")
    require(location["sourceId"] == scene["sourceId"] and location["routeId"] == current["id"],
            "changed acquisition")
    require(entry["entity"] == scene["entity"] and scene["members"] == list(entry["members"])
            and set(entry["members"]) <= {r["item"] for r in source["rewards"]}, "wrong reward or order")
    require(entry["origin"] == scene["origin"] and current["origin"] == scene["newOrigin"], "wrong origin")
    first, last = old["parts"][0]["points"][0], old["parts"][-1]["points"][-1]
    start, finish = first, last
    if "receipt" in entry:
        evidence = entry["receipt"]
        require(evidence["map"] == location["map"] and evidence["part"] == location["part"],
                "wrong legacy object")
        require(all(old[k] == entry[k] for k in ("entity", "origin", "relation", "endpoint")),
                "wrong legacy acquisition")
        start, finish = evidence["start"], evidence["end"]
        require(math.dist(start, first) <= 0.55 and math.dist(finish, last) <= 1.28, "wrong legacy landing")
        require(evidence["joins"] == sum(len(p["joins"]) for p in old["parts"]), "changed joins")
    else:
        require("original" in scene, "missing hand-authored scene")
        expected = [dict(depart=g["end"], arrive=g["start"]) for g in current["receipt"].get("gaps", [])]
        require(scene["via"] == expected, "missing compulsory transfer")
        require(scene["return"] == bool(old["returnParts"]), "lost return")
    require(math.dist(world(location["map"], finish), location["target"]) < 0.001, "legacy target moved")
    if current["origin"] == entry["origin"]:
        require(math.dist(world(location["map"], start), current["receipt"]["start"]) < 0.001,
                "legacy origin moved")


def _guide(entry, scene, route, proof):
    result = dict(route["guide"])
    old = scene.get("original") or entry["guide"]
    for field in ("name", "place", "mark", "kind", "alias", "summary", "source", "gate", "method"):
        if field in old:
            result[field] = old[field]
    if "summary" in scene:
        result["summary"] = scene["summary"]
    result["labels"] = result["labels"].copy()
    for stop in scene.get("landmarks", []):
        indices = [i for i, mark in enumerate(proof["landmarks"])
                   if mark["at"] == stop["at"] and mark["point"] == stop["point"]]
        require(len(indices) == 1, f"{route['id']}: landmark moved")
        result["labels"][indices[0]] = stop["label"]
    return result


def _difference(old, current, entry):
    def line_length(route):
        return sum(math.dist(p, q) for segment in route["parts"] for p, q in pairwise(segment["points"]))

    prior = entry.get("guide", {}).get("length")
    current_length = current["guide"]["length"]
    if entry["origin"] != current["origin"]:
        reason = "origin"
    elif prior == current_length:
        reason = "sameDistance"
    elif len(current["parts"]) > 1:
        reason = "transfers"
    elif old["parts"][0]["faces"] == current["parts"][0]["faces"]:
        reason = "sameFaces"
    elif "interaction" in current["receipt"]:
        reason = "interaction"
    else:
        reason = "differentFaces"
    return dict(reason=reason, oldMeters=prior, meters=current_length,
                differenceMeters=current_length - prior if prior is not None else None,
                oldFloorMeters=round(line_length(old), 3), floorMeters=round(line_length(current), 3),
                oldTurnCount=sum(len(p["points"]) - 2 for p in old["parts"]),
                turnCount=sum(len(p["points"]) - 2 for p in current["parts"]))


def compile_picks(data, audit, terrain, registry):
    guide, entries, sources, locations, routes = _inputs(data, audit, registry)
    version = registry["snapshotId"]
    historical, selected = {}, {}
    for key, scene in registry["scenes"].items():
        rid = scene["routeId"]
        historical[key] = _route(data, key, scene["legacySha256"], version)
        selected[key] = _route(data, rid, routes[rid], version)
    faces = read_faces(terrain, [*historical.values(), *selected.values()])
    migrations, records, counts = [], {}, Counter()
    for key, scene in registry["scenes"].items():
        entry, old, route = entries[key], historical[key], selected[key]
        site, source = scene["siteId"], scene["sourceId"]
        location = locations[site]
        _check_source(key, entry, scene, sources[source], location, old, route)
        require(route["origin"] in guide["graces"], "unknown starting grace")
        retired = []
        for part in old["parts"] + old["returnParts"]:
            retired.extend(verify_corridor(faces, part, route=None, archived=True))
        for part in route["parts"]:
            verify_corridor(faces, part, route=route)
        proof = describe(route, site, location["layer"])
        card = _guide(entry, scene, route, proof)
        legacy = scene.get("original") or entry["guide"]
        previous = landmarks(site, old["parts"] + old["returnParts"], legacy)
        journey = {k: entry[k] for k in ("entity", "members", "endpoint", "node", "relation")}
        journey.update(origin=route["origin"], point=[location["layer"], *location["pixel"]],
                       sourceId=source, siteId=site, routeId=route["id"], guide=card)
        back = None
        if scene.get("return"):
            back = return_route(faces, route, old)
            for part in back["parts"]:
                verify_corridor(faces, part, route=None)
            journey["return"] = [part["points"] for part in back["parts"]]
        delta = _difference(old, route, entry)
        cohort = "custom" if "original" in scene else "indexed"
        counts[cohort + "." + delta["reason"]] += 1
        records[key] = journey
        migrations.append(dict(
            legacyId=key, sourceId=source, routeId=route["id"], **proof, **delta,
            entity=scene["entity"], memberOrder=scene["members"], oldOrigin=scene["origin"],
            landing=location["landing"], stand=location["stand"], retiredSeams=retired,
            gate=card.get("gate"), requirements=sources[source]["requirements"],
            oldDigest=scene["legacySha256"], digest=routes[route["id"]],
            legacyLandmarks=previous, oldLabels=legacy["labels"], labels=card["labels"],
            oldLevels=legacy["levels"], levels=card["levels"],
            independentlyRoutedReturn=back is not None, returnEvidence=back,
        ))
    return {"snapshotId": version, "rulesVersion": guide["rulesVersion"],
            "activationSequence": guide["activationSequence"], "guides": records}, migrations, counts
