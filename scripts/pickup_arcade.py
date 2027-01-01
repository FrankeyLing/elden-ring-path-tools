"""Reconstruct the upper walk of Sellia Gateway from both collision surveys.
由两档碰撞记录复原瑟利亚关卡上层拱廊的步行线。
"""

from itertools import pairwise
from math import atan2, dist, pi

from scripts.snapshot_reader import content_digest


# These samples preserve both ramp crests, the dips and both ends of the level floor.
# 采样点保留两端坡顶、凹处以及中间平地的起止位置。
_ARCHIVE = "024def9d40eb45f30c4d6d0e31601bae4facd2de87a702e5cd4aed96733de197"
_ORIGIN = "grace_church_of_plague"
_EAST = "3eb0c72012853b109223e5a0"
_WEST = "a369a4c416f1303e5c0877a4"
_TILES = ("49_38", "50_38", "50_39")
_PROFILE = [
    [12819.838, 129.3515, 9794.0608],
    [12819.743448, 129.3345, 9794.0933568],
    [12818.041512, 129.3345, 9794.6793792],
    [12817.94696, 129.3487, 9794.711936],
    [12817.757856, 129.4737, 9794.7770496],
    [12817.663304, 129.507, 9794.8096064],
    [12816.812336, 129.5085, 9795.1026176],
    [12816.717784, 129.4785, 9795.1351744],
    [12812.557496, 128.0006, 9796.5676736],
    [12809.531832, 126.931, 9797.6094912],
    [12809.43728, 126.9248, 9797.642048],
    [12782.868168, 126.9248, 9806.7905088],
    [12782.773616, 126.9343, 9806.8230656],
    [12779.842504, 127.958, 9807.8323264],
    [12775.587664, 129.4515, 9809.2973824],
    [12775.493112, 129.4727, 9809.3299392],
    [12774.642144, 129.4727, 9809.6229504],
    [12774.547592, 129.4504, 9809.6555072],
    [12774.45304, 129.3892, 9809.688064],
    [12774.358488, 129.3345, 9809.7206208],
    [12772.656552, 129.3345, 9810.3066432],
    [12772.562, 129.3482, 9810.3392],
]


def _require(ok, key):
    if not ok:
        raise ValueError(f"Invalid arcade walk: {key}")


def _backtrack(points, guide, east, west):
    turns = []
    labels = []
    steps = guide["steps"][::-1]
    for i, (_, at, level, *_) in enumerate(steps):
        if at == west:
            words = ["沿城门上层的拱廊走到东侧", "从西侧拱门下坡，朝东偏南沿拱廊中间走约 51 米，再上坡穿过东侧拱门。",
                     "出拱门后就能接回通往教堂的山路。", "请留在城门上层，沿亮线退回西侧拱门。"]
            label = "关卡西侧上层入口"
            words.append("沿途地标")
        elif at == 0:
            words = ["抵达腐败病教堂", "请在教堂内核对赐福。", "赐福就在终点标记处。", "请沿亮线退回教堂入口。"]
            label = "赐福"
        else:
            end = steps[i + 1][1]
            line = points[end:at + 1]
            meters = round(sum(dist(a, b) for a, b in pairwise(line)))
            x, y, z = line[-1]
            u, _, v = next(p for p in reversed(line[:-1]) if p[::2] != [x, z])
            heading = ["东", "东北", "北", "西北", "西", "西南", "南", "东南"][round(atan2(v - z, u - x) * 4 / pi) % 8]
            rise = round(line[0][1] - y)
            grade = f"，{'升高' if rise > 0 else '下降'}约 {abs(rise)} 米" if rise else ""
            label = "关卡东侧山路" if at == east else heading + "行"
            hint = f"沿亮线走约 {meters} 米{grade}。" if meters else "请沿亮线走到下一处标记。"
            words = [f"向{heading}走", hint, "到标记处核对下一段方向。", "请沿亮线退回上一处标记。"]
        turns.append([0, len(points) - 1 - at, level, *words])
        labels.append(label)
    return {"steps": turns, "labels": labels, "length": guide["length"]}


_DESCENT = "grace-b4a33724111416"
_DESCENT_DIGEST = "71c69236f6f46e142881b1e93318bb734db5744dd2639614be23a16740fdde24"


def check_descent(route, index):
    """Bind the complete arcade and its two approaches to the audited onward descent.
    核对下崖前穿过整条拱廊的路线，连同两侧山路一起验证。
    """
    key = route["id"]
    _require(key == _DESCENT and index == 0 and route["origin"] == _ORIGIN
             and len(route["parts"]) == 2 and route["parts"][0].get("arcade") == _ARCHIVE
             and content_digest(route) == _DESCENT_DIGEST, key)
    points = route["parts"][0]["points"]
    start = points.index(_PROFILE[0])
    _require(points[start:start + len(_PROFILE)] == _PROFILE, key)


def arcade_meshes(route):
    """Check seals on both approaches without inventing navigation faces over the arcade.
    检查两端山路上的封印，拱廊中段沿用实测点，不虚构导航面。
    """
    key = route["id"]
    if key == _DESCENT:
        check_descent(route, 0)
    else:
        part, = route["parts"]
        _require(key in _SIGNED and part.get("arcade") == _ARCHIVE
                 and route["sources"].keys() == {f"m60_{tile}_00.json.gz" for tile in _TILES}, key)
    return {f"n60_{tile}_00_{tile.replace('_', '')}00.hkx" for tile in _TILES}


def arcade(route, original):
    """Retain the approach anchors and expose no new junction on the elevated deck.
    保留两侧原有路口，拱廊中段不登记换路点。
    """
    from scripts.connection_proofs import walk_meters, walk_relief

    key = route["id"]
    receipt = route["receipt"]
    a, b = route["parts"]
    before, after = original["parts"]
    gap, = receipt["gaps"]
    _require(route["origin"] == _ORIGIN and route["schema"] == 2 and original["canDepart"]
             and before["floor"] == after["floor"] == "m60" and before["reverse"] and after["reverse"]
             and before["anchors"][-1] == _EAST and after["anchors"][0] == _WEST
             and receipt["map"] == "m60_50_38_00" and receipt["endMap"] == "m60_49_38_00"
             and not any(receipt.get(n) for n in ("crossMap", "approachOnly", "variant", "locks",
                                                  "trigger", "walls", "interaction", "portcullis"))
             and not route.get("retrace") and not route.get("returnParts")
             and original["links"] == [{"forward": True, "kind": "stone_steps", "meters": 0,
                                        "reverse": False, "rise": -.0033}]
             and gap["stones"].get("selliaGateway") and gap["stones"]["kind"] == "threshold"
             and a["points"][-1] == gap["end"] == _PROFILE[0]
             and b["points"][0] == gap["start"] == _PROFILE[-1], key)
    points = a["points"] + _PROFILE[1:-1] + b["points"]
    east = len(a["points"]) - 1
    west = east + len(_PROFILE) - 1
    part = {"points": points, "arcade": _ARCHIVE}
    floor = dict(before, anchors=before["anchors"] + [None] * (len(_PROFILE) - 2) + after["anchors"])
    proof = dict(original, links=[], parts=[floor])
    steps = []
    for segment, at, level, *words in route["guide"]["steps"]:
        if len(words) == 5:
            _require(segment == 0 and at == east and words[-1] == "衔接", key)
            words = [words[0], "请从东侧拱门下坡，朝西偏北沿拱廊中间走约 51 米，再上坡穿过西侧拱门。", *words[2:4], "沿途地标"]
        steps.append([0, at + (west if segment else 0), level, *words])
    guide = dict(route["guide"], steps=steps, length=walk_meters([part]), relief=walk_relief([part], []))
    back = _backtrack(points, guide, east, west)
    route.update(schema=1, parts=[part], receipt=dict(receipt, gaps=[], reverse=len(back["steps"])),
                 guide=guide, retrace=back)
    _require(arcade_meshes(route) == {face[0] for approach in (a, b) for face in approach["faces"]}, key)
    return proof


def check_arcade(route, proof):
    key = route["id"]
    if key == _DESCENT:
        # A grace-to-grace crossing has no intermediate pickup junctions or certified reverse span.
        # 这条赐福间的下行步道不提供中途岔路或原路折返。
        check_descent(route, 0)
        _require(not proof["canDepart"] and all(
            row == {"floor": "m60", "reverse": False, "anchors": [None] * len(part["points"])}
            for part, row in zip(route["parts"], proof["parts"], strict=True)
        ), key)
        return
    part, = route["parts"]
    record, = proof["parts"]
    anchors = record["anchors"]
    start = anchors.index(_EAST)
    end = start + len(_PROFILE) - 1
    _require(route["origin"] == _ORIGIN and not route["receipt"]["gaps"] and proof["canDepart"]
             and not proof["links"] and record["floor"] == "m60" and record["reverse"]
             and part["arcade"] == _ARCHIVE and part["points"][start:end + 1] == _PROFILE
             and len(anchors) == len(part["points"]) and anchors[end] == _WEST
             and anchors[start + 1:end] == [None] * (end - start - 1)
             and content_digest([route, record]) == _SIGNED.get(key), key)


def rebuild_arcade(route, row, original):
    key = route["id"]
    _require(row["priorMeters"] == route["guide"]["length"]
             and row["arcade"] == content_digest([route, original]), key)
    proof = arcade(route, original)
    check_arcade(route, proof)
    _require(route["guide"] == row["guide"], key)
    return proof


_SIGNED = {
    "walk-0c7d5a180ac0c5": "823f62bd3bbc59cbf045266f2083a0e6c734339be384f84eda4f04837c9f44f2",
    "walk-23cd61584942d1": "eebc59226b6a9e35dbf4c7bf92294a8e0c6dc0444ac7d73b1fb87969136cba7b",
    "walk-24eb1a4f0a23ac": "7cb9abe29a7428ba44e331aaa15a2a78db3c398a87c95fc193c125bf5fe56e6b",
    "walk-4d463427af7ebb": "d0f134e2eff886ff4ef00d17a19ba24fe7f3d00e4e980fe408cdb4a24c958e65",
    "walk-5a14436cc95cb9": "17201fc52f9f2a155f0d774894a82ea8147965c4ef01efb3197dda1f0f51420b",
    "walk-6ca7c581b8df3c": "8fda5910bd320f6c71dc63d06277a2acfeca0ba6c01719ce3b159eb38c2245cb",
    "walk-76b18d009fa6ec": "7a95772a3c1a77a355a1bb83bf1948f6285f89e98ed15dc5e3ed73e27d89e2b0",
    "walk-9a03d621a0b51a": "6cdbd0ecc49a18dbffefc96d7bfd02137a7cb2edd52d6f181ff0e24cbfbfb8ec",
    "walk-b0d03534c1ce04": "b3ee16b0100819df5a949674d52665c749df2e19c4644e127e76975444d5d09c",
    "walk-d3df82cecfea2a": "7a86092d84c7eacc0af931df48b9d9313028db36d4fb0e9829b0084cfd776b24",
    "walk-db43d090929c2e": "05497e88221a07222101a28f9727403c9244c9f43416eb6b2bcc2f950144c88b",
    "walk-dec1452d217d7e": "c25efb2fdee60a759f1c91beeba03193df9618e352f139e1119878543261777b",
    "walk-f0ff4c34612e16": "76cab1c546c80dcdd12a47cb613d4d3fcfd78da5b479623454a2b5f02d776136",
    "walk-f2372380dd48e6": "668a44b0872c03b09a9086fa6ae1faed6b76c984700366cc1e758f83a5da65cc",
}
