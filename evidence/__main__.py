"""Write audit evidence and a version-bound selection for catalog production.
为目录制作导出逐项证据与绑定输入版本的筛选结果。
"""

import argparse
from collections import Counter, defaultdict
from hashlib import sha256
import json
from pathlib import Path

from data_maintenance.release_records import require
from events import EventIndex, local_templates
from events.authoring import dialogue_lines
from player_delivery import read_registries
from scripts.snapshot_reader import sha256_file

from .audit import methods, read_checks, source_needs, validate_population
from .eligibility import resolve, selection
from .ledger import load_sources
from .proofs import Proofs


def encode(row):
    return json.dumps(row, ensure_ascii=False, allow_nan=False, separators=(",", ":")) + "\n"


def write(folder, name, row):
    with (folder / name).open("x", encoding="utf-8", newline="\n") as stream:
        stream.write(encode(row))


def distribution(items, accepted):
    counts = Counter(item for places in accepted.values() for place in places for item in place["items"])
    count = Counter(min(counts[item], 2) for item in items)
    return {"missing": count[0], "single": count[1], "multiple": count[2]}


def audit(args):
    root = args.runtime.resolve(strict=True)
    data = root / "data"
    frozen = json.loads(args.launch.read_bytes())
    digest = sha256_file(args.catalog)
    catalog = json.loads(args.catalog.read_bytes())
    phase = json.loads((data / "project-phase.json").read_bytes())
    registries, _ = read_registries(root, frozen)
    book, walks = registries["player-sources"], registries["walk-index"]
    require(catalog["snapshotId"] == frozen["snapshotId"] and catalog["rulesVersion"] == frozen["rulesVersion"],
            "Wrong catalog generation")
    for stem in ("player-guide", "player-sources", "walk-index"):
        require(catalog["inputs"][stem] == sha256_file(data / f"{stem}.json"), f"Changed {stem}")
    validate_population(frozen, catalog, book)
    groups, raw, investigation = load_sources(args.acquisitions, book)
    checked = read_checks(args.geometry, args.routes, digest, book, walks)
    index = EventIndex.read(args.events, args.definitions, local_templates=local_templates(groups.values()))
    dialogue = dialogue_lines(args.talks) if args.talks else {}
    proof = Proofs(raw, investigation, index, book["sites"], dialogue)
    book = {**book, "sources": {sid: {**row, "needs": source_needs(row, book)}
                                for sid, row in book["sources"].items()}}
    records = list(methods(catalog, book, groups, checked, walks, proof))
    missing = resolve(records)
    trial = selection(records, missing, True)
    gates = {key: phase[key] is True for key in ("resourceClearanceAllowed", "dataComplete", "releaseAllowed")}
    gates["publicCatalog"] = catalog["audience"] == "public"
    public = trial if all(gates.values()) else {}
    checks = distribution(frozen["items"], trial)
    official = distribution(frozen["items"], public)
    ready = all(gates.values()) and official["missing"] == 0
    header = {"format": 1, "snapshotId": frozen["snapshotId"], "keysDigest": frozen["keysDigest"],
              "catalogSha256": digest, "rulesVersion": catalog["rulesVersion"]}

    by_item = {key: {"name": row["name"], "kind": row["kind"], "methods": []}
               for key, row in frozen["items"].items()}
    groups_by_source = defaultdict(list)
    gaps = Counter()
    for method in records:
        groups_by_source[method.source].append(method)
        needs = missing[method.source, method.item]
        failures = method.problems + (["missing_dependency"] if needs else [])
        gaps.update(failures)
        by_item[method.item]["methods"].append({
            "sourceId": method.source, "proofs": method.proofs, "problems": failures,
            "eventExists": method.event,
            "conditions": proof.instructions.get(method.source, book["sources"][method.source])["requirements"],
            "needs": method.needs, "unmet": needs, "eligible": not failures,
            "structuralChoices": len(method.sites) if not failures else 0,
            "publicChoices": len(method.sites) if not failures and all(gates.values()) else 0,
        })
    args.output.mkdir()
    with (args.output / "sources.jsonl").open("x", encoding="utf-8", newline="\n") as out:
        for sid, source in book["sources"].items():
            candidates = groups_by_source.get(sid)
            outcome = None if candidates else (source.get("status") or "not_listed")
            out.write(encode({
                "sourceId": sid, "kind": source["kind"], "items": groups[sid]["items"],
                "withheld": outcome, "relations": groups[sid]["relations"], "needs": source["needs"],
                "originalRows": groups[sid]["originalRows"], "supplementRows": groups[sid]["supplementRows"],
                "sites": candidates[0].sites if candidates else [],
                "excluded": candidates[0].excluded if candidates else {"not_listed": source["sites"]},
            }))
    write(args.output, "items.json", by_item)
    instructions = {key: value for key, value in proof.instructions.items() if key in trial}
    write(args.output, "allowed.json", {**header, "audience": "public", "releaseAllowed": ready,
                                       "sources": public, "instructions": instructions if ready else {}})
    write(args.output, "structural.json", {**header, "audience": "internal", "releaseAllowed": False,
                                          "sources": trial, "instructions": instructions})
    event_bytes = sha256()
    for name in sorted(index.sources):
        event_bytes.update(bytes.fromhex(sha256_file(args.events / f"{name}.json")))
    inputs = {
        "launch": sha256_file(args.launch), "catalog": digest, **catalog["inputs"],
        "phase": sha256_file(data / "project-phase.json"), "ledger": book["sourceDigest"],
        "investigation": book["investigationDigest"], "raw": investigation["inputs"]["raw"],
        "history": sha256_file(args.acquisitions / "data/v1/source-dispositions.json"),
        "definitions": sha256_file(args.definitions), "events": event_bytes.hexdigest(),
        "geometry": sha256_file(args.geometry / "summary.json"), "routes": sha256_file(args.routes),
    }
    if dialogue:
        inputs["dialogue"] = sha256(encode(dialogue).encode()).hexdigest()
    summary = {
        **header, "inputs": inputs, "gates": gates, "releaseAllowed": ready,
        "items": len(by_item), "structural": checks, "public": official, "gapsByMethod": gaps,
        "withdrawn": len(catalog["withdrawn"]), "summons": len(book["spiritSites"]),
        "sources": len(groups), "catalogSources": len(groups_by_source), "structuralSources": len(trial),
        "auditRows": len(records), "placements": len(checked[0]), "walks": len(checked[1]),
        "routeIssues": Counter(r["issue"] for r in checked[1].values() if r["issue"]),
        "reports": {name: sha256_file(args.output / name)
                    for name in ("allowed.json", "structural.json", "sources.jsonl", "items.json")},
    }
    write(args.output, "summary.json", summary)
    print(json.dumps(summary, ensure_ascii=False))
    return 0 if ready else 2


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for option in ("runtime", "launch", "catalog", "acquisitions", "geometry", "routes",
                   "events", "definitions", "output"):
        parser.add_argument("--" + option, type=Path, required=True)
    parser.add_argument("--talks", type=Path, help="Map-specific dialogue for quest treasure checks")
    args = parser.parse_args()
    if args.output.exists():
        parser.error("Choose a new output directory")
    return audit(args)


if __name__ == "__main__":
    raise SystemExit(main())
