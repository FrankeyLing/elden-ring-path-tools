"""Read map placements and event calls in the same frame as the route.
在路线坐标系中读取场景物件和事件调用。
"""
from hashlib import sha256
import json
from struct import iter_unpack


COMMON = "f4f98def2012450ede4e7235fb312fea6d4cfd0e324d59905e3d379ab48ea799"


def read_scene(path):
    raw = path.read_bytes()
    return json.loads(raw), sha256(raw).hexdigest()


def event_calls(script):
    for event in script["events"]:
        for op in event["instructions"]:
            if op["bank"] == 2000 and op["id"] in (0, 6):
                args = [n for n, in iter_unpack("<i", bytes.fromhex(op["args_hex"]))]
                yield event["id"], op["index"], op["id"], args


def scene_point(row, tile):
    x, y, z = (row["position"][axis] for axis in "xyz")
    if tile.startswith(("m60_", "m61_")):
        if not tile.endswith("_00"):
            raise ValueError("Unknown tile scale")
        x += int(tile[4:6]) * 256 + 128
        z += int(tile[7:9]) * 256 + 128
    return [x, y, z]
