"""Audit item, source and site identities independently of catalog ranking.
按物品、来源和地点编号复核取法，不依赖目录中的排序。
"""

from collections import defaultdict
from hashlib import sha256
import json

from data_maintenance.release_records import require
from scripts.snapshot_reader import sha256_file

from .eligibility import Method

LAUNCH_KEYS = "e90d0d96b45fad86fbd0248f9c144b40d7aea4636bbae2907ace3ef2469a15ad"


def validate_population(frozen, catalog, book):
    keys = set(frozen["items"])
    digest = sha256(("\n".join(sorted(keys)) + "\n").encode()).hexdigest()
    require(frozen["schema"] == "launch-items@1" and digest == frozen["keysDigest"] == LAUNCH_KEYS,
            "The launch population changed")
    require(frozen["inputDigest"] == catalog["inputs"]["player-sources"], "Wrong player source edition")
    rows = {item["id"]: item for item in catalog["items"]}
    require(len(rows) == len(catalog["items"]) and rows.keys() == keys == book["items"].keys(),
            "Missing or duplicate item")
    for key, item in frozen["items"].items():
        for field in ("kind", "name", "en"):
            require(item[field] == rows[key][field] == book["items"][key][field], f"Wrong {field} for {key}")
    require(catalog["withdrawn"] == book["retiredSites"] and keys, "Missing withdrawal")
    require(not book["retiredSites"].keys() & book["sites"].keys(), "Retired site still active")
    require(set(book["spiritSites"]) <= book["retiredSites"].keys(), "Summoned actors need new evidence")


def read_lines(path, field):
    result = {}
    with path.open(encoding="utf-8") as stream:
        for line in stream:
            row = json.loads(line)
            require(row[field] not in result, f"Duplicate {field} in {path.name}")
            result[row[field]] = row
    return result


def read_checks(geometry, routes, catalog_digest, book, walks):
    summary = json.loads((geometry / "summary.json").read_bytes())
    require(summary["catalogSha256"] == catalog_digest and summary["snapshotId"] == book["snapshotId"],
            "Wrong geometry audit")
    for name in ("locations.jsonl", "routes.json"):
        require(summary["reports"][name] == sha256_file(geometry / name), f"Changed {name}")
    locations = read_lines(geometry / "locations.jsonl", "siteId")
    require(locations.keys() == book["sites"].keys(), "Incomplete placement coverage")
    proofs = read_lines(routes, "routeId")
    digests = json.loads((geometry / "routes.json").read_bytes())
    require(proofs.keys() == digests.keys() == walks["routes"].keys() | walks["partialRoutes"].keys(),
            "Incomplete walk coverage")
    for key, proof in proofs.items():
        require(proof["digest"] == digests[key], f"Different geometry and guide bytes for {key}")
    return locations, proofs


def _sites(row, source, group, book, walks, places, routes, proofs):
    approved, excluded = [], defaultdict(list)
    if not source["sites"]:
        require(row["taskClaimId"] == row["sourceId"] and not row["sites"], "Unbound task")
        return [{"siteId": None, "routeId": None, "claimId": row["taskClaimId"]}], {}
    known = {place["siteId"]: place for place in row["sites"]}
    require(len(known) == len(row["sites"]) and known.keys() <= set(source["sites"]),
            "Wrong or repeated site")
    for key in source["sites"]:
        audit = places[key]
        require(audit["sourceId"] == row["sourceId"] and audit["published"] == (key in known),
                f"Wrong site owner {key}")
        if key not in known:
            excluded["not_listed"].append(key)
            continue
        rendered = known[key]
        access = rendered["access"]
        route = access["routeId"]
        require(route == audit["routeId"], f"Wrong itinerary at {key}")
        problem = audit.get("rejected") or proofs.placement(group, book["sites"][key], source, key)
        if route is None:
            require(walks["onSite"][key] == access["origin"] and access["level"] == "here",
                    f"Unexpected on-site action {key}")
        else:
            registered = walks["routes"].get(route) or walks["partialRoutes"][route]
            require(registered[:2] == [access["origin"], access["meters"]], f"Wrong access for {key}")
            problem = problem or routes[route]["issue"]
            if walks["transfer"].get(route, "recorded") != "recorded":
                problem = "unconfirmed_transfer"
        if problem:
            excluded[problem].append(key)
        else:
            approved.append({"siteId": key, "routeId": route, "claimId": rendered["claimId"]})
    return approved, dict(excluded)


def source_needs(source, book):
    """Match each interchangeable bell to a distinct award before relaxing a requirement.
    先逐颗核对铃珠的奖励编号，确认无误后才按任选其一处理。
    """
    needs = source["needs"]
    bells = source.get("bellEvidence", {}).get("anyBell")
    if bells is None:
        return needs
    require(source["kind"] == "商店购买" and len(set(bells)) == len(bells) >= 2, "Invalid bell alternatives")
    remaining, result = set(bells), []
    for need in needs:
        item = need["item"]
        params = {grant.get("param") for sid in book["items"][item]["sources"]
                  for grant in book["sources"][sid]["rewards"] if grant["item"] == item}
        if not params.intersection(bells):
            require(need.get("role") != "oneOf", "Overlapping alternative groups")
            result.append(need)
            continue
        require(len(params) == 1 and params <= remaining and need["quantity"] == 1, "Ambiguous bell award")
        remaining.difference_update(params)
        result.append({**need, "role": "oneOf"})
    require(not remaining, "Missing bell award")
    return result


def _needs(source, grants):
    needs = list(source["needs"])
    for grant in grants:
        needs.extend(grant.get("needs", []))
    if source["kind"] == "复制追忆":
        # Duplicating an existing boss reward cannot supply the first copy.
        # 灵庙必须先有击败记录，不能作为首次取得追忆的依据。
        needs.append({"item": grants[0]["item"], "quantity": 1, "role": "original"})
    for need in needs:
        require(type(need["quantity"]) is int and need["quantity"] > 0, "Invalid ingredient amount")
    return needs


def methods(catalog, book, groups, checks, walks, proofs):
    seen = set()
    for row in catalog["sources"]:
        sid = row["sourceId"]
        require(sid not in seen, f"Duplicate source {sid}")
        seen.add(sid)
        source, group = book["sources"][sid], groups[sid]
        require(source["kind"] == row["method"] and all(
            source[k] == row[k] for k in ("action", "finish", "requirements")), f"Changed instructions {sid}")
        sites, excluded = _sites(row, source, group, book, walks, *checks, proofs)
        for item in row["items"]:
            grants = [r for r in source["rewards"] if r["item"] == item]
            require(grants and item in group["items"] and sid in book["items"][item]["sources"],
                    f"Broken reward link {sid} / {item}")
            problems = []
            if source.get("status") not in (None, "conditional") or sid in book["sameAction"].get(item, {}):
                problems.append("withheld_source")
            if not source["action"] or not source["finish"]:
                problems.append("missing_instructions")
            if row["method"] == "敌人掉落" and not source["repeat"]:
                problems.append("missing_repeat")
            if not sites:
                problems.append("no_confirmed_site")
            evidence, gaps = proofs.reward(group, source, item)
            if not evidence:
                problems.extend(gaps or ["missing_reward"])
            event = None
            if row["method"] in ("事件奖励", "教学解锁"):
                event = "missing_event" not in gaps and bool(evidence or gaps)
            quantity = max(r.get("stock") or r.get("quantity") or 1 for r in grants)
            yield Method(sid, item, _needs(source, grants), sites, evidence, problems, quantity, event, excluded)
