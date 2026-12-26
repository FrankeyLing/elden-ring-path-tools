"""Resolve placements by exact scene object or scripted region.
按场景内物件名或脚本区域编号精确查找地点。
"""

from collections import defaultdict
import hashlib
import json
import math
from pathlib import Path

from scripts.snapshot_reader import within


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def scene_index(roots, sites):
    requested = defaultdict(set)
    for site in sites.values():
        requested[site["map"]].add(site["part"])
        if "actorPart" in site:
            requested[site["actorMap"]].add(site["actorPart"])
        if "convoyPoint" in site:
            requested[site["map"]].add(site["convoyPoint"])

    files = {}
    for root in roots:
        root = root.resolve(strict=True)
        for name, digest in json.loads((root / "inventory.json").read_bytes()).items():
            path = Path(name)
            if path.parent.name != "maps" or path.stem not in requested:
                continue
            # Resolve duplicate exports by edition, independent of argument order.
            # 同一场景优先用扩展版，避免传参顺序改变结果。
            rank = ("parsed-mapstudio-all", "parsed-mapstudio-all-extra2").index(path.parent.parent.name)
            prior = files.get(path.stem)
            if prior and prior[0] == rank:
                require(prior[2] == digest, f"{path.stem}: conflicting scenes")
            if not prior or rank > prior[0]:
                files[path.stem] = rank, within(root, name), digest
    result = {}
    for mid, names in sorted(requested.items()):
        if mid not in files:
            continue
        _, path, digest = files[mid]
        payload = path.read_bytes()
        require(hashlib.sha256(payload).hexdigest() == digest, f"{mid}: changed scene")
        scene = json.loads(payload)
        require(scene["source_entry"] == f"{mid}.msb.dcx", f"{mid}: unexpected scene")
        for obj in scene["parts"] + scene["regions"]:
            for key in (obj["name"], obj.get("entity_id")):
                if key in names:
                    require((mid, key) not in result, f"{mid}: duplicate {key}")
                    result[mid, key] = obj
    return result


def _distance(obj, position):
    return math.dist([obj["position"][k] for k in "xyz"], position)


def verify_object(objects, source, site_id, site):
    mid, part, target = site["map"], site["part"], site["position"]
    actor_map, actor_part = site.get("actorMap", mid), site.get("actorPart", part)
    identity = f"{source}/{actor_map}/{actor_part}".encode()
    require(site_id == "site-" + hashlib.sha256(identity).hexdigest()[:20], "source or actor changed")

    actor = objects[actor_map, actor_part]
    if "actorPosition" in site:
        require(_distance(actor, site["actorPosition"]) <= 0.001, "wrong actor position")
    if "actorId" in site:
        require(actor["entity_id"] == site["actorId"], "wrong actor number")

    obj = objects[mid, part]
    if "regionId" in site:
        require(obj["entity_id"] == site["regionId"], "wrong region number")
    if "convoyPoint" in site:
        # The moving rider appears at the event point, away from the stored model.
        # 骑兵会在事件指定的地点出现，那里与模型的初始位置有一段距离。
        obj = objects[mid, site["convoyPoint"]]
        require(obj["shape"] == "Point" and obj["name"].endswith(str(site["actorId"])), "wrong convoy")
    offset = _distance(obj, target)
    if offset <= 0.001:
        return "convoy" if "convoyPoint" in site else "exact", offset
    # A boss entrance can be inside the trigger cylinder instead of at its centre.
    # 首领入口可以落在触发圆柱内部，站位与圆心之间的距离另记。
    require(site["role"] == "bossEntrance" and obj["shape"] == "Cylinder", "wrong scene position")
    shape = obj["extra"]["shape_data"]
    center = obj["position"]
    radius = math.dist(target[::2], [center["x"], center["z"]])
    require(radius + 0.30 <= shape["Radius"] and 0 < target[1] - center["y"] < shape["Height"],
            "outside boss trigger")
    return "insideTrigger", offset
