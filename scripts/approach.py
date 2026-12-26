"""Resolve required equipment at each local approach.
按当地路线整理玩家出发前需要的物品。
"""

# A held door key can be reused. Seal costs belong only to the local entrance.
# 门钥匙只需持有。封印的消耗量取自当地入口，与玩家的远程起点无关。
_RIDING = {
    "mistAscent": "请先结束多人联机。在东坡山脚骑上灵马，分八次二段跳登上山脊。第 1、2、5 跳先原地起跳，离地后再推方向。",
    "coffinRim": "到石棺东侧的岩坡后召唤灵马，朝南偏西二段跳上石棺的低沿，站稳后下马。",
    "coastPassage": "请在竖井入口下马，分四次落到海底隧道。往东走过灵体蠕虫后，再骑灵马向北越过两道石沿，下马沿缓坡出洞。",
    "rabbathSpring": "若灵魂气流尚未解封，请敲开拉巴斯魔法师塔内西南侧的隐藏墙，打碎露台上的封印石堆，再回塔北借气流跳到螺旋梯。",
    "siofraSpring": "从希芙拉河岸往东走，骑灵马从断桥下的白色气流跳到桥上。",
    "west_spring": "打碎高崖上的封印石堆后，从劳弗古遗迹西方的赐福出发，骑灵马借崖下的气流跳上东北侧高台。",
    "ornis_spring": "废墟北侧的气流可以直接起跳。骑灵马朝南偏西跳到废墟下层。",
    "spring_lower": "第一股气流的封印石堆在南边的坡上。只有前往山顶时才需要第二股气流。",
}
_APPROACHES = {
    "grace_gravesite_plain_cerulean_coast_cerulean_coast_west": "竖井里要先下马，分四次落到海底隧道。经过巨型龙虾后，请召唤灵马越过西侧出口的两层岩台，站稳后再下马。",
    "grace_caelid_greyoll_s_dragonbarrow_lennes_rise": "骑马借灵魂气流上屋顶，落到阳台后再下马。",
    "grace_shadow_keep_scaduview_hinterland": "从巫者村下到塔顶阳台时要骑灵马。请沿岩台往下走。",
}
_STATUES = {
    "grace_caelem_ruins": "荒废废墟楼梯口有白雾时，请在东侧下马，面向南方的小恶魔雕像使用一把石剑钥匙。",
    "grace_moonlight_altar": "月之贵族废墟的幻影地板下有地下室。若封印尚在，请在小恶魔雕像前用一把石剑钥匙。",
    "grace_altus_plateau_mt_gelmir_seethewater_river": "威达姆废墟高处的楼梯口有白雾时，请在小恶魔雕像前用一把石剑钥匙。",
    "grace_altus_plateau_main_wyndham_catacombs": "爬上长梯后，沿上层走廊到小恶魔雕像前，使用一把石剑钥匙。",
    "grace_limgrave_main_summonwater_village_outskirts": "水唤村东南侧的地下室由雾墙封住时，请在石阶口的小恶魔雕像前用一把石剑钥匙。",
}


def passage(access, items, index, mounted):
    route, origin = access["routeId"], access["origin"]
    entry = index["passages"].get(route)
    kind = entry["kind"] if isinstance(entry, dict) else entry
    if kind == "study_hall":
        return "item_carian_inverted_statue", 1, "首次倒转书斋时，请先从菈妮处取得颠倒像，再把它放到书斋入口的台座上。"
    if kind in {"rauh_seal", "belfry_seal"}:
        return "item_imbued_sword_key", 1, "钟楼传送门有封印时，请在自己的世界里解除封印。门已开启就能直接传送。"
    if kind == "stonesword_seal":
        count = entry.get("quantity", 1) if isinstance(entry, dict) else 1
        if type(count) is not int or count not in (1, 2):
            raise ValueError(f"Invalid seal cost: {route}")
        hint = _STATUES.get(origin) if count == 1 else None
        return "item_stonesword_key", count, hint or "如果小恶魔雕像旁的雾门仍在，请先解除封印。"
    if kind and (kind not in _RIDING or route not in mounted):
        raise ValueError(f"Unrecognized passage: {route}")
    if route in mounted or "weapon_twinblade" in items:
        if index["harvests"].get(route, {}).get("requiresMount"):
            hint = "下马会缩小采集范围，请在马背上直接采集。"
        elif "weapon_twinblade" in items:
            hint = "请骑灵马二段跳越过南墙。"
        else:
            hint = _RIDING.get(kind) or _APPROACHES.get(origin, "途中要骑灵马二段跳越过岩台。")
        return "item_spectral_steed_whistle", 1, "请先确认能召唤灵马。" + hint
    if origin == "grace_farum_dragon_temple_lift":
        return "item_stonesword_key", 2, "首次前往龙教堂升降机时，请在小恶魔像处解除封印。"
    return None


def equipment(catalog, index):
    items = {row["id"] for row in catalog["items"]}
    mounted = set(index["mounted"])
    result = {}
    for source in catalog["sources"]:
        for site in source["sites"]:
            access = site["access"]
            route = access["routeId"]
            if not route:
                continue
            needs = [{"itemId": key, "quantity": 1} for key in index["doorKeys"].get(route, [])]
            entry = passage(access, source["items"], index, mounted)
            if entry:
                item, quantity, hint = entry
                needs.append({"itemId": item, "quantity": quantity, "hint": hint})
            if not needs:
                continue
            keys = {row["itemId"] for row in needs}
            if not keys <= items or len(keys) != len(needs) or result.setdefault(route, needs) != needs:
                raise ValueError(f"Invalid equipment for route: {route}")
    return result
