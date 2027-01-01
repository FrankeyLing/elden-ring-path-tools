"""Check every approach and landing after the crossing point changes.
逐段核对改道后的地面轨迹、跨步和单向落点。
"""
from itertools import pairwise
from math import dist

from scripts.connection_proofs import space, transfer, walk_meters, walk_relief
from scripts.pickup_approvals import (
    ADJOINING_CROSSINGS as _ADJOINING_CROSSINGS,
    LEDGE_JUMPS as _LEDGE_JUMPS,
    LOW_CROSSINGS as _LOW_CROSSINGS,
    PAIRED_JUMPS as _PAIRED_JUMPS,
    RETURN_BYPASSES as _RETURN_BYPASSES,
    SNOW_WALKS as _SNOW_WALKS,
    SURVEYED_DESCENTS as _SURVEYED_DESCENTS,
)
from scripts.snapshot_reader import content_digest


def _ledge_jump(route, prior, steps, detour, row, check_stone):
    key = route["id"]
    seal = content_digest([key, row["original"], row["guide"], detour])
    paired = seal in _PAIRED_JUMPS
    descent = seal in _SURVEYED_DESCENTS
    if ((not paired and not descent and seal not in _LEDGE_JUMPS) or len(prior) != 1 or len(steps) != 1
            or detour.get("adjoining") != {} or len(detour["surveys"]) != 1
            or prior[0]["transition"]["flags"] != [20, 20 if paired or descent else 52]
            or ("returnLeap" in steps[0]) != paired):
        raise ValueError(f"Unreviewed ledge approach: {key}")
    old = prior[0]["transition"]
    gap = steps[0]
    stone = gap["stones"]
    beam = paired and stone["kind"] == "drop"
    staged = paired and stone["kind"] == "climb"
    runway = paired and old["map"] == "m31_04_00_00" and old["edge"] == 4574
    if (gap["reason"] != "stone_steps" or gap.get("landmarks") or stone["kind"] != ("drop" if beam else "climb" if staged else "leap")
            or stone["map"] != old["map"] or route["sources"].get(old["map"] + ".json.gz") != old["digest"]
            or len(stone["legs"]) != (5 if runway else 2 if beam or staged else 1) or (not paired and stone["legs"][0]["rise"] >= 0)):
        raise ValueError(f"Wrong ledge or direction: {key}")
    # The signed stone survey binds the contact meshes and both ends of the jump.
    # 岩台测量凭据绑定碰撞面、起跳点和落点。
    check_stone(route, 0, gap, detour["surveys"][0])
    a, b = route["parts"]
    link = transfer(gap, a["points"][-1], b["points"][0])
    # The two jumps share an isolated stone. Their combined rise is not a single jump limit.
    # 两次跳跃共用一处独立踏石，必须分别核对每一跳的高度。
    if beam:
        # Match the entire ledge, including its original crossing and intermediate foothold.
        # 逐项核对两段跳跃经过的岩台、原始接缝和中间落脚点。
        ledges = {
            "m12_02_00_00": (10428, 10432, 10074, 11701, [10073, 11779], "AEG230_831_5025",
                            -1.5906, [1060.0866, -611.2715774, 1462.70765]),
            "m31_04_00_00": (4497, 4686, 295, 785, [295, 785], "AEG020_564_1000",
                            -1.6411, [-9.5258, 216.8409168, -84.30645]),
        }
        actual = (old["edge"], old["opposite"], old["fromFace"], old["toFace"], stone["faces"],
                  stone["part"], link["rise"], stone["legs"][0]["point"])
        if actual != ledges.get(old["map"]) or any(
                not (-1.2 <= leg["rise"] < 0 and 1 < leg["run"] < 2) for leg in stone["legs"]):
            raise ValueError(f"Invalid intermediate ledge: {key}")
    elif staged:
        if (old["map"] != "m61_48_43_00" or [old["edge"], old["opposite"]] != [96916, 96397]
                or [old["fromFace"], old["toFace"]] != [13527, 19346] or stone["faces"] != [23761, 19655]
                or stone["legs"][0]["point"] != [12506.285, 386.61257664, 11206.18]
                or link["rise"] != 1.9394 or any(not (.8 < leg["rise"] <= 1.2 and 1 < leg["run"] < 1.6)
                                                for leg in stone["legs"])):
            raise ValueError(f"Invalid stepping stone: {key}")
    elif runway:
        # The central leap has a two-metre run-up on either side. Check both before permitting a return.
        # 裂缝两侧各有两米助跑空间，核对起跳和落地两侧的地面后才能原路返回。
        if (old["opposite"] != 4560 or [old["fromFace"], old["toFace"]] != [1505, 1496]
                or stone["faces"] != [1206, 1496] or stone["part"] != "AEG020_564_1000"
                or stone["kind"] != "leap" or link["rise"] != -.098
                or [leg["run"] for leg in stone["legs"]] != [.04, 2.05, 3.94, 2.05, .24]
                or [leg["rise"] for leg in stone["legs"]] != [.1, .02, -.06, -.15, -.01]):
            raise ValueError(f"Invalid cave runway: {key}")
    elif paired and not (0 < link["rise"] <= 1 and 2.5 < dist(gap["end"][::2], gap["start"][::2]) <= 3):
        raise ValueError(f"Invalid uphill approach: {key}")
    if not link["forward"] or link["reverse"] != paired:
        raise ValueError(f"Invalid ledge return: {key}")
    return [link], descent


def _snow_bypass(route, row, prior, steps):
    """Replace the old descent only at its verified valley bypass.
    只有沿谷底绕行并通过核验的短跳才能用于返程。
    """
    detour = row["stepDetour"]
    if "snowLeap" not in detour:
        return False
    key = route["id"]
    if (detour["snowLeap"] is not True or content_digest([key, row]) not in _SNOW_WALKS
            or route["origin"] != "grace_mountaintops_of_the_giants_ancient_snow_valley_ruins"
            or content_digest(prior) != "1bdfbc68f5cf686026891bb2a5be3d51dadbef309404764a659ce0a17af17e3a"
            or detour["adjoining"] or len(steps) != 1 or "returnLeap" not in steps[0]):
        raise ValueError(f"Unreviewed snowfield bypass: {key}")
    return True


def _rampart_bypass(route, row, prior, steps):
    """Keep each cliff one way. Only the measured stepping stones allow a return.
    原断崖只允许下行，返程必须经过实测踏石。
    """
    detour = row["stepDetour"]
    if "pairedSteps" not in detour:
        return False
    key = route["id"]
    if route["origin"] == "grace_limgrave_stormhill_warmasters_shack":
        cliff = "2757049f055bf4bdec297c1732f5772aca3f4b5cfe1d676e71039c0e3fbbca1f"
        approach = "287af34aee612362de6b465c9f55a5f3914ce1bea378b971caab0e55202fb6f3"
        stones = [("AEG004_145_1000", -1), ("AEG004_114_1316", 1), ("AEG004_114_1316", 1)]
    elif route["origin"] == "grace_altus_plateau_main_rampartside_path":
        cliff = "5a97f5367883ab6034fa0db997c8e80934bdc7e18f541070cef7eb781108e1a5"
        approach = "87ad69054569a1fce46df27fbb0cf0ba46cb262a873aeeec60cd421ea3ac7aa6"
        stones = [("AEG004_251_1075", 1), ("AEG004_251_1075", -1)]
    else:
        raise ValueError(f"Unregistered stepping stone route: {key}")
    if (detour["pairedSteps"] is not True or detour["adjoining"] or "sluice" in detour
            or len(steps) != len(stones) or content_digest(prior) != cliff):
        raise ValueError(f"Changed Rampartside Path crossing: {key}")
    # Each approach includes the walk from the previous landing, even across a tile boundary.
    # 核验每次跳跃前的步道时，也要逐段核对跨地块的接缝。
    prefix = {name: detour[name][:len(stones)] for name in ("steps", "surveys", "parts", "anchors")}
    if content_digest(prefix) != approach:
        raise ValueError(f"Changed approach to stepping stones: {key}")
    for gap, (part, sign) in zip(steps, stones, strict=True):
        stone = gap["stones"]
        if (gap["reason"] != "stone_steps" or gap.get("landmarks") or "returnLeap" not in gap
                or stone["part"] != part or len(stone["legs"]) != 2
                or any(not (0 < sign * leg["rise"] <= 1.2 and 1 < leg["run"] < 2) for leg in stone["legs"])):
            raise ValueError(f"Invalid stepping stone landing: {key}")
    return True


def _return_bypass(route, row, prior, steps):
    key = route["id"]
    if key not in _RETURN_BYPASSES or content_digest([key, row]) != _RETURN_BYPASSES[key]:
        return False
    old, = prior
    new, = steps
    if "returnLeap" in new:
        # Only the two measured jumps are reversible. The original cliff remains a one-way drop.
        # 只有经踏石的两次实测跳跃能往返，原断崖仍然只能向下跳。
        if old["reason"] == "stone_steps":
            prior, rubble = old["stones"], new["stones"]
            # The original leap stays one-way. Only the new pair of measured faces supports a return.
            # 原碎石堆的跳法保留单向限制。往返只允许使用新测的两处地形面。
            if (route["origin"] != "grace_nokron_eternal_city" or row["stepDetour"]["adjoining"]
                    or prior["map"] != "m12_07_00_00" or rubble["map"] != prior["map"]
                    or prior["part"] != "AEG230_748_1001" or rubble["part"] != prior["part"]
                    or prior["kind"] != "leap" or rubble["kind"] != "leap"
                    or prior["faces"] != [5393, 6172] or rubble["faces"] != [6834, 6978]
                    or old["end"] != [831.4551, -583.3477, 1217.0015] or old["start"] != [831.2175, -583.582, 1214.5193]
                    or new["end"] != [832.0273, -583.234, 1216.6516] or new["start"] != [830.9205, -583.582, 1214.1718]):
                raise ValueError(f"Invalid rubble bypass: {key}")
            return True
        edge, stone = old["transition"], new["stones"]
        if edge["map"] == "m60_36_54_00":
            # Follow the two measured jumps over the western rock. The cliff keeps its one-way flag.
            # 返程经西侧岩台分两次跳上高处，原断崖保留单向限制。
            if (edge["flags"] != [20, 52] or [edge["edge"], edge["opposite"]] != [56832, 56829]
                    or [edge["fromFace"], edge["toFace"]] != [11713, 6776]
                    or route["sources"].get(edge["map"] + ".json.gz") != edge["digest"]
                    or stone["map"] != edge["map"] or stone["faces"] != [14884, 15384]
                    or row["stepDetour"]["adjoining"] or stone["part"] != "AEG004_281_1078"
                    or stone["kind"] != "drop" or len(stone["legs"]) != 2
                    or stone["legs"][0]["point"] != [9264.5967, 962.7078104, 13884.1456]
                    or any(not (-1.2 <= leg["rise"] < 0 and 1 < leg["run"] < 3) for leg in stone["legs"])):
                raise ValueError(f"Invalid cliff bypass: {key}")
            return True
        if (edge["map"] not in ("m61_47_45_00", "m61_47_45_10") or edge["flags"] != [20, 52]
                or (edge["edge"], edge["opposite"]) != (65968, 65970)
                or (edge["fromFace"], edge["toFace"]) != (12891, 5647)
                or stone["map"] != edge["map"] or stone["faces"] != [12891, 12717]
                or route["sources"].get(edge["map"] + ".json.gz") != edge["digest"]
                or row["stepDetour"]["adjoining"] or stone["part"] != "AEG050_000_6107"
                or stone["kind"] != "drop" or len(stone["legs"]) != 2
                or any(not (-1.2 <= leg["rise"] < 0 and 1 < leg["run"] < 2) for leg in stone["legs"])):
            raise ValueError(f"Invalid stepping stone bypass: {key}")
        return True
    if "returnSlope" in new:
        # The alternate route follows the cave. The cliff is still a one-way drop.
        # 绕行走洞底缓坡，原来的断崖仍然只能向下跳。
        edge, stones = old["transition"], new["stones"]
        if (edge["flags"] != [20, 52] or (edge["edge"], edge["opposite"]) != (57649, 57320)
                or stones["kind"] != "seam" or stones["map"] != edge["map"]
                or route["sources"].get(edge["map"] + ".json.gz") != edge["digest"]
                or row["stepDetour"]["adjoining"]):
            raise ValueError(f"Invalid cave bypass: {key}")
        return True
    a, b = old["transition"], new["transition"]
    if (a["flags"] != [20, 52] or b["flags"] != [20, 20]
            or (a["map"], a["digest"]) != (b["map"], b["digest"])
            or route["sources"].get(b["map"] + ".json.gz") != b["digest"]
            or (a["edge"], a["opposite"]) != (23072, 22252)
            or (b["edge"], b["opposite"]) != (21852, 21855)
            or (b["fromFace"], b["toFace"]) != (3986, 5632) or row["stepDetour"]["adjoining"]):
        raise ValueError(f"Invalid return bypass: {key}")
    return True


def _verified_sources(route, row, prior, steps):
    """Allow neighbouring outdoor tiles only for paths signed with their complete ground evidence.
    仅允许已登记完整地形凭据的路线经过相邻室外地块。
    """
    detour = row["stepDetour"]
    seal = content_digest([route["id"], row["original"], row["guide"], detour])
    tiles = {g["transition"]["map"] for g in prior + steps}
    sources = route["sources"]
    if "adjoining" not in detour:
        if len(tiles) != 1 or seal not in _LOW_CROSSINGS:
            raise ValueError(f"Unregistered low crossing: {route['id']}")
        return sources

    extra = detour["adjoining"]
    if seal not in _ADJOINING_CROSSINGS or extra.keys() & sources.keys():
        raise ValueError(f"Unregistered neighbouring tile: {route['id']}")
    # Every new tile is on the same outdoor grid. A dungeon path may only use its original scene.
    # 新地块必须属于同一室外网格。地下城路径只能使用原场景。
    if len(tiles) > 1 or extra:
        origin = prior[0]["transition"]["map"]
        if (origin[:3] not in ("m60", "m61") or any(
                name[:3] != origin[:3] or name[9:12] != origin[9:12]
                for name in tiles | extra.keys())):
            raise ValueError(f"Crossing leaves its map: {route['id']}")
    # An added source must occur along a real seam, next to its original tile.
    # 新增地块必须在步行轨迹中与相邻的原地块交接。
    for tile in extra:
        def connected(left, right):
            start, end = left[0], right[0]
            return (start[1:9] == tile[1:9] and any(end[1:9] == key[1:9] for key in sources)
                    and max(abs(int(start[i:i + 2]) - int(end[i:i + 2])) for i in (4, 7)) == 1)
        if not any(connected(a, b) or connected(b, a)
                   for part in detour["parts"] for a, b in pairwise(part["faces"])):
            raise ValueError(f"Unverified neighbouring seam: {route['id']}")
    known = sources | extra
    if any(known.get(g["transition"]["map"] + ".json.gz") != g["transition"]["digest"] for g in prior + steps):
        raise ValueError(f"Changed detour mesh: {route['id']}")
    return known


def _measured_crossing(route, index, gap, survey, check_stances):
    """Check a projected drop or a short two-way step on its registered faces.
    在登记的地形面上复验单向下落或双向短跨步。
    """
    t = gap["transition"]
    a, b = gap["end"], gap["start"]
    start, end = t["depart"], t["arrival"]
    left, right = route["parts"][index:index + 2]
    link = transfer(gap, left["points"][-1], right["points"][0])
    if (gap["reason"] != "native_transfer" or not link["forward"] or gap.get("landmarks")
            or gap.get("surfaceCheck") is not True or t["edge"] == t["opposite"]
            or any(k in gap for k in ("mechanism", "frameOffset", "forwardOnly", "ladder", "stones"))
            or max(dist(a, start), dist(b, end)) > .06):
        raise ValueError(f"Unverified crossing: {route['id']}")
    if link["reverse"]:
        if (t["flags"] != [20, 20] or abs(a[1] - b[1]) > 1 or abs(start[1] - end[1]) > 1
                or dist(a, b) > 2.5 or not 0.1 < dist(start, end) <= 2.5):
            raise ValueError(f"Unverified short step: {route['id']}")
    else:
        if (t["flags"] != [20, 52] or "单向" not in gap["detail"]
                or any(not .4 <= x[1] - y[1] <= 4.5 or dist(x[::2], y[::2]) > 2
                       for x, y in ((a, b), (start, end)))):
            raise ValueError(f"Unverified low drop: {route['id']}")
    check_stances(route, index, gap, survey)
    return link


# Each seal binds a lever, an approved lower drop and the exact pickup and source.
# 每项摘要都绑定拉杆、经核验的低处落点、取物站位和物品出处。
_SLUICE_DETOURS = frozenset({
    "f77c64549d7c77f04f2de80fbb9d345c584ad3a5e63c9d061b25d4c74bf65b22",
    "77049224aae44134c5448d79673cb04ce5de7ecf32ba123c0870eee739c65409",
    "9fa3bc829ed1decadf36e7bc802139fe7b1033a3e8eecce64b8e6e1469cddcc9",
    "341f05aec32cd702792636a5bf23e009cc904f87f36503f9eba11b856f48e895",
    "bbc4d556ed7dc35d49c23786702a0af0936394ff1bd751d9a93537eac687144f",
    "6089c4c00a868f13e9ba00ae5b90fc42dbaa7e9cba7490a56b45f30b3b3af019",
    "b26171291cf5593da2153a64077378a30bb4f0b710a0bdfd2048348a3de89345",
    "a56afa44fabf6d385cbcb21121f46ae6b82685b17650b5af71dd0c8d4f409f02",
    "437ddbe7f5eec10e409779dfac40b7b79367e982fd680d254a238f132d4f652c",
    "b043ae0e3380767d92c8bd43c90f613eb88d8a0b313a12b86849daf124c28bce",
    "a4182a2a43241b936d8a3f17e0d2c1de5f390a8d3f49fd12b4d36e9c2764826e",
    "16f7e1442d9da6b38c73d1616d0f5c05653ce1c2c8842532277155ff159cdd64",
    "bc8067844d549945c62c563b536d3493b94ca4be9d0d5be69f3a33e47ad155d1",
    "fc62cabe06cf5de6c29bf0a7bf69f83455db2608bd79448443284052e17e4a24",
    "49efc93e44b6c74481fe55363396cfaccc0ba18413add818fd97d903a6829582",
    "6deed79dbc84b2f92aad1b65120dce2f51c182952c560e4bf086db0fe2eaa1e8",
    "544b01335b7049c501b9be8bb3c68c740527c49844993b22623da96c89bebf3c",
    "e565f006a0976dbe78f8294f4fd5fa47c93df4db850e43c6d53be35f2874f7cd",
    "7712f3277b3802da82d0c661329262dbfeada7bee8c72a19873ebcd035102aa3",
    "51a63ac3229c9a55790bff8b17b6251a806a04fc33ed42353f06ea04d9c1236c",
    "60a939f02c54db74a7899465f7cf127e70766913e046e5a8c3b40747b55f4249",
    "0edd363de860f6f4b43cc5102103b8b97f742789d72df4aba480c204e73d844b",
    "b908cd0bd696eefeda63f4e94665851e6d56c5884070ab0a05ccda754a2259e3",
    "f7e351d0088a40a0fed8f9f062ff0975ab55245e5484267ab478945843db567c",
    "957be50ca22ce15850f084a91b5692dcde38414f3417e7d66cd5c31c8dc12a51",
    "4320821bde754137c022992ccbf3e68dbd032725e393fad764290bdba3c112d2",
    "ad2edef497f422c6fe3a107a2d1b9423eb1be3eff1667867221f5fedb691256d",
    "2994af69ebe035b7c9467a3cf7dc9faf2c87ef328f9bc15367c163a6ce4ad031",
    "af193156162f2db931f7cfe5bc5028236f60d71725b02f4e6db692c4d3acfad4",
    "c010ad2921f71bd2097b4f71e9916890a0563425c058ac3f6dafc838b27b0e59",
    "bc36665b9eba3ef2b699a60bb389076b9241f6ec58ea1ada866d649629e9a9b3",
})


# Enemy encounters use their existing floor and trigger after the ladder.
# 长梯上方的遭遇沿用原来的触发区域和站位。
_SLUICE_TRIGGERS = {
    "walk-11558dab66c2dc": "b2224a5fb606138154a301553820c44549c50b182b2c2e05e27e37433ce6a30e",
    "walk-14364c6cc05cbb": "fbaf26a02485174a122ac9df744abe9b451006e52d34753ea03d1f954d194d09",
    "walk-35396c970d8a68": "6a4c9a7ad8f8902a2d3b329aadfaef15d30763fb1a03f782a605338ce11c7bba",
    "walk-4c0d11a0160ca3": "43d1cf78a14426ba1ae1140d2efb1cf17ebad6c7fe88748f579db70699f3b1f4",
    "walk-9ba01a1ed080c2": "f21ee6a3592055a068d716852a46237aff7e6adb67962935471826fe37330528",
    "walk-a593295d9a2260": "62283df8daf64a59eac0c122956d4f7e5bddcdab66e140a8c7b52b64006d0a17",
    "walk-bb2e7f813a7152": "a2d2ab5c1f02003db4b2a71a4157710887cf58b1e74e4d8a46a21660e056f86b",
    "walk-f1ce7b789d1a66": "deec689b93d908e7e954e149a883a6bdecfb70d84464926acf2a8f4ec859f69b",
    "walk-faad013f0b4ee2": "7f71d3bbbf73427f5b5efb1e61838cd4c79e14c4c5b878f1d0c5a1661dd804ea",
}


# The new approach may renumber the final marker. It must retain the encounter and its exact stance.
# 新的助跑路线可能改变最后一个标记的序号，伏击条件和站位须与原件一致。
_CAVE_ENCOUNTERS = {
    "walk-0001381ce8c494": "39f7c569ed73803102662238a412a4b81501f762eeb7f3227b23c0797c373832",
    "walk-1648ca9969f134": "fa237052b33c29cef8208f8179c7b147c5881984917ace8ae193692d693d1689",
    "walk-a9f3d019fda7f5": "e2a3f783ee3f53055b3fcbaccdc42117870d7f6ecc8ac44c4122626d567ef194",
    "walk-d0eb36e75f8091": "755be6e078a13450f4b89d3303a6e4a783bee912c8561667732c338445ac7ac7",
    "walk-f5c8aae03bf165": "a2968fd5278e3a1dffeaaf03272893e62ce963cc53e263558706138668ff3e9b",
    "walk-f828c012636923": "10e7fa9b85cde3705c62156c5ff081f50373d72c454da56344845b5922151e8b",
}


def _cave_encounter(route, row):
    trigger = route["receipt"].get("trigger")
    expected = _CAVE_ENCOUNTERS.get(route["id"])
    if not expected:
        return not trigger
    tail = row["stepDetour"]["parts"][-1]
    step = row["guide"]["steps"][-1]
    return (content_digest(trigger) == expected
            and row["sites"] == {trigger["sites"][0]: trigger["source"]}
            and step[:2] == [1, len(tail["points"]) - 1]
            and step[2:] == route["guide"]["steps"][-1][2:]
            and row["guide"]["labels"][-1] == route["guide"]["labels"][-1]
            and tail["trace"][1:] == route["parts"][-1]["trace"][1:]
            and trigger["stand"] == tail["points"][-1] == route["parts"][-1]["points"][-1])


def _sluice_trigger(route, row):
    key = route["id"]
    trigger = route["receipt"].get("trigger")
    expected = _SLUICE_TRIGGERS.get(key)
    if not expected:
        return not trigger
    return (content_digest(trigger) == expected
            and row["sites"] == {trigger["sites"][0]: trigger["source"]}
            and row["guide"]["steps"][-1] == route["guide"]["steps"][-1]
            and row["guide"]["labels"][-1] == route["guide"]["labels"][-1]
            and row["stepDetour"]["parts"][3:] == route["parts"][3:]
            and route["parts"][-1]["points"][-1] == trigger["stand"])


def _sluice_links(route, prior, row, check_stances):
    """Retain the lever action through the first sluice and the optional climb beyond it.
    从第一道门前的拉杆到穿门之间必须按顺序走。通往上层时沿用原来的长梯。
    """
    key, detour = route["id"], row["stepDetour"]
    steps, parts, anchors = detour["steps"], route["parts"], detour["anchors"]
    tile = "m42_02_00_00"
    # A shared stone before the gate must not let a shorter route skip the lever.
    # 门前的石地也通往别处。穿过闸门后才能在不同取物路线之间转向。
    stop = detour["sluice"]
    if (content_digest([key, row]) not in _SLUICE_DETOURS
            or route["origin"] != "grace_shadow_realm_ruined_forge_starfall_past"
            or len(prior) != len(steps) or len(steps) not in (2, 3)
            or any(anchors[1]) or not 0 < stop < len(anchors[2])
            or any(anchors[2][:stop]) or not anchors[2][stop]
            or prior[0]["stones"] != steps[0]["stones"] or prior[2:] != steps[2:]
            or prior[1]["transition"]["edge"] != 1703 or steps[1]["transition"]["edge"] != 1659
            or steps[1]["transition"]["map"] != tile or steps[1]["transition"]["flags"] != [20, 52]
            or route["sources"] != {tile + ".json.gz": steps[1]["transition"]["digest"]}):
        raise ValueError(f"Unregistered sluice or shifted crossing: {key}")
    lever = steps[0]["stones"]
    if (lever["part"] != "AEG449_011_0500" or lever["starfall"] != 1
            or lever["kind"] != "lever" or lever["map"] != tile or lever["faces"] != [714, 714]
            or lever["departure"] != steps[0]["end"] or lever["legs"][-1]["point"] != steps[0]["start"]):
        raise ValueError(f"Wrong sluice lever: {key}")
    survey, = detour["surveys"]
    links = [transfer(steps[0], parts[0]["points"][-1], parts[1]["points"][0]),
             _measured_crossing(route, 1, steps[1], survey, check_stances)]
    if len(steps) == 3:
        ladder = steps[2]["ladder"]
        if ladder["entity"] != 42021582 or ladder["scene"] != tile or ladder["up"] is not True:
            raise ValueError(f"Wrong sluice ladder: {key}")
        links.append(transfer(steps[2], parts[2]["points"][-1], parts[3]["points"][0]))
    if any(not link["forward"] or link["reverse"] for link in links):
        raise ValueError(f"Unexpected sluice return: {key}")
    return links


# A signed detour replaces the entire approach on both banks. Never reverse the former drop.
# 绕路时须同时更换接缝两侧的步道，原跳落点仍禁止逆行。
_SEAM_SURVEYS = {
    "grace_limgrave_main_seaside_ruins": (
        71, "ac7bc662fecc931b2259ebfff7a144ce16ffdc67b5a13fa7a30d06f20352e4a5"),
    "grace_liurnia_of_the_lakes_main_church_of_vows": (
        36, "1615ea65fde49f6fb701302af1aaf6caad4144425d097e9d848ad0765aef2246"),
}
_SEAM_WALKS = frozenset({
    "fdf972215966ac00d2ff2644d9b59bbd61a0214edfe3df70db9ce57ab0b4f345",
    "8841e787ab7ade3513e8cf44adeca7b5e60acbf64a79632252dbd1fd5fb6c055",
    "059b7063342ed40f04eb19dc2ab128d3799e1f47873581506a22a26a6bce02c3",
    "f4e638394fbbc9768d9b2cac1a440e56f66cc7797372bce80776a2599ff7830d",
    "286af4ed834f07b16b192cce57fb20302b34001d85c604fcff782748750f5a48",
    "aa4cfd4f7e2ca513921937590dcf712253a62d431dee2f9c178b6c762a05cc08",
    "f176b7fa9ed797e950edd6871b5d059b941af778e5a734939c476929c1c6d87d",
    "5466257b2f718eb206b824e96801522082200018e0fd5c401f40f5c19633b1ac",
    "f4b6e262c54c81c037c3e1851cb94605f584cd08b32adfd1d51b22d93bda5131",
    "7238a5ab55e4b564a07ad54a8acadf50bbdef1bd51e96eda10e3ec2207b2207a",
    "e08d9bc469ba43ee8d046ecf003c8e3ddaede3699c0b8c39403401a5afa63068",
    "3a3dcadfe003ec1496b576e91f3520866644b4ecef560de70f62381277453b5f",
    "59718e30d2e514db1bfc22423f9d9bab8b5c68b0cb1078d817a5b38ec571adec",
    "77c44f03a82d86f9ee8c6bdd56d88af7831619a1642ebdc8e50486d19d3219f1",
    "94fdf8cd2329fdef498967158d17cd6b9aa8dab428a342e58771e3da19c91e6b",
    "3bd8e75948b69fc2cfdfc1ddd52b48c549e4171a83ee4c78da2364478bc04ec3",
    "5b7089c5bc3c0b5e379783da280a606fcbd6cdb5a193ac568ca65d65cd9c48a6",
    "c3f99b8a102ff4e1ac7a583ebd67744e93aec1b74a15a79fe780c388feb80c84",
    "c4f3db8c6ccca669d48d932d1a4a3725ca4eaa5dcd1d24398c4556fab57b1b98",
    "5e08db288aa665ebea21eabae7e97a6ab145440e3400516373b6d49e41999d94",
    "229ed36e8c77bf26ddefb299de24fefaac4d8a3ef278f6abe57b6b30bfa05e2e",
    "91908210e62632298e8ac7ce709cfbcc8ebe886a154dd9041fc5cc316e70fddd",
    "5832d63a4497b48d54fa661a66472d2c335b42d745135d765827a4f0391e0d70",
    "0cac8ef016b14c296b8e8745dac8bc2f16a5d79b1290f4b16ac9fa2b543c0748",
    "3093ee88e8d335e70873e0626d0a75c4ee74f4237135220131bd5dcb286de8d5",
    "4ada72a3489a2b364e789874b3e4914485e67875e24554e9b44d3cae8f08a353",
    "a202f6ff8975d35f7f65e2af7c3530257574b2c3bdaad58dc110b10078f883fc",
    "0e307b05248c32a5396b16adbf4b69838cb743750a916ecdb1bc678c05537623",
    "2fd8b694da9dc1fa1636759a339d90118c9017c1f7c46800555526a80c38ccd9",
    "d291090a3e8a718f3a586115c068a53951392589772db13afe6ad38cc331bd12",
    "80cc36aa8dbd9d85ac62a165639a899bfccc54a2d36f50dc17a97e6735afea99",
    "fcf10754839a283424cb8f901ac5761d9d1c665bc715bc85607a16e72fefa4c8",
    "b8a629adef0a237f5d100a385a8f6a78a11ca065c29d5fbe8bc1511954ae42d7",
    "9839b781c9b12ac195859df412f74224b39c435864efa73154f8a28d6b81a48d",
    "e5d13fa481678ea41ebd771fe05c4313fdc1b213a699772fe326c9f8c8cda668",
    "dac755ac16102df8c1b938eaf9f0ab6f5968defe39ae08097350d7071cfc2d11",
    "a15e6947774925441c0c28cf06efc7e4cdf68b8be6f8c7f52e6bc78fffe74980",
    "9101e141c391e8454ee82ff6df8ababde038154247ba2e1592c89d8581f14e35",
    "3810ecaa6fa2c311c4716b5092cb2f688898f69dcaace555b266f754a07e42a5",
    "0f3c64b539cbe7b6c9f5bd79f26f936fea80b58c4172a8839c96fb2d5f41abc6",
    "fbae2a08f56f58fc28a04f480fb98e6d871f1f95c4a6feaf5bb8ede7fdd833e3",
    "9c878de821e5e1245cfe256852b8d490f02a29962456c423420b263bd107436f",
    "08c95e5b9d235676dfb7e0707192bfa7d24a00ac577f3dabbfe0d01b34f7ff5c",
    "84468a62660158e25c4acccf9d912b0f5d63f93613c4ed5f732c2f4b657918a8",
    "164405a226323ca9f56deada2a51aec49dd8ae3a2261aed84a3cbb7b88a3eb0e",
    "012d754d9ca9da722dbc06c0a563b18a6aba966a6f72a50f48fd7d1a670b9763",
    "f50b11e9e59dd4c4ad9233ed6fe67c6bcc1c5566013c2596acdfc982cfdab780",
    "074faa98e9cea2d1a9556e0bc46cde9cd3759f68b987b9ae1c2618a43f367eef",
    "559ff56d09528239cd1e74c6a2cb6128e857b85efcf252a91bc7ca338a932469",
    "dc887822615fbbc098610731012c08a8a549d3151df3045ffb5da45dd41b8061",
    "75457b5961a32bb222fe183112ea4481d4f65d895bb93854834b0157ae4f059c",
    "b1a2351e16aad7b1c1ce05376113efe0861160da9f8d654523aa09bdfdea07c1",
    "1ff1ae8739a79505c9e894d7512087b31072e4833a77a975620352b175c21806",
    "c76a3c76dbcd07cc08c0856b4ab5c490352c10751700ea378f243275daae1f98",
    "1358a9b5b7d866cc6c2cde48cdc29dd07de6514d1d85612b8727fe66317c23d0",
    "3a98e8b39d0f7f0a744273a1c8f4caf11dc1b95420e0549f7ab8b486220a5aa2",
    "b4e7c52478d74ff95c0527dde5535ab3f2c4ee8aefd73b7172911424884d5e95",
    "050f59b9cf9de0faf3ddb374203c28a564cb247154253fdde5155182af50ba97",
    "ab16a2fba5f099e06051d22d828a1557c2536ad4a2ffe1edd0ccb23bec72e0f9",
    "402aa65dd5a698f1dc23aab78d3b02a66387db1f46aab0f68f86856669463393",
    "5d014ab71a6a8adcb0f84e2bf7ed78fe3ad7420a14520e820f8f0da023fcb260",
})


def _seam_crossing(route, row, prior):
    key = route["id"]
    number, digest = _SEAM_SURVEYS.get(route["origin"], (None, None))
    if content_digest([key, row]) not in _SEAM_WALKS or content_digest(prior) != digest:
        raise ValueError(f"Unreviewed seam walk: {key}")
    gap, = route["receipt"]["gaps"]
    left, right = route["parts"]
    boundary = gap["boundary"]
    for side, part, end in ((boundary["left"], left, -1), (boundary["right"], right, 0)):
        if (route["sources"].get(side["map"] + ".json.gz") != side["digest"]
                or part["faces"][end] != [side["file"], side["face"]]
                or dist(*side["interval"]) < .9):
            raise ValueError(f"Wrong bank: {key}")
    a, b = left["points"][-1], right["points"][0]
    if (gap["reason"] != "map_edge" or boundary["record"]["row"] != number
            or gap["end"] != a or gap["start"] != b or dist(a, b) >= .1):
        raise ValueError(f"Wrong seam: {key}")
    return transfer(gap, a, b, reversible_seam=True)


def rebuild_detour(route, row, original, check_stances, check_stone):
    """Rebuild a path through lower ledges without opening an original one-way return.
    经较低的岩沿重建步行路径，保留原有单向限制。
    """
    key, detour = route["id"], row["stepDetour"]
    receipt = route["receipt"]
    prior = receipt["gaps"]
    steps, parts = detour["steps"], detour["parts"]
    seam = detour.get("boundary") is True
    sluice = "sluice" in detour
    jump = any(g["reason"] == "stone_steps" for g in steps)
    rubble = jump and len(prior) == len(steps) == 1 and prior[0]["reason"] == "stone_steps"
    if rubble and not ("returnLeap" in steps[0] and _return_bypass(route, row, prior, steps)):
        raise ValueError(f"Unreviewed replacement leap: {key}")
    if (not original["canDepart"] or not all(link["forward"] for link in original["links"])
            or not all(p["reverse"] for p in original["parts"]) or not prior or not steps
            or len(steps) + 1 != len(parts) or len(parts) != len(detour["anchors"])
            or (not seam and not sluice and not rubble
                and any(g["reason"] != "native_transfer" for g in (prior if jump else prior + steps)))
            or not (_sluice_trigger(route, row) if sluice else _cave_encounter(route, row))
            or any(receipt.get(k) for k in ("walls", "locks", "portcullis", "crossMap", "approachOnly"))
            or route["guide"]["length"] != row["priorMeters"] or route.get("fieldVerified")
            or route.get("returnParts") or route.get("retrace")):
        raise ValueError(f"Unregistered low crossing: {key}")

    bypass = (rubble or _snow_bypass(route, row, prior, steps)
              or _rampart_bypass(route, row, prior, steps) or _return_bypass(route, row, prior, steps))
    sources = route["sources"] if seam or jump or bypass else _verified_sources(route, row, prior, steps)
    floors = []
    for part, anchors in zip(parts, detour["anchors"], strict=True):
        points, faces, trace = part["points"], part["faces"], part["trace"]
        cursor = iter(trace)
        joins = [j for j, (a, b) in enumerate(pairwise(faces)) if a[0] != b[0]]
        if (part.keys() != route["parts"][0].keys() or len(points) < 2 or not faces
                or len(trace) != len(faces) + 1 or len(anchors) != len(points) or joins != part["joins"]
                or points[0] != trace[0] or points[-1] != trace[-1] or not all(p in cursor for p in points)):
            raise ValueError(f"Broken approach to low crossing: {key}")
        floors.append({"anchors": anchors, "floor": space(faces[0][0]), "reverse": True})
    for end in (0, -1):
        if (any(parts[end][name][end] != route["parts"][end][name][end] for name in ("faces", "points"))
                or floors[end]["anchors"][end] != original["parts"][end]["anchors"][end]):
            raise ValueError(f"Changed detour endpoint: {key}")

    amended = dict(receipt, gaps=steps, count=sum(len(p["faces"]) for p in parts),
                   joins=sum(len(p["joins"]) for p in parts))
    revised = dict(route, receipt=amended, guide=row["guide"], parts=parts, sources=sources)
    narrowed = False
    if seam:
        links = [_seam_crossing(revised, row, prior)]
    elif sluice:
        links = _sluice_links(revised, prior, row, check_stances)
    elif jump and bypass:
        links = []
        for index, (gap, survey) in enumerate(zip(steps, detour["surveys"], strict=True)):
            check_stone(revised, index, gap, survey)
            links.append(transfer(gap, parts[index]["points"][-1], parts[index + 1]["points"][0]))
    elif jump:
        links, narrowed = _ledge_jump(revised, prior, steps, detour, row, check_stone)
    else:
        links = [_measured_crossing(revised, i, gap, survey, check_stances)
                 for i, (gap, survey) in enumerate(zip(steps, detour["surveys"], strict=True))]
    # Retire only signed previews. Each new ledge uses its own one-way native edge and stance checks.
    # 只有审定的预览可改道。每一级岩沿都须单独核对原生单向边和两端站位。
    if "oneWayDrop" in detour:
        old = prior[0]["transition"]
        if (detour["oneWayDrop"] is not True or detour.get("adjoining") != {} or sluice or jump or bypass
                or len(prior) != 1 or old["flags"] != [20, 20] or old["depart"][1] <= old["arrival"][1]
                or len(steps) not in (1, 2) or any(link["reverse"] for link in links)
                or any(g["transition"]["map"] != old["map"] or g["transition"]["edge"] == old["edge"]
                       for g in steps)):
            raise ValueError(f"Invalid native descent: {key}")
        narrowed = True
    was_reversible = all(link["reverse"] for link in original["links"])
    if ((narrowed and not was_reversible) or (bypass and was_reversible)
            or all(link["reverse"] for link in links) != (bypass or (was_reversible and not narrowed))
            or row["guide"]["length"] != walk_meters(parts) or row["guide"]["relief"] != walk_relief(parts, links)):
        raise ValueError(f"Invalid low crossing length or direction: {key}")

    route.update(receipt=amended, parts=parts, sources=sources)
    route.pop("terrain", None)
    route.pop("contours", None)
    return dict(original, parts=floors, links=links)
