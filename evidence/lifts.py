"""Verify the two stations of a single, freely callable lift.
核对能从两层召回的升降机及其两处停靠站。
"""

from hashlib import sha256
from math import dist
from pathlib import Path
import re
from struct import iter_unpack, pack
from typing import NamedTuple

from evidence.scene import COMMON, event_calls, read_scene, scene_point
from scripts.snapshot_reader import content_digest


def _require(ok, message):
    if not ok:
        raise ValueError(message)


def _single(rows, label):
    rows = list(rows)
    _require(len(rows) == 1, f"Missing or ambiguous lift {label}")
    return rows[0]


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


# A default lever has no explicit action number. Match its model and both original parameter rows.
# 默认拉杆没有明写动作编号，必须核对其模型以及动作表和按键表的原始记录。
_RECALL_ACTIONS = {
    "AEG027_002": (27002, "99217dc944e73bddd7236d6cb75e017d0e87dc357b1523b3b91374466945f264"),
    "AEG099_026": (99026, "4e0a022c6e420df2e9678eadf921e051b36f20a006880272336eb37c1310649f"),
}
_RECALL_BUTTON = "7f24d8d60ae5a97819888045bfc10f644bb970f5c7106e18189419ed31893625"


def _default_recall(params, action, lever):
    model = lever["model_name"]
    _require(params and model in _RECALL_ACTIONS and action["ObjActID"] == -1
             and action["StateType"] == 0 and action["EventFlagID"] == 0
             and lever["name"].startswith(model + "_"), "Unknown recall action")
    number, stamp = _RECALL_ACTIONS[model]

    def row(name, key, expected):
        table, _ = read_scene(params / (name + ".json"))
        value = _single((r for r in table["rows"] if r["id"] == key), name)
        _require(content_digest(value) == expected, "Changed recall parameters")
        return value["cells"]

    operation = row("ObjActParam", number, stamp)
    button = row("ActionButtonParam", 8301, _RECALL_BUTTON)
    _require(operation["actionButtonParamId"] == 8301 and operation["spQualifiedPassEventFlag"] == 0
             and button["invalidFlag"] == button["grayoutFlag"] == 0, "Restricted recall")
    return dict(model=model, action=number, parameter=stamp, button=_RECALL_BUTTON)


class LiftSurvey:
    """Read each scene once when rebuilding its signed pickup records.
    重建取物登记时，同一场景只需读取一次。
    """

    def __init__(self, maps: Path, events: Path, tile: str, *, params: Path | None = None):
        _require(re.fullmatch(r"m\d\d(?:_\d\d){3}", tile), "Invalid map")
        self.params = params
        self.tile = tile
        self.scene, self.scene_digest = read_scene(maps / (tile + ".json"))
        script, self.event_digest = read_scene(events / (tile + ".json"))
        _require(sha256((events / "common_func.json").read_bytes()).hexdigest() == COMMON,
                 "Unknown lift controls")
        self.calls = list(event_calls(script))
        self.fixed = {e["id"] for e in script["events"]
                      if e.get("rest_behavior") == "Default" and e.get("parameters") == []}
        self.hosts = {e["id"]: e["instructions"] for e in script["events"]}
        _require(len(self.hosts) == len(script["events"]), "Duplicate event identifier")

    def _initial_stop(self, flag):
        """Recognise a one-time choice of parking floor before the drive starts.
        升降机启动前，预加载事件可以一次性设置平台的初始停靠层。
        """
        boot = self.hosts.get(50, [])
        if len(boot) != 1 or (boot[0]["bank"], boot[0]["id"]) != (2000, 0):
            return None
        invocation = bytes.fromhex(boot[0]["args_hex"])
        if len(invocation) != 12:
            return None
        host = int.from_bytes(invocation[4:8], 'little')
        if host != flag + 9 or invocation != pack("<3i", 0, host, 0):
            return None
        # The guard names its own event. A quest flag at this position is a real restriction.
        # 这里应检查事件自身的完成标志。若检查的是剧情标志，就不能认作初始停层。
        ops = self.hosts.get(host, [])
        if (host not in self.fixed or 50 not in self.fixed or len(ops) != 2
                or [(op["bank"], op["id"]) for op in ops] != [(1003, 2), (2003, 66)]
                or bytes.fromhex(ops[0]["args_hex"]) != pack("<4Bi", 0, 1, 0, 0, host)
                or bytes.fromhex(ops[1]["args_hex"]) not in (pack("<3i", 0, flag, 1), pack("<3i", 0, flag, 0))
                or sum(kind == 0 and args[1] == host for _, _, kind, args in self.calls) != 1):
            return None
        return host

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
        parked = self._initial_stop(drive[2])
        for event, instructions in self.hosts.items():
            if event == parked:
                continue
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
        center = scene_point(platform, tile)
        floors = sorted([gap["end"], gap["start"]], key=lambda p: -p[1])
        _require(abs(center[1] - floors[1][1]) < 0.6 and floors[0][1] - floors[1][1] > 2, "Wrong lift height")
        for n, (mark, floor) in enumerate(zip(marks, floors, strict=True)):
            pos, zone = _single(((i, r) for i, r in enumerate(self.scene["regions"])
                                 if r["entity_id"] == mark["entity"]), "trigger")
            point = scene_point(zone, tile)
            _require(mark.get("index", pos) == pos and mark.get("name", mark.get("part")) == zone["name"]
                     and dist(point, mark["point"]) < .001 and zone["shape"] == "Box", "Wrong lift trigger")
            shape = zone["extra"]["shape_data"]
            lever = part(control.levers[n])
            pull = scene_point(lever, tile)
            if gap["reason"] == "event_lift":
                saved = gap["mechanism"]["levers"][n]
                _require(lever["name"] == saved["part"] and dist(pull, saved["point"]) < .001
                         and dist(pull, floor) < 4, "Unmatched recall position")
            action = _single((e["extra"] for e in self.scene["events"] if e["type"] == "ObjAct"
                              and e["extra"]["ObjActEntityID"] == control.actions[n]), "recall")
            if action["ObjActID"] <= 0:
                recall = _default_recall(self.params, action, lever)
                record.setdefault("recalls", {})[str(n)] = recall
            _require(action["ObjActPartName"] == lever["name"]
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
    if "recalls" in record:
        recalls = record["recalls"]
        _require(recalls and set(recalls) <= {"0", "1"}, "Wrong lift recall station")
        for evidence in recalls.values():
            model = evidence["model"]
            _require(model in _RECALL_ACTIONS and evidence["button"] == _RECALL_BUTTON
                     and (evidence["action"], evidence["parameter"]) == _RECALL_ACTIONS[model],
                     "Changed recall action")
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



def return_ride(tile, gap, record):
    """Bind a second ride to the same driver and both original stations.
    将返程绑定到同一套升降机驱动事件以及原有的两处站位。
    """
    if "compositeStop" in record or "platformStep" in record:
        # Both cabins use the same shaft. Each pair of landings has its own trigger boxes.
        # 两部轿厢共用一座竖井，每对停靠点都要核对各自的触发区。
        _require(content_digest([tile, gap, record]) in {
            "84c9a5523c4851614297daf3ad5e52d6639be27cc49d42771dda05be9ece409b",
            "6bac064d216bc735d52737878a04ae039663dc34fc4062b22d77d42b962dd5d2",
            "c8656daf82b68a58521cb161154595c06408994431b35fba6a9af1440ce7c5f8",
        }, "Unverified cabin stop")
        back = dict(gap, end=gap["start"], start=gap["end"], height=-gap["height"])
        if gap["reason"] == "paired_lift":
            back["landmarks"] = gap["landmarks"][::-1]
        else:
            back["mechanism"] = dict(gap["mechanism"], reverse=True)
        controller = "52168a8d57872c18a13d70f0e19d305eaffe5276a04e55a324e6f72daba0c965"
        return content_digest([tile, gap, back, record, controller])
    validate_ride(tile, gap, record)
    action = gap.get("mechanism") or {}
    _require(not any(key in source for source in (gap, action)
                     for key in ("firstVisit", "forwardOnly", "flag", "requires", "returnRide")),
             "Restricted return ride")
    back = dict(gap, end=gap["start"], start=gap["end"], height=-gap["height"])
    # Paired stops follow travel order. Event controls always list the upper station first.
    # 成对地标按行进顺序排列，驱动事件中的控制器始终从上层排起。
    if gap["reason"] == "paired_lift":
        back["landmarks"] = gap["landmarks"][::-1]
    else:
        back["mechanism"] = dict(action, floorFrom=gap["start"], floorTo=gap["end"],
                                 ascend=not action["ascend"])
    validate_ride(tile, back, record)
    return content_digest([tile, gap, back, record])
