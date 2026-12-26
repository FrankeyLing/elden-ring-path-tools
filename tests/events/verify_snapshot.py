"""Compare the August 2026 snapshot with frozen bindings and official names.
用冻结的绑定和官方名称核对 2026 年 8 月的事件快照。
"""

import argparse
import ast
from collections import Counter, defaultdict
import json
from pathlib import Path
from struct import pack
from unittest import TestCase

from events import EventIndex, Location, TUTORIAL, object_roots, remembrances, rewards
from events.rewards import DIRECT

check = TestCase()


def read(path):
    return json.loads(path.read_bytes())


def location(row):
    return Location(row["map"], row["eventId"], row["instructionIndex"])


def verify_export(index, output):
    inputs = read(output / "event-inputs.json")
    check.assertEqual(len(inputs["talk"]), 365)
    check.assertEqual(set(inputs["scripts"]), set(index.sources))
    for (name, event), sequence in index.events.items():
        steps, parameters = inputs["scripts"][name][str(event)]
        check.assertEqual(parameters, list(index.parameters[name, event]))
        for step, item in zip(steps, sequence, strict=True):
            number, operation, values, words = step
            check.assertEqual((number, operation, values),
                              (item.location.index, item.layout.name, list(item.values)))
            check.assertEqual(pack(f"<{len(words)}I", *words), item.raw)


def verify_awards(awards, entities):
    grouped = defaultdict(list)
    for award in awards:
        if award.table or award.origin.instruction.opcode == DIRECT:
            origin = award.origin
            grouped[origin.site, origin.instruction.location].append(award)
    frozen = read(entities / "event-reward-bindings.json")["bindings"]
    check.assertEqual(len(frozen), 885)
    for row in frozen:
        source = row["awardSource"]
        site = location(source)
        template = (Location(source["templateMap"], source["templateEventId"],
                             source["templateInstructionIndex"]) if "templateMap" in source else site)
        award, = grouped[site, template]
        if "lotId" in source:
            check.assertEqual((award.table, award.origin.values[0], list(award.rows)),
                              (row["itemLot"]["param"], source["lotId"], row["sourceItemLotRows"]))
            slots = {(x.row, x.slot, x.category, x.count) for x in award.items}
            for item in row["items"]:
                check.assertIn((item["lot"], item["slot"], item["category"], item["num"]), slots)
        else:
            flag = source["baseEventFlagId"]
            check.assertEqual(award.origin.values, (source["itemType"], source["itemId"],
                              None if flag == -1 else flag, source["usedEventFlagBits"]))


def verify_tutorials(index, entities):
    actual = Counter((x.site, x.instruction.location, x.values[0]) for x in index.resolve(TUTORIAL))
    frozen = read(entities / "tutorial-unlock-bindings.json")["bindings"]
    check.assertEqual(len(frozen), 76)
    for row in frozen:
        source = row["source"]
        site = location(source)
        template = (Location(source["templateFile"], source["templateEventId"],
                             source["templateInstructionIndex"]) if "templateFile" in source else site)
        key = site, template, row["tutorialParamRow"]
        check.assertGreater(actual[key], 0)
        actual[key] -= 1
    check.assertEqual(sum(actual.values()), 55)
    check.assertEqual(sum(count for key, count in actual.items() if key[2] is None), 40)


def legacy_map(path):
    # Read constant data without executing the retired scripts.
    # 只读旧程序中的字典常量，不执行脚本。
    module = ast.parse(path.read_text(encoding="utf-8"))
    return next(ast.literal_eval(node.value) for node in module.body if isinstance(node, ast.Assign)
                and getattr(node.targets[0], "id", None) == "REMEMBRANCE_TO_BOSS")


def verify_names(result, registry, name_file, legacy):
    official = read(name_file)
    check.assertEqual(official["source"]["snapshot_id"], "elden-ring-local-snapshot-20260818")
    goods, names = {}, {}
    for row in official["records"]:
        if row["language"] != "engus":
            continue
        table = row["fmg"].replace("\\", "/").split("/")[-1].split("_dlc")[0].split(".")[0]
        if table == "GoodsName" and "Remembrance" in row["text"]:
            goods[row["id"]] = row["text"]
        if table == "NpcName":
            names[row["id"]] = row["text"]
    by_id = {item["id"]: item["name"]["en"] for item in registry}
    pairs = defaultdict(set)
    for row in result["records"]:
        for trace in row["sources"]:
            item, boss = goods[trace["goods"]], names[trace["name"]]
            check.assertEqual((item, boss), (by_id[row["remembrance"]], by_id[row["boss"]]))
            pairs[item].add(boss)
    check.assertEqual(len(goods), 25)
    check.assertEqual(set(goods.values()), set(pairs))
    check.assertEqual(sum(map(len, pairs.values())), 30)
    for filename, total, matched in [("build-boss-rewards.py", 25, 19), ("build-acquisition-registry.py", 22, 18)]:
        old = legacy_map(legacy / filename)
        check.assertEqual(len(old), total)
        check.assertEqual(sum(boss in pairs.get(item, ()) for item, boss in old.items()), matched)
        check.assertEqual({item for item in old.keys() & pairs.keys() if old[item] not in pairs[item]},
                          {"Remembrance of the Lord of Frenzied Flame"})
        print(filename, "unmatched labels", sorted(old.keys() - pairs.keys()))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("files", "definitions", "params", "maps", "entities", "names", "legacy", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args()
    index = EventIndex.read(args.files, args.definitions)
    check.assertEqual((len(index.sources), len(index.events), sum(map(len, index.events.values())),
                       sum(map(len, index.calls.values()))), (589, 4893, 107169, 16547))
    check.assertEqual(index.events["common", 1700][10].values, (3, 9110, 700530, 1))
    check.assertEqual(index.events["m12_03_00_00", 12032860][20].values, (12, 3, 1))
    check.assertEqual(index.events["common", 910][13].values, (30140, 1, 1, 0, 5.0))
    verify_export(index, args.output)
    roots = object_roots(args.params, args.maps)
    awards = list(rewards(index, args.params, object_roots=roots))
    verify_awards(awards, args.entities)
    verify_tutorials(index, args.entities)
    registry = read(args.entities / "entity-registry.json")["entities"]
    result = remembrances(index, awards, registry)
    check.assertEqual(json.loads(json.dumps(result)), read(args.output / "boss-remembrance-pairs.json"))
    verify_names(result, registry, args.names, args.legacy)
    print("Verified 885 awards, 76 tutorials, 25 remembrances and 30 boss links")


if __name__ == "__main__":
    main()
