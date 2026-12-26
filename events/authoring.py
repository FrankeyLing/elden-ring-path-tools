"""Project the shared index into the input format read by source investigators.
从共享事件索引导出来源核查工具所需的输入格式。
"""

import json
from pathlib import Path
from struct import iter_unpack

from .index import EventIndex, Location
from .rewards import _rows

LABELS = ("RoleParam", "ShopLineupParam", "ItemLotParam_map", "NpcParam",
          "ItemLotParam_enemy", "CharaInitParam", "EquipParamGem", "EquipParamCustomWeapon")


def local_templates(groups) -> dict[Location, int]:
    overrides = {}
    for group in groups:
        if trigger := group.get("trigger"):
            site = Location(trigger["map"], trigger["event"], trigger["instruction"])
            if site in overrides and overrides[site] != trigger["template"]:
                raise ValueError(f"Conflicting local event at {site}")
            overrides[site] = trigger["template"]
    return overrides


def dialogue_lines(talks: Path) -> dict[str, list[str]]:
    result = {
        file.relative_to(talks).as_posix(): file.read_text(encoding="utf-8").splitlines()
        for file in sorted(talks.rglob("t*.py"))
    }
    if len(result) != 365:
        raise ValueError("Expected 365 map-specific dialogue files")
    return result


def source_inputs(index: EventIndex, params: Path, talks: Path, labels: Path) -> dict:
    if len(index.sources) != 589:
        raise ValueError("Expected 589 event files in the August 2026 snapshot")
    result = {}
    for table in LABELS:
        names = json.loads((labels / f"{table}.json").read_bytes())["Entries"]
        result[table] = {row["ID"]: row["Entries"][0] for row in names if row["Entries"]}
    result["custom"] = _rows(params / "EquipParamCustomWeapon.json")
    result["talk"] = dialogue_lines(talks)
    scripts = {name: {} for name in index.sources}
    for (name, event), sequence in index.events.items():
        steps = []
        for item in sequence:
            words = [value for value, in iter_unpack("<I", item.raw)]
            steps.append([item.location.index, item.layout.name, item.values, words])
        scripts[name][event] = [steps, index.parameters[name, event]]
    result["scripts"] = scripts
    result["flags"] = {
        str(key): definition for key, definition in index.definitions.items()
        if "NpcParam" in str(definition) or "NPC Param" in str(definition)
    }
    return result
