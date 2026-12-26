"""Reconcile published anchors, conversion tables and scene-local positions.
按已发布地标、原版转换表及场景局部位置核对定位。
"""

import json
import math
from collections import defaultdict
from pathlib import Path

from scripts.map_calibration import display_calibrations, grid_pixel, grid_world, project_pixel


def linked_offsets(result, extra, raw):
    # These two map links have no base-point flag in the conversion snapshot.
    # 转换快照缺少两条场景连接记录的基准点标志，所以必须核对原始参数。
    records = {row["id"]: row["cells"] for row in raw}
    for link, area, parent, child, panel, expected in (
        (106, 10, 0, 1, "M00", 6),
        (125, 12, 2, 8, "M01", 4),
    ):
        src = f"m{area:02}_{parent:02}_00_00"
        dst = f"m{area:02}_{child:02}_00_00"
        r = records[link]
        for side, scene in (("src", parent), ("dst", child)):
            scene_key = tuple(r[side + k] for k in ("AreaNo", "GridXNo", "GridZNo"))
            if scene_key != (area, scene, 0) or r["isBasePoint"] != 1:
                raise ValueError(("Unexpected map link", link, side, scene_key))

        # Compare every adjoining tile against the archive and the published parent anchors.
        # 逐一比对游戏中相邻区块、归档转换表和父场景已有地标。
        tiles = {}
        for t in records.values():
            if (t["srcAreaNo"], t["srcGridXNo"], t["srcGridZNo"], t["dstAreaNo"], t["isBasePoint"]) != (
                area,
                parent,
                0,
                60,
                1,
            ):
                continue
            i, j = t["dstGridXNo"], t["dstGridZNo"]
            tiles[i, j] = grid_pixel(i, j, t["dstPosX"] - t["srcPosX"], t["dstPosZ"] - t["srcPosZ"])
        if len(tiles) != expected or len(extra[src]) != expected:
            raise ValueError(("Incomplete parent calibration", src))
        x, y = next(iter(tiles.values()))
        if not all(math.dist((x, y), v) <= 0.001 for v in tiles.values()):
            raise ValueError(("Inconsistent tile offsets", src))
        if not all(p == panel and math.dist((x, y), (u, v)) <= 0.001 for p, u, v in extra[src]):
            raise ValueError(("Inconsistent archived offsets", src))
        old = result[src]
        if old["master"] != panel or math.dist((x, y), (old["offsetX"], old["offsetY"])) > 3:
            raise ValueError(("Conflicting published landmarks", src))

        # Align corresponding game positions. The map's vertical axis points south.
        # 将场景中的对应点对齐。地图纵坐标向南增大。
        result.setdefault(
            dst,
            dict(
                master=panel, confidence="linked_scene", anchorCount=expected,
                maxResidualPixels=round(max(math.dist((x, y), v) for v in tiles.values()), 6),
                offsetX=round(x + r["srcPosX"] - r["dstPosX"], 6),
                offsetY=round(y - r["srcPosZ"] + r["dstPosZ"], 6),
            ),
        )


def site_anchor_calibrations(table, anchors):
    # If decorative markers conflict, require two agreeing game projections.
    # 装饰性地标发生冲突时，至少两处游戏投影一致才可补录。
    result = display_calibrations(table, anchors)
    pure = dict(
        records=[
            r
            for r in anchors["records"]
            if (r.get("marker") or r.get("anchor") or {}).get("sourceType") == "local_game_projection"
        ]
    )
    for key, row in display_calibrations(pure).items():
        if row.get("anchorCount", 0) >= 2:
            result.setdefault(key, row)
    return result


def calibrations(anchors: Path, conversions: Path):
    def read(path):
        return json.loads(path.read_bytes())

    result = site_anchor_calibrations(
        read(anchors / "formal-map-anchor-index.json"),
        read(anchors / "route-map-anchor-bindings.json"),
    )
    # All base points must agree before a conversion can replace a missing anchor.
    # 只有各个基准点彼此吻合时，才能用转换表补足缺失的地标。
    extra = defaultdict(list)
    for edition in ("base", "dlc"):
        data = read(conversions / f"mapforgoblins-map-conversions-{edition}-20260818.json")
        for _, a, b, c, sx, _, sz, d, i, j, x, _, z, basepoint in data["records"]:
            if basepoint == 1 and d in (60, 61):
                mid = f"m{int(a):02}_{int(b):02}_{int(c):02}_00"
                layer = "M01" if a == 12 else "M10" if d == 61 else "M00"
                extra[mid].append((layer, *grid_pixel(i, j, x - sx, z - sz)))
    for key, records in extra.items():
        layer, x, y = records[0]
        delta = max(math.dist((x, y), point) for _, *point in records)
        if delta < 0.11 and all(p == layer for p, *_ in records):
            result.setdefault(key, dict(
                master=layer, offsetX=x, offsetY=y, anchorCount=len(records),
                confidence="legacy_conversion", maxResidualPixels=round(delta, 6),
            ))
    linked_offsets(result, extra, read(conversions / "WorldMapLegacyConvParam.json")["rows"])
    return result


def locate(table, mid, position):
    """Return source map class, atlas layer, uncropped pixel, walking tile and destination.
    返回场景类别、底图层、裁切前的像素、步行地块与导航目标。
    """
    x, y, z = position
    area, i, j, scale = mid.split("_")
    if area in ("m60", "m61"):
        # Only the units digit encodes tile width. Keep the scene variant in the walking tile.
        # 地块宽度只由个位编码。步行地块须保留原场景版本。
        level = int(scale[1])
        if level > 2:
            raise ValueError(f"unknown grid scale: {mid}")
        u, v = grid_world(int(i), int(j), x, z, level=level)
        tile = f"{area}_{int(u // 256):02}_{int(v // 256):02}_{scale[0]}0"
        pixel = grid_pixel(int(i), int(j), x, z, level=level)
        return ("special" if level else "outdoor", "M00" if area == "m60" else "M10", pixel, tile, [u, y, v])
    calibration = table.get(mid)
    pixel = project_pixel(calibration, {"x": x, "z": z})
    if not pixel:
        raise ValueError(f"no consistent map anchors: {mid}")
    return "indoor", calibration["master"], (pixel["x"], pixel["y"]), mid, position
