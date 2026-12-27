"""Replay the ruins, the cliffside and the four jumps with deliberate disruptions.
用荒废废墟、史东薇尔断崖和四次跳跃检查错误能否被检出。
"""

import argparse
from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from cartography.geometry.objects import require

from .actions import describe
from .catalog import _check_source, _read, _route
from .returning import return_route
from .terrain import read_faces, verify_corridor


def reject(operation, message):
    try:
        operation()
    except ValueError as exc:
        if message in str(exc):
            return
        raise
    raise AssertionError(message)


def _shelf(route, site):
    actual = describe(route, site, "M10")
    actions = actual["actions"]
    require([a["kind"] for a in actions] == ["jump"] * 4, "four jumps required")
    points = [a["depart"] for a in actions] + [actions[-1]["arrive"]]
    require(points == [
        [13167.125, -9.5184, 10055.673], [13166.405, -9.1087, 10060.473],
        [13165.445, -8.7106, 10065.273], [13168.805, -8.7187, 10068.873],
        [13173.365, -9.1416, 10070.553],
    ], "changed rock")
    require(22.5 < actions[2]["degrees"] < 67.5, "missing northeast jump")
    wording = deepcopy(route)
    third = wording["receipt"]["interaction"]["support"]["floors"][2]
    old = third["action"]
    third["action"] = old.replace("朝东北助跑", "向东北助跑")
    require(old != third["action"] and actual == describe(wording, site, "M10"), "wording changed identity")

    broken = deepcopy(route)
    move = broken["receipt"]["interaction"]["support"]["floors"][2]
    move["from"], move["to"] = move["to"], move["from"]
    reject(lambda: describe(broken, site, "M10"), "broken landing")
    moved = deepcopy(route)
    support = moved["receipt"]["interaction"]["support"]["floors"]
    support[0]["to"][1] += 0.5
    reject(lambda: describe(moved, site, "M10"), "broken landing")
    return actual


def _ruins(route, site):
    actual = describe(route, site, "M00")
    require([a["kind"] for a in actual["actions"]] == ["forsakenImp", "threshold", "forsakenGate"],
            "missing door")
    require(actual["actions"][0]["evidence"]["stoneswordKeys"] == 1, "wrong key count")
    require(actual["target"]["object"] == 1047401610 and actual["target"]["lot"] == 1047400910,
            "wrong chest")
    require(actual["landmarks"][-1]["at"][2] == 4, "wrong room")
    broken = deepcopy(route)
    broken["receipt"]["gaps"].pop()
    reject(lambda: describe(broken, site, "M00"), "missing transition")

    def compare(candidate, layer="M00"):
        require(describe(candidate, site, layer) == actual, "different action evidence")

    reject(lambda: compare(route, "M01"), "different action")
    wrong_object = deepcopy(route)
    wrong_object["receipt"]["interaction"]["bindings"][site]["object"] += 1
    reject(lambda: compare(wrong_object), "different action")
    wrong_floor = deepcopy(route)
    steps = wrong_floor["guide"]["steps"]
    steps[0][2], steps[-1][2] = steps[-1][2], steps[0][2]
    reject(lambda: compare(wrong_floor), "different action")
    return actual


def _trace_failures(faces, twinblade, stone):
    def check(route):
        verify_corridor(faces, route["parts"][0], route=route)

    moved = deepcopy(twinblade)
    part = moved["parts"][0]
    index = part["trace"].index(part["points"][1])
    part["points"][1][1] += 1000
    reject(lambda: check(moved), "point outside ordered trace")
    part["trace"][index] = part["points"][1]
    reject(lambda: check(moved), "trace missed crossing")

    swapped = deepcopy(stone)
    points = swapped["parts"][0]["points"]
    points[1], points[2] = points[2], points[1]
    reject(lambda: check(swapped), "point outside ordered trace")
    reject(lambda: check(dict(stone, trace=stone["trace"][:-1])), "wrong trace size")
    reject(lambda: check(dict(twinblade, trace=part["trace"])), "ambiguous route trace")


def verify(data, audit, terrain, scenes, result):
    summary = json.loads((audit / "summary.json").read_bytes())
    routes = json.loads(_read(audit / "routes.json", summary["reports"]["routes.json"]))
    index = json.loads(_read(data / "walk-index.json", summary["inputs"]["walk-index"]))
    version = summary["snapshotId"]

    def read(key):
        return _route(data, key, routes[key], version)

    stone, sword = read("walk-50ba3ee51f9121"), read("walk-716a2cb91ce4d9")
    stone_id = "site-6b49dea6703f178cedc2"
    sword_id = "site-24b1ad210cc0d6442499"
    require(index["partialSites"][stone_id] == stone["id"] and index["partialSites"][sword_id] == sword["id"]
            and all(index["transfer"][r["id"]] == "recorded" for r in (stone, sword)),
            "wrong reward site")
    shelf = _shelf(stone, stone_id)
    ruins = _ruins(sword, sword_id)
    registry = json.loads(scenes.read_bytes())["scenes"]
    exile = read(registry["exile"]["routeId"])
    original = _route(data, "exile", registry["exile"]["legacySha256"], version)
    source = registry["exile"]
    raw = json.loads(_read(data / "player-sources.json", summary["inputs"]["player-sources"]))
    changed = deepcopy(raw["sources"][source["sourceId"]])
    changed["rewards"] = [r for r in changed["rewards"] if r["item"] != source["entity"]]
    entry = json.loads(_read(data / "player-guide.json", summary["inputs"]["player-guide"]))["guides"]["exile"]
    reject(lambda: _check_source("exile", entry, source, changed, source, original, exile), "wrong reward")
    gelmir = read(registry["gelmir"]["routeId"])
    twinblade = read(registry["twinblade"]["routeId"])
    current = [stone, sword, exile, gelmir, twinblade]
    faces = read_faces(terrain, [*current, original])
    for route in current:
        for part in route["parts"]:
            verify_corridor(faces, part, route=route)
    for part in original["parts"] + original["returnParts"]:
        verify_corridor(faces, part, route=None)
    _trace_failures(faces, twinblade, stone)
    wall = deepcopy(sword["parts"][0])
    del wall["faces"][1:4]
    reject(lambda: verify_corridor(faces, wall, route=None), "disconnected faces")
    back = return_route(faces, exile, original)
    require(back["parts"][-1]["points"][-1] == exile["parts"][0]["points"][0], "wrong return")
    reject(lambda: return_route(faces, gelmir, original), "one-way transfer")
    with TemporaryDirectory() as temp:
        folder = Path(temp)
        (folder / "inventory.json").write_bytes((terrain / "inventory.json").read_bytes())
        tile, = sword["sources"]
        (folder / tile).write_bytes(b"damaged")
        for sample in (sword, dict(sword, parts=[sword["parts"][0]])):
            reject(lambda: read_faces(folder, [sample]), "corrupt terrain")
    output = json.loads((result / "summary.json").read_bytes())
    ledger = _read(result / "migrations.jsonl", output["files"]["migrations.jsonl"])
    rows = {r["legacyId"]: r for r in map(json.loads, ledger.splitlines())}
    require(rows.keys() == registry.keys() and len(rows) == 100, "missing migration")
    require(len({r["siteId"] for r in rows.values()}) == 100, "repeat location")
    require(len({r["routeId"] for r in rows.values()}) == 100, "repeat route")
    require(len(rows["gelmir"]["retiredSeams"]) == 5, "old crossings not identified")
    require(sum(r["reason"] == "origin" for k, r in rows.items() if k.startswith("walk-")) == 4,
            "missing origin changes")
    changed = [r for k, r in rows.items() if k.startswith("walk-") and r["oldOrigin"] == r["origin"]
               and r["differenceMeters"] != 0]
    require(len(changed) == 63, "wrong number of changed routes")
    records = json.loads(_read(result / "featured.json", output["files"]["featured.json"]))["guides"]
    require(records["exile"]["return"] == [p["points"] for p in back["parts"]], "wrong return route")
    for key, row in rows.items():
        require(row["siteId"] == records[key]["siteId"] == registry[key]["siteId"], "wrong site")
        require(row["memberOrder"] == list(records[key]["members"]), "wrong reward order")
    print(json.dumps({"migrations": len(rows), "returnParts": len(back["parts"]),
                      "jumps": len(shelf["actions"]), "ruins": len(ruins["actions"])}))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("data", "audit", "terrain", "scenes", "result"):
        parser.add_argument("--" + key, type=Path, required=True)
    verify(**vars(parser.parse_args()))
