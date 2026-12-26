"""Follow an award from the defeat flag to the numbered goods row.
沿首领的击败标志追到发奖指令和物品编号。
"""

from collections import defaultdict
from collections.abc import Iterable
from typing import NamedTuple

from .index import EventIndex, Location
from .rewards import Award, MAP_TABLE

FLAG_ON, WAIT_FLAG, DEFEAT = (2003, 66), (3, 0), (2003, 12)
HEALTH_BAR, DAMAGE_PAIR = (2003, 11), (2004, 33)


class Boss(NamedTuple):
    entity: int
    name: int
    defeat: Location
    flag_write: Location
    health_bar: Location
    damage_pair: Location | None


def _bosses(index: EventIndex) -> dict[int, list[Boss]]:
    defeated = defaultdict(list)
    for result in index.resolve(DEFEAT):
        if result.values[0]:
            defeated[result.site[:2]].append(result)

    # Limit phase links to an explicit damage pair in the same map.
    # 只有同一地图内明确共用伤害的对象才能关联到首领的其他阶段。
    pairs = defaultdict(list)
    for result in index.resolve(DAMAGE_PAIR):
        source, target = result.values
        if source and target:
            pairs[result.site.file, source].append((target, result.site))
            pairs[result.site.file, target].append((source, result.site))
    bars = defaultdict(list)
    for result in index.resolve(HEALTH_BAR):
        enabled, entity, _, name = result.values
        if enabled == 1 and entity and name:
            bars[result.site.file, entity].append((name, result.site))

    by_flag = defaultdict(list)
    for result in index.resolve(FLAG_ON):
        location = result.site
        target, flag, state = result.values
        kills = defeated[location[:2]]
        if target != 0 or not flag or state != 1 or len(kills) != 1:
            continue
        kill, = kills
        if kill.site.index >= location.index:
            continue
        entity = kill.values[0]
        for phase, link in [(entity, None), *pairs[location.file, entity]]:
            for name, bar in bars[location.file, phase]:
                by_flag[flag].append(Boss(entity, name, kill.site, location, bar, link))
    return by_flag


def _targets(entities: Iterable[dict]) -> tuple[dict[int, str], dict[int, set[str]]]:
    goods = {}
    names = defaultdict(set)
    for entity in entities:
        for field in entity["signifiers"]:
            if field.get("fmg") == "NpcName":
                for number in field["ids"]:
                    names[number].add(entity["id"])
            if (field.get("param") == "EquipParamGoods" and entity["kind"] == "item"
                    and "Remembrance" in (entity["name"].get("en") or "")):
                for number in field["rows"]:
                    if number in goods:
                        raise ValueError(f"Conflicting remembrance entities for row {number}")
                    goods[number] = entity["id"]
    if not goods:
        raise ValueError("Missing remembrance goods")
    return goods, names


def remembrances(index: EventIndex, awards: Iterable[Award], entities: Iterable[dict]) -> dict:
    goods, names = _targets(entities)
    bosses = _bosses(index)
    waits = defaultdict(list)
    for result in index.resolve(WAIT_FLAG):
        if result.caller and result.values[:3] == (0, 1, 0):
            waits[result.site].append(result)
    records = defaultdict(list)
    matched = set()
    for award in awards:
        if award.table != MAP_TABLE:
            continue
        origin = award.origin
        for item in award.items:
            if item.category != 1 or item.item not in goods:
                continue
            # A common call binds the wait and award to the same parameter buffer.
            # 等待标志和发奖指令必须来自同一次调用，才能共用参数。
            gates = [gate for gate in waits[origin.site]
                     if gate.instruction.location.index < origin.instruction.location.index]
            if len(gates) != 1 or item.count != 1 or item.weight != 1000:
                raise ValueError(f"Unverified remembrance grant at {origin.site}")
            gate, = gates
            flag = gate.values[3]
            for boss in bosses[flag]:
                if len(names[boss.name]) != 1:
                    raise ValueError(f"Ambiguous boss name row {boss.name}")
                boss_key, = names[boss.name]
                records[boss_key, goods[item.item]].append({
                    "goods": item.item, "name": boss.name, "entity": boss.entity, "flag": flag,
                    "lotRoot": award.rows[0], "lot": item.row, "slot": item.slot,
                    "defeat": boss.defeat, "write": boss.flag_write, "bar": boss.health_bar,
                    "damagePair": boss.damage_pair, "call": origin.site,
                    "wait": gate.instruction.location, "award": origin.instruction.location,
                })
                matched.add(item.item)
    if missing := sorted(goods.keys() - matched):
        raise ValueError(f"Unbound remembrance rows: {missing}")

    pairs = []
    for (boss, remembrance), sources in sorted(records.items()):
        first = sources[0]
        pairs.append({
            "boss": boss, "remembrance": remembrance, "sources": sources,
            "verification": "event_flag_lot_and_boss_bar",
            "evidence": [
                f"NpcName {first['name']} · flag {first['flag']} · "
                f"{MAP_TABLE} {first['lot']} · EquipParamGoods {first['goods']}"
            ],
        })
    return {"schema": "elden-ring-boss-remembrance-pairs@1", "records": pairs}
