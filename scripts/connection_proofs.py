"""Bind optional junctions to their audited walks before packing.
装包前核对岔路口证据、原始路线和可用的行走方向。
"""

from hashlib import sha256
from itertools import accumulate, pairwise
from math import dist
import json
from pathlib import Path
import re

from evidence.lifts import return_ride
from scripts.pickup_approvals import CAVE_SLOPE
from scripts.pickup_arcade import check_arcade, check_descent
from scripts.snapshot_reader import content_digest, within


def _require(condition, message):
    if not condition:
        raise ValueError(f"Junction: {message}")


def space(file):
    return "m" + file[1:3] if file[1:4] in ("60_", "61_") else "m" + file[1:12]


def object_floor(file, tile):
    """Bind collision geometry to its scene even on a continuous outdoor map.
    户外地图即使连片，碰撞面也须绑定到所在场景。
    """
    _require(isinstance(tile, str) and re.fullmatch(r"m[0-9]{2}(?:_[0-9]{2}){3}", tile),
             "missing object floor")
    embedded = re.match(r"[hl]([0-9]{2}(?:_[0-9]{2}){3})(?=[_.])", file)
    _require(not embedded or tile == "m" + embedded[1], "object belongs to another tile")
    return tile


def crossing_floor(trace, index):
    if "arcade" in trace["parts"][index]:
        check_descent(trace, index)
        return "m60"
    file = trace["parts"][index]["faces"][0][0]
    if not file.startswith(("aeg", "h", "l")):
        return space(file)
    receipt = trace["receipt"]
    tiles = receipt.get("partMaps")
    _require(isinstance(tiles, list) and len(tiles) == len(trace["parts"]), "missing crossing tile")
    _require(tiles[0] == receipt["map"] and tiles[-1] == receipt["endMap"], "wrong crossing tiles")
    return object_floor(file, tiles[index])


def walk_meters(parts):
    """Round each continuous span separately, excluding the actions between floors.
    各段按实际折线长度分别取整，换层动作不计入步行距离。
    """
    return sum(int(sum(dist(a, b) for a, b in pairwise(part["points"])) + 0.5) for part in parts)


def walk_relief(parts, links):
    """Measure the highest and lowest public points in the first span's height frame.
    将公开路点换算到首段的高度基准，再计算全程高差。
    """
    # A frame change shifts all subsequent spans, including those after a second lift.
    # 每次换图的原点差都会延续到后续路段，多次换乘时须逐段累计。
    offsets = accumulate((link.get("offsetY", 0) for link in links), initial=0)
    low = high = parts[0]["points"][0][1]
    for part, offset in zip(parts, offsets, strict=True):
        heights = [point[1] for point in part["points"]]
        low = min(low, min(heights) - offset)
        high = max(high, max(heights) - offset)
    return round(round(high - low, 4))


def _check_stands(gap, departure, landing, *, destination_frame=False):
    """Compare both walk endpoints in the coordinate frame of the recorded action.
    将步道两端换算到动作记录所在的坐标系，再逐点核对。
    """
    left, right = gap["end"], gap["start"]
    if "frameOffset" in gap:
        # The offset maps departure coordinates to arrival coordinates. Only one side moves.
        # 偏移量从出发地图指向到达地图，只换算动作所在地图之外的站位。
        shift = gap["frameOffset"]
        if destination_frame:
            left = [round(value + delta, 4) for value, delta in zip(left, shift, strict=True)]
        else:
            right = [round(value - delta, 4) for value, delta in zip(right, shift, strict=True)]
    _require(departure == left and landing == right, "action does not match walk endpoints")


# Each digest covers one exact gap and its independent return sweep on both collision layers.
# 每份摘要锁定一次跳跃及其反向轨迹在两档碰撞模型上的复测结果。
_LEDGE_RETURNS = {
    "f342096784b608a1cd98cc6e122d49bff6c2d66ddc204f1dc5a7c9fc513421a2",
    "7b60685e7536f7e2488bb4e0c2ec8b63288094941a6a2bc7c691350617f261f3",
    "121b73e37a1fd25473d810e196ac6af6f7c70754be355781cd778b961e1f7b55",
    "d5e3a2038b7d740ad1886b745372672df45b3172d27b6958ff14e44b4d005d8f",
    "47c615f09825cbc525b838ecba4990cbf6a222e6e94dfa884a341f39d0b9fbd7",
    "54ee5651bbac9c5f7877bc8ae631827cc37b29766e51582f2a3db2c0224b9e3d",
    "069c8b855f70b6ed58f5e5ee63255f65ef356d217c5be2599e526b4529192377",
    "99b88351ccf864f55d5e2d1b05e3381b66135a53636cf8e3fc967275f707a04d",
    "7047b18b12fe83456d05140fd8d58e25f490f41341461d2e2b8aab123db74c05",
    "3ef33b2965670dd55b7e1842401e4bfbde7970dbb1ed97cf022a73cd734b2d25",
    "be2a165657a79f4dd26b44ca0ed73a2305f5116c3b7df78b9e6116171e8266d1",
    "debf333b9e331bbd2d3b83ebd826a19f5a708c0fc92641bcc7c811168fdac6ca",
    "f39c91259e4bcc63f3e3840623f67bc51be13a55f5710493a0f6c6c84ceccaeb",
    "084f37a11cf9b773549a41114eeea45f25c47c5bf99eda871d3c3ff2e38164ca",
    "3e76fa9c76ade834b2a856871256cdd7479380714c37bb0b0631cf6119278e8e",
    "f054248152cd6c332d84ecff587f82e66e312e092f2f69deab56925cfad8e01e",
    "5ed6c6e34c922ddb79697890501bb2afac35523de61f3c12c2b54dbddaddc4ba",
    "81485f1f9cd855c4e227a2a4ecc9eeed0fb97f042f17267f3ef89f50eecbc6a5",
    "97bdd14327f8e5b886f727a7f1331d905627477fcbfb7d8e3558c0be928fbb93",
    "f065c41edb3184533d866345bb8844be8fe90d651ebf086229feebc75276da93",
    "6c74a910c5b5d183d84ee80afefc5d8e89cdedcca11f7a6a26c58e7622423fef",
    "84ce6a2aac9d973d464f1a97fb0196709311082a79e3a221429738f494334d3e",
    "afe9cf47a5334853c6025f9bc92240343383b9d5fe3e7a5fc26295b75be0b2cc",
    "9612e6798f0eb34ee6955ee8aa954abb0c75bdcfbe8c887ca6c60f4be4707b2c",
    "d9366ba908a8d58d0544b986f3cf78c84b6f0c458e47b9a0c9c312e6abf3609a",
    "1f9fe7983c52cca5c5d1e4f054cb3a68f305ead7226f58ee4a8699b5c1c48ac7",
}


# Both crypt approaches share a doorway but carry different instructions.
# 两条墓道共用同一扇门，指引不同，所以要分别核对原始动作。
_THRESHOLD_RETURNS = {
    "04c303d0444172e77a72afc55d3ced93ac000fcdedd84e12086956fd905ebbb1",
    "278ddfc6a4829fb725857ae5f9ee3555d67d0be0a4122628e49941f923409b3c",
    "a4fc17e4208f0670270335b455f02e959efae040cd80bf3b77806c2a8442ca8c",
    "b0302492b8c09ff7f3a1a5751e3f1e6fbd5c47d98588d6aa992485906f739c79",
    "8380b2157113011ddc218ed6c4ddc5ff677cea74da7bdd819ba6fa743e6df97f",
    "3588475b11e2cc6535c65a95b46597140e94659325fa6b765f391865ffce266e",
    "4e7fde57783645c56d252fc119189aa6a9f977070cf06f55725aaeebf8757659",
    "6a24816615137fd8b9f48055a5dda11acb509a37a3029216dee3be0c0ddd57b9",
    "a77d2a0c13353463512f8d30de79cbcd48884535bb67909a9ae88c4aee746b9c",
    "c2ba26c4adf3ce07863b4b346141a46e30ea62c63cb044139e21a5116b304f10",
    "ea69893b63711a64dae0f72c8ba1739b9d594d135162a33771d657954e2a1e5f",
}


# Each signature pairs a complete outward crossing with its return survey and victory event.
# 每份摘要同时绑定去程穿门动作、返程测量和战斗胜利事件。
_ARENA_RETURNS = {
    "dc5b58721eba20983fdcf7550cfdca1a92f1568d0503d15c613761536d5c7110",
    "3f5efa37bcaf6577cf4c2b1fec52edd359a4e8a6fbaafa66910128e6bb8587de",
    "83713700fe6cbff4c6c59bd540ae803b1f0b454228dc8e27ec0e5a5edf411ab0",
    "8f3ab369cda2aea872970099be87bd63fa7c612f91f45c234fde2f0fd2c25d8a",
    "a46edc962976ee7d71c9349eb295e7078ae0142131d239937148864c13863b28",
}


def transfer(gap, left, right, *, reversible_seam=False):
    """Count the walk on each floor and keep the intervening action separate.
    距离按各层实际折线统计，跨层动作单独标记。
    """
    kind = gap["reason"]
    _require(gap["end"] == left and gap["start"] == right, "wrong direction")
    offset = gap.get("frameOffset", (0, 0, 0))[1]
    rise = round(right[1] - left[1] - offset, 4)
    reverse = False
    action = gap.get("mechanism") or {}
    if action.get("kind") in ("lift", "towerLift", "royalLift"):
        # The landings may use different vertical origins. Verify the signed travel after conversion.
        # 两端可能使用不同的高度原点。要先换算高度，再核对运行方向。
        _require(kind == "event_lift" and rise != 0 and action.get("ascend") is (rise > 0),
                 "wrong lift direction")
    if action.get("kind") == "lift":
        _check_stands(gap, action.get("floorFrom"), action.get("floorTo"),
                      destination_frame="toMap" in gap and action.get("map") == gap["toMap"])
    stones = gap.get("stones") or {}
    if stones.get("kind") == "leap":
        legs = stones.get("legs")
        _require(kind == "stone_steps" and isinstance(legs, list) and legs and isinstance(legs[-1], dict),
                 "missing jump landing")
        _check_stands(gap, stones.get("departure"), legs[-1].get("point"))
    if kind == "native_transfer":
        link = gap["transition"]
        # A safe drop can end below the player's reach even if both navigation edges are enabled.
        # 两端的导航边都启用时，玩家从下方也可能跳不回原站位。
        forward_only = gap.get("forwardOnly", False)
        _require(type(forward_only) is bool, "invalid transfer direction")
        reverse = (not forward_only and link["flags"] == [20, 20]
                   and abs(link["arrival"][1] - link["depart"][1]) < 4.8)
    elif kind == "map_edge":
        reverse = reversible_seam
    else:
        _require(kind in {"ladder", "stone_steps", "switch_door", "encounter_gate", "spirit_spring",
                           "portal", "paired_lift", "event_lift", "different_level", "separate_floor"},
                 "unknown transfer")
    if "returnLeap" in gap:
        action = gap.copy()
        stamp = action.pop("returnLeap")
        _require(content_digest([action, stamp]) in _LEDGE_RETURNS, "unverified ledge return")
        reverse = True
    if "returnThreshold" in gap:
        action = gap.copy()
        stamp = action.pop("returnThreshold")
        _require(content_digest([action, stamp]) in _THRESHOLD_RETURNS, "unverified doorway return")
        reverse = True
    if "returnSlope" in gap:
        action = gap.copy()
        stamp = action.pop("returnSlope")
        _require(content_digest([action, stamp]) == CAVE_SLOPE, "unverified cave slope")
        reverse = True
    if "returnArena" in gap:
        action = gap.copy()
        stamp = action.pop("returnArena")
        _require(content_digest([action, stamp]) in _ARENA_RETURNS, "unverified arena return")
        reverse = True
    row = {"kind": kind, "forward": kind not in ("different_level", "separate_floor"),
           "reverse": reverse, "meters": 0, "rise": rise}
    if offset:
        row["offsetY"] = offset
    return row


def load_connections(folder: Path, source: Path, registries, map_digest):
    folder = folder.resolve(strict=True)
    summary = within(folder, "summary.json").read_bytes()
    report = json.loads(summary)
    index = registries["walk-index"]
    grace = registries["grace-walks"]
    current = sha256(within(source, "data/grace-walks.json").read_bytes()).hexdigest()
    _require(report["snapshotId"] == index["snapshotId"] == grace["snapshotId"]
             and report["mapAudit"] == map_digest and report["graces"] == current, "incompatible edition")
    expected = index["routes"].keys() | index["partialRoutes"].keys() | grace["routes"].keys()
    records = {}
    digest = sha256()
    with within(folder, "connections.jsonl").open("rb") as stream:
        for line in stream:
            digest.update(line)
            row = json.loads(line)
            key = row["routeId"]
            _require(key not in records and key in expected, f"unknown or duplicate route {key}")
            records[key] = row
    _require(report["connections"] == digest.hexdigest(), "changed report")
    _require(records.keys() == expected and len(records) == report["counts"]["routes"], "missing route")
    return records, sha256(summary).hexdigest()


def ladder_tile(route, index):
    """Use the two faces touching the ladder, even when the walk begins in another tile.
    即使路线从别处出发，也要用紧邻梯脚和梯顶的两个地形面确定梯子所在的图块。
    """
    left, right = route["parts"][index:index+2]
    first, last = left["faces"][-1][0], right["faces"][0][0]
    _require(re.match(r"n[0-9]{2}(?:_[0-9]{2}){3}(?=[_.])", first)
             and first[:12] == last[:12] and space(first) == space(route["receipt"]["map"]),
             "mismatched ladder tiles")
    # Resolve a shared mesh name only when the active scene and its sources match the walk.
    # 只有当期场景和地形原件都与路线相符，才允许使用两期共用的地面名称。
    key, receipt = route.get("id"), route["receipt"]
    if key in _SHARED_MESH_LADDERS:
        tile, signature, seal = _SHARED_MESH_LADDERS[key]
        passage = receipt["gaps"][index]
        record = [receipt["map"], receipt["variant"], route["sources"],
                  left["faces"][-1], right["faces"][0], passage["ladder"]]
        _require(index == 0 and content_digest(record) == signature, "changed ladder scene terrain")
        if "returnClimb" in passage:
            event = passage["returnClimb"]
            _require(isinstance(event, list) and len(event) == 2 and event[1] == seal,
                     "changed ladder scene registration")
        return tile
    return "m" + first[1:12]


# Bind each checkpoint visit to the pair of approach maps used by that pickup.
# 同一架梯子的各条取物路线可能途经不同地块，逐条绑定当期实际用到的地形。
_SHARED_MESH_LADDERS = {
    **dict.fromkeys(("walk-079975f2776687", "walk-57251c489db486", "walk-8e0449093b068b",), (
        "m61_47_44_00", "37731f856e91b8fd7a7d6e89a51b685d4d9e629b76d57d263293cf50c89933d3",
        "ab173209068269670d8916b82d64245515db641928df0ebdf109594381a93d9d",
    )),
    **dict.fromkeys(("walk-ac5d55bfdaf992", "walk-ca3308bf256ebd",), (
        "m61_47_44_00", "4bacc23785f32a2713b2bd690d56f0ede0f44f6165ddcce96b931d5f047a2d6d",
        "ab173209068269670d8916b82d64245515db641928df0ebdf109594381a93d9d",
    )),
    **dict.fromkeys(("walk-abff764e0ab671",), (
        "m61_47_44_00", "4e9e9478e7312d7febdca366b4c159cb2585a6cd07b30a6944ed8b78419c4dc8",
        "81faa33ff912ffff85ed1d90356220534458dbcc3474455617bdb1bc6464090c",
    )),
    **dict.fromkeys(("walk-26728a4cceecc8", "walk-50a58b10a0dec1", "walk-7b73a60b36affe",), (
        "m61_47_44_00", "ed9ad5812c740fedc4a5134bccbc8fbda7035dd837a220398bc45fd02a895302",
        "985b21de3b8b4ef7ac15ed65e244de8474ad7a4b59323016d0189973f9522cd4",
    )),
    **dict.fromkeys(("walk-92e70066613f50",), (
        "m61_47_44_10", "55bcd22d92b119d4e36c1f3f0a3ab0a58496f593f3cf44293796d0eb85ac1f7e",
        "41defc8fce3514a2085da3da9650bcd2bb3d3eb5bb174192c70461edcc118608",
    )),
    **dict.fromkeys(("walk-2b56b204f89006", "walk-4243a9a532ac7c", "walk-b55c62add6527d",), (
        "m61_47_44_10", "7e710723001a56413b80d79c92550500dc005562086e25ed6fbfa4fd1cfa022e",
        "8e269f1ab41fa4df8953eba675c2dbe1f590ac626aa494dec7193ae77040bb4e",
    )),
    **dict.fromkeys(("walk-b12a7f040b5374",), (
        "m61_47_44_10", "ccd6775dd82aff3c3bcae3135af9345d3d2ef6a342d71ad78d73fdb10675873a",
        "a218bc892c880958ea811aa2ef895cab414a035dc73e8ec799e4012f279b5d33",
    )),
    **dict.fromkeys(("walk-08b559bd421600", "walk-70ab4a8fb48974", "walk-90f5c0d0decc3b",), (
        "m61_47_44_10", "ea3d25631b5740d6c15c03070129af0736552660c91f45ebc72748cfc025e85d",
        "a218bc892c880958ea811aa2ef895cab414a035dc73e8ec799e4012f279b5d33",
    )),
    "walk-6d6f7a7da5ccf4": (
        "m60_46_36_00", "22b94e7fa2990b0a0af23eef88870ddd70837a91cc0f7d4850f3dcf7b2982604",
        "d7edb8f76f340b8e2cee58108064d8ecf7d898cdf3dc43d4f1681c246d8b9c1a",
    ),
    "walk-b604e2ebfcc98a": (
        "m60_46_36_10", "b335362edd068f74c95ded71e7e4db751131d4c2474db0e0f1aa3fbdd43a17a1",
        "5fc92440a0a7047581ff6e4c8c1d0a7ac99866dd4c431c1293a7ccbf472d8811",
    ),
}


def _owns_ladder(tile, actor):
    """A larger asset tile must name the original placement and contain that exact tile.
    大地块中的梯子必须标明原始图块，且大地块的范围必须包含该图块。
    """
    scene = actor["scene"]
    prefix = actor["model"] + "_"
    if scene == tile:
        return actor["part"].startswith(prefix)
    if not re.fullmatch(r"m6[01]_\d{2}_\d{2}_00", tile) or not actor["part"].startswith(tile + "-" + prefix):
        return False
    region, x, z, _ = tile.split("_")
    return any(scene == f"{region}_{int(x) >> level:02}_{int(z) >> level:02}_0{level}" for level in (1, 2))


def return_climb(tile, gap, survey):
    """Check the standing point and the interaction prompt at each end of a registered ladder.
    按原始登记核对梯子两端的站位和攀爬提示范围。
    """
    actor = gap.get("ladder", {})
    _require(gap["reason"] == "ladder" and actor.keys() == {
        "scene", "registration", "entity", "model", "part", "up"
    } and _owns_ladder(tile, actor) and len(actor["registration"]) == 4
        and all(type(n) is int and n >= 0 for n in actor["registration"])
        and actor["entity"] > 0
        and not any(k in gap for k in ("forwardOnly", "firstVisit", "frameOffset", "portal")),
        "wrong ladder registration")
    _require(type(survey["call"]) is int and survey["call"] >= 0 and len(survey["points"]) == 4
             and all(re.fullmatch("[0-9a-f]{64}", survey[k]) for k in ("model", "scene", "event")),
             "missing ladder source")
    low, high = (gap["end"], gap["start"]) if actor["up"] else (gap["start"], gap["end"])
    _require(type(actor["up"]) is bool and high[1] - low[1] > 2, "wrong climb direction")
    for i, foot in enumerate((low, high)):
        anchor, prompt = survey["points"][i], survey["points"][i+2]
        _require(len(anchor) == len(prompt) == len(foot) == 3 and dist(foot, anchor) <= .2801
                 and abs(foot[1] - prompt[1]) <= .2301 and dist(foot, prompt) <= 1.4501,
                 "unreachable ladder prompt")
    return content_digest([tile, gap, survey])


def survey_parts(interaction):
    """Keep each jump separate and retain every intermediate footstep on the ground.
    跳跃单独分段，地面行走保留沿途每个站位。
    """
    start = interaction["start"]
    runs = [[start]]
    for leg in interaction["support"]["floors"]:
        _require(leg["from"] == runs[-1][-1], "discontinuous measured floor")
        if leg["kind"] == "jump":
            _require(not leg["via"], "intermediate walk in jump")
            runs.append([leg["to"]])
        else:
            _require(leg["kind"] == "walk", "unknown measured step")
            runs[-1].extend([*leg["via"], leg["to"]])
    _require(runs[-1][-1] == interaction["stand"], "wrong measured stance")
    return runs


def _check_surface(route, proof, index):
    """The measured surface has no mesh index, junction or certified way back.
    实测落脚面没有导航面编号、换路点或返程许可。
    """
    key = route["id"]
    part = route["parts"][index]
    receipt = route["receipt"]
    action = receipt["interaction"]
    record = proof["parts"][index]
    grounded = survey_parts(action)
    _require(0 < index < len(grounded) and not proof["canDepart"] and action["kind"] == "measuredFloors"
             and part.keys() == {"points", "surface"} and part["surface"] == action["support"]["survey"]
             and not action["support"].get("access")
             and part["points"] == grounded[index]
             and record == {"floor": action["mapId"], "reverse": False,
                            "anchors": [None] * len(part["points"])}, f"invalid measured surface {key}")


def check_connection(proof, digest, route):
    key = route["id"]
    parts = route["parts"]
    _require(proof.keys() == {"routeId", "digest", "canDepart", "parts", "links"}
             and proof["routeId"] == key and proof["digest"] == digest, f"wrong walk {key}")
    _require(type(proof["canDepart"]) is bool and len(proof["links"]) + 1 == len(proof["parts"]) == len(parts),
             f"invalid part count {key}")
    for i, (part, row) in enumerate(zip(parts, proof["parts"])):
        if "arcade" in part:
            check_arcade(route, proof)
            continue
        if "surface" in part:
            _check_surface(route, proof, i)
            continue
        file = part["faces"][0][0]
        floor = row["floor"]
        _require(row.keys() == {"floor", "anchors", "reverse"} and type(row["reverse"]) is bool
                 and len(row["anchors"]) == len(part["points"]), f"invalid anchors {key}")
        if file.startswith(("aeg", "h", "l")):
            if "partMaps" in route["receipt"]:
                _require(floor == crossing_floor(route, i), f"wrong object floor {key}")
            else:
                object_floor(file, floor)
            _require(not row["reverse"] and not any(row["anchors"]), f"unexpected object floor {key}")
        else:
            _require(floor == space(file), f"wrong floor {key}")
        _require(all(value is None or re.fullmatch("[0-9a-f]{24}", value) for value in row["anchors"]),
                 f"invalid anchor {key}")
    receipt = route["receipt"]
    for i, row in enumerate(proof["links"]):
        gap = receipt["gaps"][i]
        seam = row["reverse"] and any(name in gap for name in ("boundary", "subedge", "nokronSeam"))
        expected = transfer(gap, parts[i]["points"][-1], parts[i + 1]["points"][0], reversible_seam=seam)
        if "returnRide" in gap or "returnClimb" in gap:
            action = gap.copy()
            climb = gap["reason"] == "ladder"
            field = "returnClimb" if climb else "returnRide"
            _require(field in action and not ("returnClimb" in action and "returnRide" in action),
                     f"ambiguous return evidence {key}")
            record, stamp = action.pop(field)
            validate = return_climb if climb else return_ride
            tile = ladder_tile(route, i) if climb else receipt["map"]
            approaches = proof["parts"][i:i+2]
            _require(proof["canDepart"] and all(p["reverse"] for p in approaches)
                     and approaches[0]["floor"] == approaches[1]["floor"] == space(receipt["map"])
                     and not any(receipt.get(k) for k in ("crossMap", "walls", "locks", "portcullis"))
                     and not any(p.get("frame") for p in parts[i:i+2])
                     and stamp == validate(tile, action, record), f"unverified return {key}")
            expected["reverse"] = True
        _require(row == expected and all(type(row[k]) is bool for k in ("forward", "reverse")),
                 f"unverified direction {key}")
    if proof["canDepart"]:
        _require(not receipt.get("approachOnly") and proof["parts"][-1]["reverse"]
                 and all(row["forward"] for row in proof["links"]), f"invalid departure {key}")
