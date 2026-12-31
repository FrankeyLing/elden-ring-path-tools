"""Match an arena exit to the encounter that clears its seal.
核对战场出口与解除封印的战斗是否对应。
"""

from hashlib import sha256
from math import cos, dist, radians, sin
from pathlib import Path
import re

from evidence.scene import COMMON, event_calls, read_scene, scene_point
from scripts.snapshot_reader import content_digest


def _require(ok, label):
    if not ok:
        raise ValueError(f"Invalid arena exit: {label}")


def exit_record(gap):
    """Tie both floor points to opposite sides of the signed gate.
    核对两段地面的端点是否分居登记门槛的两侧。
    """
    proof = gap["mechanism"]
    _require(gap["reason"] == "encounter_gate" and proof["kind"] == "gate"
             and proof["commonDigest"] == COMMON, "mechanism")
    gate, opening, control = proof["gate"], proof["activation"], proof["control"]
    flag = opening["args"][0]
    _require(opening["call"] == 9005800 and control["call"] in (9005811, 9005813)
             and opening["event"] == control["event"] and opening["index"] < control["index"]
             and type(flag) is int and flag > 0 and control["args"][:2] == [flag, gate["entity"]]
             and opening["args"][1] != gate["entity"], "encounter")
    # The archived gap uses the end of the approach and the start of the next leg.
    # 原件按前段终点、后段起点的顺序登记过门位置。
    points = [gap["end"], gap["start"]]
    _require(points == [proof["floorFrom"], proof["floorTo"]], "landings")
    angle = radians(gate["yaw"])
    dx, dz = cos(angle), sin(angle)
    for point, local in zip(points, proof["localPoints"], strict=True):
        x, y, z = [a - b for a, b in zip(point, gate["point"], strict=True)]
        _require(dist(local, [x * dx - z * dz, y, x * dz + z * dx]) < .00002, "placement")
    a, b = proof["localPoints"]
    _require(a[2] * b[2] < 0, "same side")
    return {"flag": flag, "gate": gate["entity"], "evidence": content_digest(proof)}


class ArenaSurvey:
    """Rebuild a signed record from the original map and event script.
    从场景和事件脚本原件重建出口凭据。
    """

    def __init__(self, maps: Path, events: Path, tile: str):
        _require(re.fullmatch(r"m\d\d(?:_\d\d){3}", tile), "map")
        self.tile = tile
        self.scene, self.scene_digest = read_scene(maps / (tile + ".json"))
        script, self.event_digest = read_scene(events / (tile + ".json"))
        _require(sha256((events / "common_func.json").read_bytes()).hexdigest() == COMMON, "common event")
        self.calls = list(event_calls(script))

    def review(self, gap):
        m = gap["mechanism"]
        _require(m["map"] == self.tile and m["sceneDigest"] == self.scene_digest
                 and m["eventDigest"] == self.event_digest, "sources")
        for event in (m["control"], m["activation"]):
            args, = [args for host, index, mode, args in self.calls
                     if host == event["event"] and index == event["index"] and mode == 6]
            _require(args[1:] == [event["call"], *event["args"]], "event arguments")
        gate = m["gate"]
        part, = [row for row in self.scene["parts"] if row["entity_id"] == gate["entity"]]
        _require(part["name"] == gate["part"] and part["rotation"]["y"] == gate["yaw"]
                 and dist(scene_point(part, self.tile), gate["point"]) < .0001, "gate")
        return exit_record(gap)
