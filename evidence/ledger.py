"""Load reviewed acquisition sources. 读取已复核的获取来源。"""

import gzip
import hashlib
import json
from collections import Counter
from pathlib import Path

from data_maintenance.release_records import require
from scripts.snapshot_reader import sha256_file


def validate(d, snapshot=None):
    require(d["schema"] == "elden-ring-acquisition-source-ledger@1", "Unknown source schema")
    require(snapshot is None or d["snapshotId"] == snapshot, "Source snapshot mismatch")
    s = d["stats"]
    sources = {g["id"]: g for g in d["sources"]}
    require(
        0 < len(sources) == len(d["sources"]) == s["totalSources"] <= s["inputRows"] == 15822,
        "Source count",
    )
    require(s["totalSources"] == s["originalGroups"] + s["newGroups"], "Source rollup")
    require(
        s["originalRows"] == s["activeOriginalRows"] + s["separateOriginalRows"] == 14446,
        "Original partition",
    )
    require(
        s["supplementRows"] == s["linkedSupplementRows"] + s["retainedSupplementNotes"] == 1376,
        "Supplement partition",
    )
    require(len(d["audit"]) == len({q["ref"] for q in d["audit"]}) == s["inputRows"], "Legacy references")
    origin = d["originIndex"]
    require(len(origin) == s["originalRows"], "Legacy index")
    members = {}
    expected = set()
    included = set()
    for sid, g in sources.items():
        require(sid == "src-" + hashlib.sha256(g["key"].encode()).hexdigest()[:20], "Key mismatch")
        require(g["items"] and (g["originalRows"] or g["supplementRows"]), "Unreferenced source")
        for i in g["originalRows"]:
            item, rel, back, alt = origin[str(i)]
            require(
                back == sid
                and not alt
                and item in g["items"]
                and rel in g["relations"]
                and (rel, item) not in members,
                "Wrong source row",
            )
            members[rel, item] = (i, sid)
            included.add(i)
        expected.update((j, sid) for j in g["supplementRows"])
    require(len(members) == len(included) == s["activeOriginalRows"], "Source members")
    actual = set()
    for row in d["audit"]:
        n = row["row"]
        for sid in row["sourceIds"]:
            require(row["item"] in sources[sid]["items"], "Wrong linked item")
        if row["ref"] == f"原账本-{n}":
            item, relation, back, alt = origin[str(n)]
            require(
                (item, relation, alt) == (row["item"], row["original"], row["replacement"])
                and (row["sourceIds"] == [back] if back else row["sourceIds"] == [])
                and bool(back) == (n in included),
                "Origin mismatch",
            )
        else:
            require(row["ref"] == f"补查-{n}", "Unknown legacy scope")
            actual.update((n, sid) for sid in row["sourceIds"])
    require(
        actual == expected and len({n for n, _ in actual}) == s["linkedSupplementRows"],
        "Supplement mismatch",
    )
    rev = d["review207"]
    require(len(rev) == len({t["原行号"] for t in rev}) == 207, "Incomplete review")
    for t in rev:
        item, relation, back, alt = origin[str(t["原行号"])]
        require(
            not back
            and alt == t["备选来源编号"]
            and item in sources[alt]["items"]
            and relation == t["原获取关系"]
            and all(origin[j][2] == alt and origin[j][0] == item for j in t["备选原行号"].split("、")),
            "Replacement in wrong source",
        )
    return members


def check_gathering(group, evidence, reviews):
    """Require the original review link or a complete chain from model to material.
    采集来源必须有对应的复核记录，或有从模型到材料的完整证据。
    """
    refs = group["reviewedRefs"]
    native = group.get("origin") == "native_gathering"
    require(len(group["items"]) == 1 and group["kind"] == "野外采集"
            and not (group["originalRows"] or group["supplementRows"] or group["relations"]),
            "False legacy parent")
    require(bool(refs) != native and all(ref in reviews and reviews[ref]["item"] in group["items"]
            and group["id"] in reviews[ref]["alternativeIds"] for ref in refs), "Missing review evidence")
    models = group["harvestModels"]
    points = evidence["gatheringPlacements"][group["id"]]
    counts = Counter((model, lot) for model, lot, *_ in points)
    require(points and counts == {(m["model"], m["lot"]): m["instances"] for m in models}
            and len(counts) == len(models) == len(group["lotEvidence"]), "Missing model placements")
    key = "harvest/" + ",".join(f"{m['model']}/{m['lot']}" for m in models)
    require(group["key"] == key, "Harvest model key mismatch")
    for m, lot in zip(models, group["lotEvidence"], strict=True):
        state = evidence["modelState"][m["model"]]
        require(m["model"] == lot["model"] and m["lot"] == lot["lot"] == state["pickUpItemLotParamId"]
                and state["pickUpActionButtonParamId"] > 0, "Harvest action mismatch")
        cells = lot["cells"]
        require(sum(c[-1] for c in cells) == 1000 and all(
            cat == 1 and qty > 0 and weight > 0 and f"EquipParamGoods {num}" in group["variantRefs"]
            for cat, num, _, qty, weight in cells), "Missing material proof")


def apply_investigation(ledger, evidence):
    """Resolve only explicit links. 只合并证据明确指向的关系。"""
    require(evidence["schema"] == "elden-ring-source-investigation@1", "Unknown review schema")
    require(evidence["sourceDigest"] == ledger["sourceDigest"], "Stale investigation")
    require(evidence["snapshotId"] == ledger["snapshotId"], "Review snapshot mismatch")
    by_ref = {r["ref"]: r for r in ledger["audit"] if not r["sourceIds"]}
    reviews = {r["ref"]: r for r in evidence["reviews"]}
    require(len(reviews) == len(evidence["reviews"]) and reviews.keys() == by_ref.keys(), "Review coverage")
    groups = {s["id"]: s for s in ledger["sources"]}
    keys = {s["key"] for s in groups.values()}
    for group in evidence["additions"]:
        sid = group["id"]
        require(sid == "src-" + hashlib.sha256(group["key"].encode()).hexdigest()[:20], "Addition identity")
        require(sid not in groups and group["key"] not in keys, "Source already registered")
        check_gathering(group, evidence, reviews)
        groups[sid] = group
        keys.add(group["key"])
        ledger["sources"].append(group)
    for sid, points in evidence.get("gatheringPlacements", {}).items():
        require(
            sid in groups and sid not in ledger["gatheringPlacements"] and points, "Harvest group conflict"
        )
        ledger["gatheringPlacements"][sid] = points
    ledger["memberUpdates"] = evidence["memberUpdates"]
    for update in ledger["memberUpdates"]:
        group = groups[update["id"]]
        item = update["item"]
        require(item and update["ref"] and update["basis"], "Missing evidence for a reward")
        if item not in group["items"]:
            group["items"].append(item)
    # Preserve the original verdict and its alternatives, even when a new link succeeds.
    # 旧判定和备选来源可独立追溯，不用备选来源替换原判定。
    for ref, review in reviews.items():
        require(
            review["item"] == by_ref[ref]["item"] and review["basis"] and review["evidence"],
            f"Missing proof: {ref}",
        )
        for sid in review["sourceIds"]:
            require(review["item"] in groups[sid]["items"], f"Reward mismatch: {ref}")
            groups[sid].setdefault("linkedReviews", []).append(ref)
        require(set(review["alternativeIds"]) <= groups.keys(), f"Missing alternative: {ref}")
    ledger["reviews"] = reviews
    stats = ledger["stats"]
    stats["baselineSources"] = stats["totalSources"]
    stats["investigatedGroups"] = len(evidence["additions"])
    stats["nativeGatheringGroups"] = sum(not g["reviewedRefs"] for g in evidence["additions"])
    stats["totalSources"] = len(groups)
    stats["representedItems"] = len(
        {i for g in groups.values() for i in g["items"] if not i.startswith(("enemy_", "npc_"))}
    )
    require(stats["representedItems"] <= stats["registeredItems"], "Catalog overflow")
    stats["linkedReviews"] = sum(bool(x["sourceIds"]) for x in reviews.values())
    require(stats["totalSources"] <= stats["inputRows"], "Review expansion exceeds source scope")


def load_sources(folder: Path, book: dict) -> tuple[dict, dict, dict]:
    base = folder / "data/v1"
    raw_file = folder / ".local-work/source-ledger-20261212/raw.gz"
    path = base / "acquisition-sources.json"
    report = base / "source-investigation.json"
    history = json.loads((base / "source-dispositions.json").read_bytes())
    ledger = json.loads(path.read_bytes())
    validate(ledger, book["snapshotId"])
    ledger["sourceDigest"] = sha256_file(path)
    require(book["sourceDigest"] == ledger["sourceDigest"] == history["sourceDigest"], "Stale source ledger")
    require(book["investigationDigest"] == history["investigationDigest"] == sha256_file(report),
            "Stale investigation")
    evidence = json.loads(report.read_bytes())
    apply_investigation(ledger, evidence)
    require(history["records"].keys() == ledger["reviews"].keys(), "Missing prior decisions")
    require(sha256_file(raw_file) == evidence["inputs"]["raw"], "Stale raw acquisition evidence")
    with gzip.open(raw_file, "rt", encoding="utf-8") as stream:
        raw = json.load(stream)
    require(raw["snapshot"] == history["snapshotId"] == book["snapshotId"], "Mixed generations")
    groups = {row["id"]: row for row in ledger["sources"]}
    for sid, rows in ledger["gatheringPlacements"].items():
        groups[sid]["placements"] = {tuple(x[2:4]) for x in rows}
    require(groups.keys() == book["sources"].keys(), "Source population changed")
    require(ledger["stats"]["registeredItems"] == len(book["items"]), "Missing registered items")
    return groups, raw, evidence
