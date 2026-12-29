"""Admit verified historical choices without copying a second set of walk instructions.
核对旧精选与当前地点的对应关系，步行指引只从正式路线读取。
"""

from hashlib import sha256
import json
from pathlib import Path

from scripts.snapshot_reader import within


def _check(value, reason):
    if not value:
        raise ValueError(f"Featured route: {reason}")


def _verified(folder, name, digest):
    raw = within(folder, name).read_bytes()
    _check(sha256(raw).hexdigest() == digest, f"modified {name}")
    return raw


def _migrations(folder, snapshot):
    raw = within(folder, "summary.json").read_bytes()
    summary = json.loads(raw)
    _check(summary["snapshotId"] == snapshot, "wrong migration version")
    files = summary["files"]
    featured = json.loads(_verified(folder, "featured.json", files["featured.json"]))
    ledger = _verified(folder, "migrations.jsonl", files["migrations.jsonl"])
    changes = {}
    for line in ledger.splitlines():
        row = json.loads(line)
        key = row["legacyId"]
        _check(key not in changes, f"duplicate migration {key}")
        changes[key] = row
    return featured, changes, sha256(raw).hexdigest()


def _placements(folder, audit_digest, selected):
    report = json.loads(_verified(folder, "summary.json", audit_digest))
    files = report["reports"]
    raw = _verified(folder, "locations.jsonl", files["locations.jsonl"])
    locations = {}
    for line in raw.splitlines():
        record = json.loads(line)
        site = record["siteId"]
        if site in selected:
            _check(site not in locations and record["published"] is True and "rejected" not in record,
                   f"unavailable or duplicate location {site}")
            locations[site] = record
    _check(locations.keys() == selected, "unknown location")
    routes = json.loads(_verified(folder, "routes.json", files["routes.json"]))
    return locations, routes


def _labels(row, legacy, walk, trace):
    guide = row["guide"]
    document = walk["guide"]
    landmarks = trace["landmarks"]
    labels = guide["labels"]
    _check(labels == trace["labels"] and guide.get("gate") == trace["gate"], "wrong labels or seal")
    _check(len(labels) == len(document["steps"]) == len(landmarks), "missing landmark")
    for step, mark in zip(document["steps"], landmarks):
        point = walk["parts"][step[0]]["points"][step[1]]
        _check(step[:3] == mark["at"] and point == mark["point"], "changed landmark")
    for name, value in document.items():
        if name != "labels":
            _check(guide[name] == value, f"mismatched guidance {name}")
    card = {k: guide[k] for k in ("name", "place", "kind", "mark", "summary")}
    if guide.get("gate"):
        card["gate"] = guide["gate"]
    if "guide" in legacy:
        _check(labels == document["labels"], "unregistered landmark override")
        _check(all(legacy["guide"].get(k) == v for k, v in card.items())
               and legacy["guide"].get("gate", "") == guide.get("gate", ""), "changed card or seal")
    else:
        _check(not guide.get("gate"), "unexpected seal")
        card["landmarkLabels"] = labels
    return card


def _return(row, migration, route):
    evidence = migration["returnEvidence"]
    _check(migration["independentlyRoutedReturn"] is True and evidence, "missing return proof")
    legs = row["return"]
    _check(legs == [p["points"] for p in evidence["parts"]], "wrong return points")
    _check(legs[0][0] == migration["landing"] and legs[-1][-1] == route["parts"][0]["points"][0],
           "wrong return endpoints")
    transfers = route["receipt"]["gaps"]
    _check(len(legs) == len(transfers) + 1 and len(evidence["transitions"]) == len(transfers),
           "missing return transition")
    for i, (gap, reverse) in enumerate(zip(reversed(transfers), evidence["transitions"])):
        link = gap["transition"]
        _check(link["flags"] == [20, 20] and link["edge"] == reverse["opposite"]
               and link["opposite"] == reverse["edge"] and link["digest"] == reverse["digest"]
               and legs[i][-1] == reverse["depart"] == link["arrival"]
               and legs[i + 1][0] == reverse["arrive"] == link["depart"], "one-way return")
    return legs


def describe_pickups(corrections, catalog, featured):
    # Validate the frozen site and guide together before applying reviewed player-facing text.
    # 先核实原地点与攻略指向同一处取物点，再更新给玩家看的说明。
    if not corrections:
        return
    sites = {s["claimId"]: s for source in catalog["sources"] for s in source["sites"]
             if s.get("claimId") in corrections}
    for claim, edit in corrections.items():
        site = sites.get(claim)
        entry = featured["guides"].get(edit["guide"])
        _check(site and entry and site["siteId"] == entry["siteId"]
               and site["access"]["routeId"] == entry["routeId"] == edit["route"]
               and site["name"] == edit["previous"], "changed switch pickup")
        _check(all(isinstance(edit[k], str) and edit[k].strip() for k in ("name", "summary", "gate"))
               and edit["gate"] not in edit["summary"], "invalid pickup description")
        site["name"] = edit["name"]
        entry["guide"].update(summary=edit["summary"], gate=edit["gate"])


def load_featured(folder: Path, audit: Path, audit_digest: str, registries: dict, catalog: dict, read_route):
    """Cross-check the migration against the map report and the selected walk bytes.
    对照地图核验结果与当次选中的完整路线，逐一复核旧书签。
    """
    directory = registries["player-guide"]
    sources = registries["player-sources"]
    book, ledger, evidence = _migrations(folder.resolve(strict=True), directory["snapshotId"])
    for field in ("snapshotId", "rulesVersion", "activationSequence"):
        _check(book[field] == directory[field], f"mismatched {field}")
    trails = registries["player-trails"]["items"]
    original = directory["guides"] | trails
    _check(len(original) == 100 and len(trails) == 96, "unexpected historical inventory")
    _check(original.keys() == ledger.keys() == book["guides"].keys(), "incomplete migration")
    sites = {r["siteId"] for r in ledger.values()}
    _check(len(sites) == len(ledger) == len({r["routeId"] for r in ledger.values()}), "duplicate target")
    locations, routes = _placements(audit.resolve(strict=True), audit_digest, sites)
    walks = registries["walk-index"]
    targets = walks["sites"] | walks["partialSites"]
    _check(routes.keys() == set(targets.values()), "walk inventory changed after map audit")
    _check(original.keys().isdisjoint(routes), "reused historical identifier")
    allowed = {}
    for source in catalog["sources"]:
        for candidate in source["sites"]:
            if candidate["siteId"] in sites:
                _check(candidate["siteId"] not in allowed, "duplicate catalog placement")
                allowed[candidate["siteId"]] = source, candidate
    if "evidence" not in catalog:
        _check(allowed.keys() == sites, "missing featured placement")
    output = {}
    for key, old in original.items():
        entry, trace = book["guides"][key], ledger[key]
        source, site, route = entry["sourceId"], entry["siteId"], entry["routeId"]
        placement = locations[site]
        grant = sources["sources"][source]
        _check(source == trace["sourceId"] == placement["sourceId"] and site == trace["siteId"]
               and route == trace["routeId"] == placement["routeId"] == targets[site]
               and key in grant["guideKeys"] and site in grant["sites"], f"wrong mapping {key}")
        _check(old["origin"] == trace["oldOrigin"] and entry["origin"] == trace["origin"]
               and entry["origin"] in directory["graces"], f"wrong origin {key}")
        original_raw = read_route(key, old["origin"])
        _check(sha256(original_raw).hexdigest() == trace["oldDigest"], f"changed historical walk {key}")
        routes[key] = trace["oldDigest"]
        _check(placement["landing"] == trace["landing"] and placement["stand"] == trace["stand"]
               and trace["layer"] == placement["layer"] and entry["point"] == [trace["layer"], *placement["pixel"]],
               f"wrong location {key}")
        _check(all(old[k] == entry[k] for k in ("entity", "members", "relation", "endpoint", "node"))
               and old["entity"] == trace["entity"] and old["entity"] in old["members"]
               and list(old["members"]) == trace["memberOrder"] == list(entry["members"])
               and old["members"].keys() <= {r["item"] for r in grant["rewards"]}, f"wrong rewards {key}")
        for item, names in old["members"].items():
            info = sources["items"][item]
            _check(names == {"zh": info["name"], "en": info["en"]}, f"wrong name {item}")
        raw = read_route(route, entry["origin"])
        _check(sha256(raw).hexdigest() == trace["digest"] == routes[route], f"changed walk {key}")
        walk = json.loads(raw)
        _check(walk["parts"][-1]["points"][-1] == placement["landing"], f"wrong landing {key}")
        record = {k: entry[k] for k in ("entity", "origin", "sourceId", "siteId", "routeId", "members")}
        record["memberOrder"] = trace["memberOrder"]
        record["guide"] = _labels(entry, old, walk, trace)
        _check(("return" in entry) == trace["independentlyRoutedReturn"] == (key == "exile"), "incomplete return")
        if "return" in entry:
            record["return"] = _return(entry, trace, walk)
        # The evidence filter also applies to old bookmarks.
        # 旧书签同样遵守本次目录对地点和物品的筛选。
        if site not in allowed:
            continue
        group, candidate = allowed[site]
        _check(group["sourceId"] == source and candidate["access"]["routeId"] == route
               and candidate["access"]["origin"] == entry["origin"], f"wrong catalog target {key}")
        if not record["members"].keys() <= set(candidate.get("eligibleItems", group["items"])):
            _check("evidence" in catalog, "catalog missing a reward")
            continue
        output[key] = record
    order = ["twinblade", "nokstella", "gelmir", "exile"]
    _check(set(order) == directory["guides"].keys(), "unexpected featured selection")
    return {"snapshotId": directory["snapshotId"], "rulesVersion": directory["rulesVersion"],
            "guides": output, "order": [key for key in order if key in output]}, evidence, routes
