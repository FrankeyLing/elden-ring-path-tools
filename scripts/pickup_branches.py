"""Rebuild pickup branches from approved actions on two connecting grace walks.
按相接的赐福路线中已核准的动作，重建取物分支。
"""
from typing import NamedTuple

from scripts.connection_proofs import check_connection, transfer, walk_meters, walk_relief
from scripts.snapshot_reader import content_digest


# Each signature covers the prior route, both endpoint bindings and the complete surveyed branch.
# 每条签名都包含原轨迹、起终点绑定和完整分支。
_APPROVED = frozenset({
    "143503932812a97fb76f96596eb5d2bd79953ffb4a4c363144eadee7ee78e5a2",
    "199738db6a0cf847b308f76381a95faa8d09ae9283ce5f89be775ae9d00fcdf9",
    "253336281006b96d81bb3be0effb1e129d2772569fca327237595741fddf46e1",
    "325da9441815cf54d32e97c9fce17563df7ad69de7cc4a3c8435c0fb98eff9eb",
    "3aa9e4db28285d64564d6f0b748d3e4d406f36714439e70cfa3635edb424be95",
    "5c482648d189b4839866eaa9a60cca79766e2f4c39fa78c68bbd7e586bfab680",
    "5e2544014f8ce013232e1664fe10e287732fa65ce522fce79b748c216550f4ea",
    "69459caa19649a822e493dfe885ca9cb28adc45b50d7bb9304092be721692bbf",
    "72e5d371a4254b28ca8652dd4f5ddc4344d4eb52da291f747118c17441cfc508",
    "82c8d62dbbfeacc30c331f1a9b1517da131c90488791a727b78f3ffa94d39f4c",
    "8946f2bd92d3b56aeb3d057bb09e2a6b7732c03e0af14b101fe584c4e4f50ded",
    "93d8afcfe249d24454c38a41d6796386d7494941a2526ba5524a04de094de171",
    "c0ed9e25801393413b20c1d958761514fd202cbe001a3a66cc0ea2b83d3387a1",
    "cb66d10c69c43c27aa8fea43fa255f334ab71a819e0d55fe0fdb355db3c572c7",
    "cce2661f4c28a1fdd51870c19b4041335810da6710641d4611190b842c384583",
    "d65eb3e3cfee45aa72b74144388b4d900f6fb6fe85d0a16aaa37c279c8828200",
    "daba0be43f1aabf6a822539c588010ed31c4426f6a0b637a2a00199d933b7b88",
    "dde769de3a4d4677950bb54ebde4c805897bea5fe0d3d2c9df399166eeeac501",
    "e119e977e1d29224510468a77cbb25c993a9b8ca4313ff6700673f585e6ef41f",
    "f11daae2e055a674ad77e81ffb1666cb8f46f6001951b12bb1e5d80302189b1a",
})
_ROADSIDE = "grace_leyndell_royal_capital_subterranean_shunning_grounds_underground_roadside"
# Each entry binds the original ladder approach and the full one-way survey, including all borrowers.
# 每组同时锁定原来的上梯路线和共用出口的完整实测记录，其中包括借用出口的所有路线。
_LADDER_EXITS = {
    "walk-1c5386b659dd99": (
        "grace_altus_plateau_main_old_altus_tunnel",
        "aa3ab0f6eeb1a75db09a3c40b5ee86826f7b443c60f7fef6050f7cc6f2f03817",
        "33cbb25d0b5de5a489947c6d22bbfdeea2a35c353fed0b84afecd5cb76f9c048",
        ("stone_steps", "ladder"), ("stone_steps",),
    ),
    "walk-2699b031999088": (
        "grace_caelid_main_minor_erdtree_catacombs",
        "d2c54527e8204987d7a99bccef801e6ca6dd1f8310b50ea970654bf17501d611",
        "a2767197a09f38c5c57a9336c3abc1c4ae48793042b4fc88f40eaa555b735b94",
        ("event_lift", "stone_steps", "ladder"), ("stone_steps", "event_lift"),
    ),
}
# Each length stops at the last confirmed crossing before the pickup.
# 每个长度都对应分岔前最后一个已经核实的动作。
_PIPE = ("stone_steps", 2883, 35001560, "stone_steps", 35001586, 35001544, 3864, 35001588,
         11571, 11395, 11123, 3459, "stone_steps", 6601)
# The east ladder reaches the far side of the portcullis without using its lever.
# 从东梯跳到管顶就能到达铁栅门内侧，途中不必拉动开门拉杆。
_EAST = (35001582, 11142, 11689, 11366)
_SEWER = frozenset({
    "122c5ddd3ef8919534d812642209782f71ad1bef406f471283c623a6da6bdf69",
    "16e98bbea5656181c36ab773e05f59a5441d0fad06e4eba4ea00ac0546c7415e",
    "17a3959cfa00a4f624c15150fae8b0d95eee784d44f70eda92eec5709ec2165e",
    "6dab1ce140883b4377b30f4a9632d7cc7eca364e78f30de6183061ef51247e9b",
    "8489460b90636e81e2d155016d04a7523359353185807d74041b2470d3302f0b",
    "99c75f15d692c417fa3f54cc8a47bd3c2fa2a33a4b617fbc70b34b3de5475dd3",
    "b60c8685b809b44b9d6fa1e3f6eb135fa903989fe36646b9cf7b1d5abfef3de0",
    "c413f95312860160a6d4fe1c50e4fc9ec1e42e54bccfa412c7b00044c24b786b",
    "cc8f8d8003285e3181e138771fe5595ff7d7a9eaa772bf0a0f12d53f6da8baf3",
    "e8b0e806341c4389ea75106b0094c65d470052b88ed2eb9938cb4450e2e5520f",
    "01544fb4fbd2abe27f3b4e973e3b48cf612e0ae3f3c883ff145f88eadcd54b05",
    "05de5fa4f465881e6f57aeccf402e9ba3dfed12e2f55efce38aaa8b70fd2d6b9",
    "061ac23648bc81d784e9931642c87340f21dcb63133593ebab8ff88786071aa9",
    "06408c90f65d5b5a46647fcaca74391067712be7437eb329fa8b86cb8664c4e5",
    "0822ab376c0b608e1d9c36713cfcb1d7fc7e7e1b82442e0e1cca52424c0dca9b",
    "0bf2e6711e4ef8fb3821d80263c92c17c76c1f8dadf686fe9e1f117725febb04",
    "12f539e73054269230b13a68971c627480399b07a86a45cb328a226241f439b4",
    "1a043a749e4fafbce66f62e38ce8a7f4f1c734aa012e00211d3d652594e731b4",
    "1a61a90b61f2fee6adf91432a82567df71795576bb3d3698591c957cf3efcbe8",
    "1aaa1925845526c2f35c231db7f4819ad49c8f65f727c8bcdba238cadda0c045",
    "1cd17e120bebd9a1f6ee9bf79cb68b4120ea27599e9062a8f5981121d1633dd7",
    "2a217f1e25115a416058a74cb13d75e652c660ef3211a8e8859fe90870dd5401",
    "2dcc39b3366cec558d1d0d9657ebf02369483d5c0851ab55dd9ff73f4b0ab356",
    "32f215745dda677efea17a6455c32b7c76f41ace2d3841c6142343afc3deeae5",
    "459e53b2dfc698770584ba9212bdc2fd960ccdf096325dce230c24f802fa1737",
    "468222626945a101ec5a748407e49f458fb486d267b5938ba173806eb358663b",
    "486e6df8382d2c6b029a1ef72dbd825e12488693ad65201207fbc32c049ec434",
    "49e6cf1d0f04259de379605168c5ee7fb10a99946ef2dc636032f4c1ef0ed7c0",
    "4bd21617b4a2798d9e8b1857c7e3070c2814d726ecdce90c0b6d53709e034613",
    "4e78a53d1c11e552417fb6355ba28a6fd5bef5b6f8605d18b1fe18bf8e196c46",
    "592fa842b758491eff38260a7d0fb3bb1cd766091a2285ebab7995a36333d95b",
    "5b48f9bd0d29a0f3857aba31ca9aaa28365d43a8607ddc2ffb87e71b1c74eee0",
    "60feaf880d2370d9b4ae638dbe6ec497f603733b909f3ad5d0224f1a3367894d",
    "6191fbe005140822034a4cfc66768d7e7721adac314ef14b5c4df49061f2c6fc",
    "6d6a0dec04da32d77ecbb57a3eb5922f97307b1c396bda2c75ca639aabd69935",
    "70d0ef57ee24ca8b75a1185c4abf8f8a0361359f2d3cda5037fcfd201a77b55e",
    "722a1de8c5c9ce52bbbed556b1a2ed6d79e3afd6153f2645e5b6ab8c898f085c",
    "75b5efc645a17c21e774c7380c83609f6b1dfa32159d567c02474b84506d4cf3",
    "766aed6a3fc70d99b0070fbc4b01bf4b39ff1ccaf82ac61c2b4164dd22698f42",
    "76b1073cd2059558ea0afc2bfc30867e4785f69a027d3a20f1a9430baad5d22a",
    "7eaa3918cee5cf8f4fa0049fe3eee3950891dc3a17c2f8c5ca312d57736cf1fe",
    "7f5b5944dda8fc6b0f1c60c76f1e47bb546a37b6640a1535a8b1160402f75e89",
    "86af5c5de7ae35ca6dc51d4404fcd290f9b48647291974ade42144ff72e6a4fd",
    "8b077e44e493c0a434bc7d79b71ca0be4cbcd85ee77f0145cd73569d4563db03",
    "90b9d99b5884310130225957acf51ef0affa2dcda73443323cc1dd1b3961fbf9",
    "935d4c83efda9e112472cc222e0a28e59a653467590be1e3f44957c205cf6103",
    "9cc00f81134e1b4016905e8e1f131fdbdf3f63d9e23938d8e3f6b9c986db8fed",
    "9cd908523dd3015882b1f6618372e0cd9825cc19ae8bd06f4bf0630b93d26efe",
    "9e2847b95f09b51f3a0ed04e3fe4f2279ef9e1d3f19ef5d70290e9c95d6b4c87",
    "a1440235b46359167ea9e1071f825c9aa93b992ff2683a98389d07e22d9ad460",
    "a19288c1606a09113ff677e5f2e2c0d93ef6d2f46083f51cdfef8a780e30378b",
    "a5c45d6f76daebb358d204c4c89972f226fe127d3f1e78bee9c97d5be118d71b",
    "a7034336003448f7a840c6f20a5c030d77259729cb8e3c5eb8e1dd30c9fef8e6",
    "a92cc78f39913fba6a547d7f4f36c3e8becc7fcdc83924f7ba4aaae5eac5b8f6",
    "ae049b2e45799a01e5506125ea782ea3b7e01c22d693e9c80ea8ebd5a0149193",
    "be76df93c1946a3a52b75b56b78fb914364a5e49acc13f577894f4b1ffee33c2",
    "bfc9b5c7131e7fd6595c6ac3a6b520d7bfc343a33c65bcbe1f38d0e6881955c5",
    "c0289dd79fd734cb304fecb0a85ace505c2ced5537564cebd8c58b1aa3c8de53",
    "c4d4be7c437bfd4a89727707b47fd5b47b11da7aeb3af135dd1367f838623b8d",
    "c61ffabb9499e9c271edc4969149a46612e076331372679ea8790a7c8a5eecdd",
    "cc30b4baf322b75902fe6a11a80b6424570cc28386278cc5e3c27a2e8809a309",
    "cd181c548f26e705fa95fe2e864f01341235c5f4ee9b7ac1f2bb397124926e03",
    "d3550d4ef38850858e75adcddfe42a3d55dcc6c9b0696df012a8e70c5d04b5d3",
    "dc0533a683140fab9233501ccaaa83dcd3f870bf32e05c3f44f42fbdea1638cc",
    "de274855fd7ec95a4f86b001fd77aba120c4e83b13115480a08c7044dc24fa61",
    "de66a3506bcc9b3f698998e5b1f606df62f560ff0a3357a5ed9d435462224481",
    "e182dc6102f82f8750c4cedd6953b381d5690afaee8d7ebd9a80b341c47be710",
    "e1b1301ec90d1d81eb07d1b88cc0977f9e6fd8b1f1cd2cdac1a284b47f1bb24f",
    "ede54793a42363759039f58ddfd7c558977d2827f44dccc373cad1dad9ba8875",
    "f359c834871e03f5b7093ee6a4c3d2ff74d26b0dbbb4d5bc7b1cff0db535cbb3",
    "f7e15ea3b645ca99669bcfeb461ae2f23d2291f29c90fd22883d40cb4d60eb92",
})
_RAMPART = "grace_altus_plateau_main_shaded_castle_ramparts"
_INNER = "grace_altus_plateau_main_shaded_castle_inner_gate"
# The four fixed ladders are registered on map entry. The two kick-down ladders are excluded.
# 地图载入时直接登记这四架固定梯子，另两架需要踢落的梯子不在其中。
_COURT = (1039541582, 58157, 1039541596)
_APPROACH = {
    _INNER: (1039541598, 1039541586, "stone_steps", *_COURT),
    _RAMPART: (*_COURT, 61394, 1039541586),
}


# One passage can feed several pickup walks. Each approved turn ends at a specific landing.
# 一条赐福路线可接出多条取物支路。每个分叉都对应已经核准的落脚点。
class _Passage(NamedTuple):
    floor: str
    roster: str
    turns: dict[int, str]
    tiles: tuple[tuple[str, str], ...] = ()
    meshes: tuple[str, ...] = ()


_CHAMBER = "grace-a05bf539342577"
_PASSAGES = {
    "grace-52dde6705aef97": _Passage(
        "m61", "765c079c80cfde31ced69b8b06f90de030a7f7e337e45f27c74f9323849fea88",
        {
            2: "4effbf1da40106f40a35f4385c10516bd11628d0824c700d8b117156af5c6d25",
            3: "d8d718e39d9956244b1ff4823099ff9c13841b278e6d2e8d8c4476cb2708430e",
        },
        tiles=(("m61_47_45_00", "m61_47_44_00"),),
        meshes=("n61_47_45_00_474500.hkx", "n61_47_44_00_474400.hkx"),
    ),
    "grace-606ceafffe5b70": _Passage(
        "m60", "155c3e43389819c78cf8557a91cccec0dd908142d593892d6833c15683c7d7f2",
        {2: "de5a5339c51d6df8e979da3a12405de9c531e8411281b6eaa663f9de9b140451"},
        tiles=(("m60_39_51_00", "m60_39_52_00"), ("m60_39_51_00", "m60_39_53_00")),
        meshes=("n60_39_51_00_395100.hkx", "n60_39_52_00_395200.hkx", "n60_39_53_00_395300.hkx"),
    ),
    "grace-6849066c297629": _Passage(
        "m61", "dd8ec9943ed415be6ef832cf2f799473af6bd671813cef22f501dc592df4c772",
        {3: "06e2881b8ee1daebeff37a62cd1c3cc661219129f56cfa0793ecba9350575431"},
        tiles=(("m61_47_47_00", "m61_46_47_00"),),
        meshes=("n61_47_47_00_474700.hkx", "n61_46_47_00_464700.hkx"),
    ),
    _CHAMBER: _Passage(
        "m16_00_00_00", "4a6737afafbe87badb4895cdd8d81f7fcfc647c64b7da05be8af2fdf9178709b",
        {1: "54ec7ee177428446e7cdf2647f96e75b965516f33b0f08bf49e0f46951a4416b"},
    ),
    "grace-73ac17329dcb8c": _Passage(
        "m22_00_00_00", "f6c56846834b7a899ee0f2d67c35460800ce14f534c7c878b5973f2b93865de2",
        {
            5: "34500ba23829d36003664a194e8111464fbbe363eb057ee2ba8b82bc8571fb8e",
            7: "1e5738d5c833b4e3dcac47359526884d6350dadf45dcc28fb81d88d5e44ca404",
            8: "9df1b8b781e4444dac2048a138d09f9e31dc08da10c4d54a9305b5bc3bf56e78",
            9: "c31e7acdb5f121b86cc63f274e71a87aa74792237f9811be89324f46687fc921",
            10: "f70b51a4da3660b2178fff4b35394edffc8e4552aa1fb5b759414ea995ce0ed2",
        },
    ),
}


def bind_passages(records):
    """Check each complete branch roster before rebuilding individual routes.
    先核对每条赐福路线下的整组取物支路，再逐条重建。
    """
    groups = {}
    for key, row in records.items():
        passage = row.get("branch", {}).get("passage")
        if passage is not None:
            if passage not in _PASSAGES or "branchRoster" in row:
                raise ValueError(f"Unexpected pickup passage: {key}")
            groups.setdefault(passage, {})[key] = row

    bound = records.copy()
    for passage, group in groups.items():
        roster = tuple(sorted(content_digest([key, row]) for key, row in group.items()))
        if content_digest(roster) != _PASSAGES[passage].roster:
            raise ValueError(f"Changed pickup passage roster: {passage}")
        for key, row in group.items():
            bound[key] = dict(row, branchRoster=roster)
    return bound


def _action(gap):
    if gap["reason"] == "ladder":
        return gap["ladder"]["entity"]
    if gap["reason"] == "native_transfer":
        return gap["transition"]["edge"]
    if gap["reason"] == "switch_door":
        return gap["mechanism"]["entity"]
    return gap["reason"]


def rebuild_branch(route, row, original):
    key = route["id"]
    receipt = route["receipt"]
    sewer = route["origin"] == _ROADSIDE
    branch = row["branch"]
    passage = branch.get("passage")
    survey = _PASSAGES.get(passage)
    roster = _SEWER if sewer else _APPROVED
    if passage is not None:
        roster = row.get("branchRoster")
        if not survey or not isinstance(roster, tuple) or content_digest(roster) != survey.roster:
            raise ValueError(f"Unverified pickup passage: {key}")
        row = {name: value for name, value in row.items() if name != "branchRoster"}
    if (content_digest([key, row]) not in roster or route["origin"] != row["origin"]
            or not original["canDepart"] or not all(link["forward"] for link in original["links"])
            or all(link["reverse"] for link in original["links"]) or route.get("fieldVerified")
            or route["guide"]["length"] != row["priorMeters"]
            or any(receipt.get(k) for k in ("trigger", "walls", "locks", "portcullis", "crossMap", "variant"))):
        raise ValueError(f"Unapproved pickup branch: {key}")

    parts, anchors, gaps = branch["parts"], branch["anchors"], branch["steps"]
    if len(gaps) + 1 != len(parts) or len(anchors) != len(parts):
        raise ValueError(f"Unexpected pickup spans: {key}")
    if survey:
        floor, turns = survey.floor, survey.turns
        stamp = content_digest([passage, route["origin"], parts[:-1], gaps,
                                parts[-1]["faces"][0], parts[-1]["points"][0], anchors[-1][0]])
        tiles = survey.tiles or ((floor, floor),)
        # The approved exits lie on neighboring tiles. Match each endpoint to its own supporting face.
        # 核准的终点分布在相邻地块，逐条核对各自的落脚地面与终点地块。
        if survey.meshes and "m" + parts[-1]["faces"][-1][0][1:12] != receipt["endMap"]:
            raise ValueError(f"Unexpected pickup endpoint tile: {key}")
        if (turns.get(len(gaps)) != stamp or (receipt["map"], receipt["endMap"]) not in tiles
                or not anchors[-1][0] or not all(p["reverse"] for p in original["parts"])):
            raise ValueError(f"Unverified pickup turn: {key}")
    else:
        floor = "m35_00_00_00" if sewer else "m60"
        approach = _PIPE[:len(gaps)] if sewer else _APPROACH[route["origin"]]
    if sewer and gaps[0]["reason"] == "ladder":
        approach = _EAST[:len(gaps)]
        if parts != route["parts"] or any(gap.get("forwardOnly") is not True for gap in gaps[1:]):
            raise ValueError(f"Unconfirmed pipe jump: {key}")
    if not passage and tuple(map(_action, gaps)) != approach:
        raise ValueError(f"Unexpected pickup actions: {key}")
    for end in (0, -1):
        if (anchors[end][end] != original["parts"][end]["anchors"][end]
                or any(parts[end][attr][end] != route["parts"][end][attr][end] for attr in ("points", "faces"))):
            raise ValueError(f"Shifted pickup endpoint: {key}")
    if receipt.get("interaction") and row["guide"]["steps"][-1][3:] != route["guide"]["steps"][-1][3:]:
        raise ValueError(f"Changed pickup interaction: {key}")

    links = [transfer(gap, parts[i]["points"][-1], parts[i + 1]["points"][0]) for i, gap in enumerate(gaps)]
    if (any(link["reverse"] or not link["forward"] for link in links)
            or row["guide"]["length"] != walk_meters(parts)
            or row["guide"]["relief"] != walk_relief(parts, links)):
        raise ValueError(f"Invalid pickup branch: {key}")
    floors = []
    for part, stops in zip(parts, anchors, strict=True):
        faces = part["faces"]
        joins = [i for i, (a, b) in enumerate(zip(faces, faces[1:])) if a[0] != b[0]]
        if survey and survey.meshes:
            aligned = all(mesh in survey.meshes for mesh, _ in faces)
        elif sewer or passage:
            aligned = all(mesh.startswith("n" + floor[1:] + "_") for mesh, _ in faces)
        else:
            aligned = all(mesh == "n60_39_54_00_395400.hkx" for mesh, _ in faces)
        if (len(stops) != len(part["points"]) or part["joins"] != joins or len(part["trace"]) != len(faces) + 1
                or not aligned):
            raise ValueError(f"Wrong floor on pickup branch: {key}")
        floors.append(dict(anchors=stops, floor=floor, reverse=True))
    receipt.update(gaps=gaps, count=sum(len(p["faces"]) for p in parts),
                   reverse=branch["reverse"], joins=sum(len(p["joins"]) for p in parts))
    route["parts"] = parts
    route.pop("terrain", None)
    route.pop("contours", None)
    return dict(original, parts=floors, links=links)


def platform_approach(key, row):
    """Match the original platform roster only after verifying the full exit.
    先复验完整的出口记录，再按原名册核对升降机去程。
    """
    if "outlet" not in row:
        return row
    ladder = _LADDER_EXITS.get(key)
    if not ladder or ladder[3][0] != "event_lift" or content_digest(row["outlet"]) != ladder[1]:
        raise ValueError("Changed platform exit")
    return {k: v for k, v in row.items() if k != "outlet"}


def outlet_evidence(projected, connection, outlet):
    """Expose only the reviewed entry points and the final grace.
    只开放核准的返程入口和终点赐福。
    """
    raw, proof = outlet["raw"], outlet["proof"]
    check_connection(proof, content_digest(raw), raw)
    ladder = _LADDER_EXITS.get(projected["id"])
    origin = ladder[0] if ladder else _ROADSIDE
    if (projected["origin"] != origin or raw["origin"] != origin or raw["version"] != projected["version"]
            or raw["id"] != projected["id"] + "-exit" or proof["canDepart"]
            or any(not link["forward"] or link["reverse"] for link in proof["links"])):
        raise ValueError("Invalid pickup outlet direction")
    if ladder:
        _, survey, approach, before, after = ladder
        if (content_digest(outlet) != survey or content_digest(projected) != approach
                or tuple(link["kind"] for link in connection["links"]) != before
                or tuple(link["kind"] for link in proof["links"]) != after
                or any(not link["forward"] or link["reverse"] for link in connection["links"])):
            raise ValueError("Changed ladder approach or outlet")
        # Only the ladder head and the grace connect. The intermediate landing cannot serve as a shortcut.
        # 只从梯顶进入出口，再回到赐福。中途的落脚点不参与接续。
        joints = ((0, len(before), 0), (len(after), 0, -1))
    else:
        if tuple(map(_action, raw["receipt"]["gaps"])) != (35001562, 35001588, 35001542):
            raise ValueError("Invalid pipe outlet direction")
        joints = ((0, 14, 0), (2, 8, 0), (3, 0, -1))

    floors = [dict(part, anchors=[None] * len(part["anchors"])) for part in proof["parts"]]
    for i, j, point in joints:
        src, dst = proof["parts"][i], connection["parts"][j]
        anchor = src["anchors"][point]
        if (not anchor or anchor != dst["anchors"][0] or src["floor"] != dst["floor"]
                or raw["parts"][i]["points"][point] != projected["parts"][j]["points"][0]):
            raise ValueError("Shifted pickup outlet anchor")
        floors[i]["anchors"][point] = anchor
    return dict(proof, parts=floors)


def index_outlets(records, catalog, rules):
    """Verify each one-way pickup branch and the gates on its exit.
    逐段核对单向取物支路和出口的通行条件。
    """
    gates = rules.get("gates", {})
    for key, row in records.items():
        passage = row.get("branch", {}).get("passage")
        if not passage:
            continue
        # The arena lies beyond the chamber pickups. Only the exact exit turn requires victory.
        # 拷问所的战场在取物点之后，只有沿核准的出口离开时才核对战斗记录。
        expected = ["flag:16000860"] if passage == _CHAMBER else ()
        if (rules.get("returnVia", {}).get(key) != [passage] or key not in rules["oneWay"]
                or key in gates or gates.get(passage, ()) != expected
                or any(name in rules.get(kind, {}) for name in (key, passage)
                       for kind in ("terrain", "thresholds", "returns"))):
            raise ValueError(f"Changed pickup passage exit: {key}")
    outlets = [(key, row["outlet"]["via"]) for key, row in records.items() if "outlet" in row]
    if not outlets:
        return
    index = rules.setdefault("returnVia", {})
    for owner, via in outlets:
        ladder = _LADDER_EXITS.get(owner)
        if ladder and content_digest(records[owner]["outlet"]) != ladder[1]:
            raise ValueError("Changed ladder exit group")
        origin = ladder[0] if ladder else _ROADSIDE
        eligible = {s["access"]["routeId"] for row in catalog["sources"] for s in row["sites"]
                    if s["access"]["level"] == "walk" and s["access"]["origin"] == origin}
        eligible.intersection_update(rules["oneWay"])
        for name in ("gates", "terrain", "thresholds", "returns"):
            eligible.difference_update(rules.get(name, {}))
        members = set(via) | {owner}
        if (owner in via or not members <= eligible or members.intersection(index)
                or any(owner not in refs or key in refs or refs != sorted(set(refs)) or not set(refs) <= members
                       for key, refs in via.items())):
            raise ValueError("Unbound pickup return route")
        index.update(via)
