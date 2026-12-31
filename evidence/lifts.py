"""Verify the two stations of a single, freely callable lift.
核对能从两层召回的升降机及其两处停靠站。
"""

from hashlib import sha256
from math import dist
import json
from pathlib import Path
import re
from struct import iter_unpack
from typing import NamedTuple


# In these common events the last motion argument gates boarding at both stops.
# 这组公共事件用驱动调用的最后一个参数限制两层登梯。
COMMON = "f4f98def2012450ede4e7235fb312fea6d4cfd0e324d59905e3d379ab48ea799"


def _require(ok, message):
    if not ok:
        raise ValueError(message)


def _single(rows, label):
    rows = list(rows)
    _require(len(rows) == 1, f"Missing or ambiguous lift {label}")
    return rows[0]


def _read(path):
    raw = path.read_bytes()
    return json.loads(raw), sha256(raw).hexdigest()


def _calls(script):
    for event in script["events"]:
        for op in event["instructions"]:
            if op["bank"] == 2000 and op["id"] in (0, 6):
                args = [n for n, in iter_unpack("<i", bytes.fromhex(op["args_hex"]))]
                yield event["id"], op["index"], op["id"], args


def _point(row, tile):
    x, y, z = (row["position"][axis] for axis in "xyz")
    if tile.startswith(("m60_", "m61_")):
        _require(tile.endswith("_00"), "Unknown tile scale")
        x += int(tile[4:6]) * 256 + 128
        z += int(tile[7:9]) * 256 + 128
    return [x, y, z]


def _stops(gap):
    going_up = gap["start"][1] > gap["end"][1]
    if gap["reason"] == "paired_lift":
        marks = gap["landmarks"]
        _require(len(marks) == 2 and all(m["kind"] == "lift" for m in marks), "Invalid station pair")
        upper, lower = reversed(marks) if going_up else marks
        _require(upper["map"] == lower["map"] and upper["digest"] == lower["digest"], "Mixed maps")
        return upper["map"], upper["digest"], [upper, lower]
    m = gap.get("mechanism", {})
    _require(gap["reason"] == "event_lift" and m.get("kind") == "lift" and m["ascend"] is going_up
             and m["floorFrom"] == gap["end"] and m["floorTo"] == gap["start"], "Wrong lift action")
    return m["map"], m["sceneDigest"], m["ends"]


class _Drive(NamedTuple):
    """Decode the common event once. Its upper and lower controls are interleaved.
    公共事件交错记录两层的拉杆和操作编号，统一在此解读参数。
    """
    platform: int
    levers: tuple[int, int]
    actions: tuple[int, int]
    setup: list[int]

    @classmethod
    def parse(cls, args, stations):
        _require(len(args) == 15 and args[:2] == [0, 90005500] and args[-1] == 0
                 and args[10:12] == stations and len(set(args[5:12])) == 7
                 and all(type(v) is int and v > 0 for v in args[5:12]), "Locked or mismatched lift")
        platform, top, pull_top, bottom, pull_bottom = args[5:10]
        return cls(platform, (top, bottom), (pull_top, pull_bottom), [*args[2:7], bottom, args[12]])


class LiftSurvey:
    """Read each scene once when rebuilding its signed pickup records.
    重建取物登记时，同一场景只需读取一次。
    """

    def __init__(self, maps: Path, events: Path, tile: str):
        _require(re.fullmatch(r"m\d\d(?:_\d\d){3}", tile), "Invalid map")
        self.tile = tile
        self.scene, self.scene_digest = _read(maps / (tile + ".json"))
        script, self.event_digest = _read(events / (tile + ".json"))
        _require(sha256((events / "common_func.json").read_bytes()).hexdigest() == COMMON,
                 "Unknown lift controls")
        self.calls = list(_calls(script))
        self.hosts = {e["id"]: e["instructions"] for e in script["events"]}
        _require(len(self.hosts) == len(script["events"]), "Duplicate event identifier")

    def _controls(self, stations):
        host, index, _, drive = _single(
            (c for c in self.calls if c[2] == 6 and c[3][1] == 90005500 and c[3][10:12] == stations), "drive")
        control = _Drive.parse(drive, stations)
        # The constructor must start the actual driver without passing through another lock.
        # 初始化事件须直接启动驱动，且在目标调用前不能经过额外门禁。
        _single((c for c in self.calls if c[0] == 0 and c[2] == 0 and c[3][1] == host), "host")
        _require(all(op["bank"] == 2000 and op["id"] == 6 for op in self.hosts[host][:index]),
                 "Conditional lift driver")
        init = [0, 90005501, *control.setup]
        _, start, _, _ = _single((c for c in self.calls if c[0] == 0 and c[2] == 6 and c[3] == init), "setup")
        devices = set(drive[2:4] + drive[5:14])
        _require(all((e, i) in {(0, start), (host, index)} or not devices.intersection(args[2:])
                     for e, i, _, args in self.calls), "Additional lift controls")
        for instructions in self.hosts.values():
            initial = False
            for op in instructions:
                if (op["bank"], op["id"]) == (1003, 2) and op["args_hex"].lower() == "0001020000000000":
                    initial = True
                    continue
                if op["bank"] == 2000 and op["id"] in (0, 6):
                    initial = False
                    continue
                words = [v for v, in iter_unpack("<i", bytes.fromhex(op["args_hex"]))]
                # A first-load initializer can park the platform without locking either call lever.
                # 初次加载时只设置平台停靠层的指令不会锁住两侧的召回拉杆。
                initial = initial and (op["bank"], op["id"]) == (2003, 66)
                if initial and words in ([0, drive[2], 0], [0, drive[2], 1]):
                    continue
                _require(not devices.intersection(words), "Separate lift condition")
        return control, dict(drive=drive, host=host, index=index, setup=start, event=self.event_digest)

    def review(self, gap):
        tile, digest, marks = _stops(gap)
        _require(tile == self.tile and digest == self.scene_digest, "Wrong lift scene")
        stations = [m["entity"] for m in marks]
        control, record = self._controls(stations)

        def part(entity):
            return _single((p for p in self.scene["parts"] if p["entity_id"] == entity), "part")

        platform = part(control.platform)
        center = _point(platform, tile)
        floors = sorted([gap["end"], gap["start"]], key=lambda p: -p[1])
        _require(abs(center[1] - floors[1][1]) < 0.6 and floors[0][1] - floors[1][1] > 2, "Wrong lift height")
        for n, (mark, floor) in enumerate(zip(marks, floors, strict=True)):
            pos, zone = _single(((i, r) for i, r in enumerate(self.scene["regions"])
                                 if r["entity_id"] == mark["entity"]), "trigger")
            point = _point(zone, tile)
            _require(mark.get("index", pos) == pos and mark.get("name", mark.get("part")) == zone["name"]
                     and dist(point, mark["point"]) < .001 and zone["shape"] == "Box", "Wrong lift trigger")
            shape = zone["extra"]["shape_data"]
            lever = part(control.levers[n])
            pull = _point(lever, tile)
            if gap["reason"] == "event_lift":
                saved = gap["mechanism"]["levers"][n]
                _require(lever["name"] == saved["part"] and dist(pull, saved["point"]) < .001
                         and dist(pull, floor) < 4, "Unmatched recall position")
            action = _single((e["extra"] for e in self.scene["events"] if e["type"] == "ObjAct"
                              and e["extra"]["ObjActEntityID"] == control.actions[n]), "recall")
            _require(action["ObjActPartName"] == lever["name"] and action["ObjActID"] > 0
                     and abs(pull[1] - floor[1]) < .6 and dist(pull, floor) < 8, "Wrong recall lever")
            _require(point[1] <= floor[1] <= point[1] + shape["Height"]
                     and dist(center[::2], point[::2]) < min(shape["Width"], shape["Depth"])/2
                     and dist(floor, point) < (4.401 if gap["reason"] == "paired_lift" else 7),
                     "Landing outside shaft")
        validate_ride(tile, gap, record)
        return record


def validate_ride(tile, gap, record):
    """Bind a reviewed controller to this exact departure and landing during packing.
    制包时把已复核的驱动事件与本次登梯和离梯的站位逐一对应。
    """
    scene, digest, marks = _stops(gap)
    control = _Drive.parse(record["drive"], [m["entity"] for m in marks])
    _require(tile == scene and re.fullmatch("[a-f0-9]{64}", digest)
             and re.fullmatch("[a-f0-9]{64}", record["event"]) and record["host"] > 0
             and all(type(record[k]) is int and record[k] >= 0 for k in ("host", "index", "setup"))
             and not any(k in gap for k in ("frameOffset", "fromMap", "toMap", "surfaceCheck", "portal")),
             "Changed lift registration")
    high, low = sorted((gap["end"], gap["start"]), key=lambda point: -point[1])
    _require(high[1] - low[1] > 2 and abs(gap["height"] - (gap["start"][1] - gap["end"][1])) < .01
             and abs(gap["distance"] - dist(low, high)) < .01
             and abs(gap["horizontal"] - dist(low[::2], high[::2])) < .01, "Changed lift height")
    if gap["reason"] == "paired_lift":
        _require(not gap.get("mechanism") and all(dist(p, m["point"]) < 4.401
                 for p, m in zip((high, low), marks, strict=True)), "Changed lift stop")
    else:
        m = gap["mechanism"]
        _require(m["eventDigest"] == record["event"] and m["commonDigest"] == COMMON
                 and m["platform"]["entity"] == control.platform
                 and tuple(p["entity"] for p in m["levers"]) == control.levers
                 and tuple(m["actions"]) == control.actions and m["control"] == {
                     "index": record["setup"], "event": 0, "call": 90005501,
                     "args": control.setup}, "Unmatched lift event")
