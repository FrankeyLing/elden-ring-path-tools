"""Track the source and exact boundaries of each item award.
保留每次发奖的来源与掉落表边界。
"""

from collections.abc import Container, Iterator
from dataclasses import dataclass
from pathlib import Path
import json

from .index import EventIndex, Resolution

LOT, SHARED_LOT, DIRECT, TUTORIAL = (2003, 4), (2003, 36), (2003, 43), (2007, 15)
MAP_TABLE, ENEMY_TABLE = "ItemLotParam_map", "ItemLotParam_enemy"


def lot_chain(root: int, rows: Container[int], roots: Container[int]) -> tuple[int, ...]:
    end = root
    while end in rows and (end == root or end not in roots):
        end += 1
    return tuple(range(root, end))


def _rows(path: Path) -> dict[int, dict]:
    data = json.loads(path.read_bytes())["rows"]
    rows = {row["id"]: row["cells"] for row in data}
    if len(rows) != len(data):
        raise ValueError(f"Duplicate parameter rows in {path.name}")
    return rows


def object_roots(params: Path, maps: Path) -> dict[str, set[int]]:
    roots = {MAP_TABLE: set(), ENEMY_TABLE: set()}
    for cells in _rows(params / "NpcParam.json").values():
        for field, table in (("itemLotId_enemy", ENEMY_TABLE), ("itemLotId_map", MAP_TABLE)):
            if cells[field] > 0:
                roots[table].add(cells[field])
    treasures = set()
    for path in sorted(maps.glob("*.json")):
        for event in json.loads(path.read_bytes())["events"]:
            if event["type"] == "Treasure" and event["extra"]["ItemLotID"] > 0:
                treasures.add(event["extra"]["ItemLotID"])
    if not treasures or not roots[ENEMY_TABLE]:
        raise ValueError("Missing enemy or map award roots")
    roots[MAP_TABLE].update(treasures)
    return roots


@dataclass(frozen=True, slots=True)
class LotItem:
    row: int
    slot: int
    category: int
    item: int
    count: int
    weight: int


@dataclass(frozen=True, slots=True)
class Award:
    origin: Resolution
    status: str
    table: str | None = None
    rows: tuple[int, ...] = ()
    items: tuple[LotItem, ...] = ()


def rewards(index: EventIndex, params: Path, *, object_roots: dict[str, set[int]]) -> Iterator[Award]:
    tables = {name: _rows(params / f"{name}.json") for name in (MAP_TABLE, ENEMY_TABLE)}
    grants = list(index.resolve(LOT, SHARED_LOT))
    # An award or another object's root starts a new chain, even in adjacent rows.
    # 另一事件或对象引用的起始行会切断当前序列，即使两行编号相邻。
    event_roots = {r.values[0] for r in grants if r.values[0] and r.values[0] > 0}
    boundaries = {table: object_roots[table] | event_roots for table in tables}
    for origin in grants:
        root = origin.values[0]
        if not root:
            yield Award(origin, "missing_caller" if root is None else "zero_lot")
            continue
        matches = [name for name, rows in tables.items() if root in rows]
        if len(matches) != 1:
            yield Award(origin, "ambiguous_table" if matches else "missing_row")
            continue
        table, = matches
        rows = tables[table]
        chain = lot_chain(root, rows, boundaries[table])
        items = []
        for number in chain:
            row = rows[number]
            for slot in range(1, 9):
                item = row[f"lotItemId{slot:02}"]
                category = row[f"lotItemCategory{slot:02}"]
                if item > 0 and category > 0:
                    items.append(LotItem(number, slot, category, item, row[f"lotItemNum{slot:02}"],
                                         row[f"lotItemBasePoint{slot:02}"]))
        yield Award(origin, "lot" if items else "empty_lot", table, chain, tuple(items))
    for origin in index.resolve(DIRECT):
        # Item types on direct grants have a different numbering from lot slots.
        # 直接发放物品的类型编号与掉落表栏位的类型编号不同。
        if None in origin.values[:2]:
            yield Award(origin, "missing_caller")
        else:
            yield Award(origin, "missing_flag" if None in origin.values else "direct")
