"""Fit exact anchors in master-map pixels. 用精确地标校准底图像素位置。"""

from __future__ import annotations

import math
import re
from collections import defaultdict
from collections.abc import Iterable
from statistics import median
from typing import Any, NamedTuple

MAP_RE = re.compile(r"\b(m\d+_\d+_\d+_\d+)\b", re.IGNORECASE)
AREA_GRID_RE = re.compile(r"m(60|61)_(\d+)_(\d+)_\d+")
MAX_CALIBRATION_RESIDUAL = 8.0
GRID_FORMULA = "pixelX=gridX*256+128+x-7168;pixelY=16640-(gridZ*256+128+z)"

Calibration = dict[str, Any]


class Anchor(NamedTuple):
    master: str
    x: float
    z: float
    pixel_x: float
    pixel_y: float
    node: str | None

    def residual(self, u: float, v: float) -> float:
        return abs(u - self.pixel_x) + abs(v - self.pixel_y)


def normalize_map_id(value: Any) -> str | None:
    match = MAP_RE.search(str(value or ""))
    return match.group(1).lower() if match else None


def xyz(value: Any) -> tuple[float, float, float] | None:
    try:
        if isinstance(value, dict):
            return float(value["x"]), float(value["y"]), float(value["z"])
        if isinstance(value, list) and len(value) >= 3:
            return float(value[0]), float(value[1]), float(value[2])
    except (KeyError, TypeError, ValueError, OverflowError):
        return None
    return None


def _groups(payloads: Iterable[dict], *, formal: bool) -> dict[str, list[Anchor]]:
    groups: dict[str, list[Anchor]] = defaultdict(list)
    for payload in payloads:
        for row in payload.get("records", []):
            if row.get("bindingStatus") != "exact":
                continue
            world = row.get("gameWorld") or {}
            map_id = normalize_map_id(world.get("mapId"))
            position = world.get("position")
            marker = row.get("marker")
            # Formal bindings require a complete position. Display anchors may omit height.
            # 正式绑定要求完整的三维位置。显示用地标可以缺少高度。
            if formal:
                point = xyz(position)
                if not point or not all(map(math.isfinite, point)):
                    continue
                x, _, z = point
            else:
                marker = marker or row.get("anchor")
                if not isinstance(position, dict):
                    continue
                x, z = position.get("x"), position.get("z")
            if not map_id or not marker or marker.get("master") not in ("M00", "M01", "M10"):
                continue
            pixel = marker.get("pixel") or {}
            u, v = pixel.get("x"), pixel.get("y")
            if not all(type(n) in (int, float) and math.isfinite(n) for n in (x, z, u, v)):
                continue
            node = row.get("formalNodeId") or row.get("routeNodeId")
            groups[map_id].append(Anchor(marker["master"], float(x), float(z), float(u), float(v), node))
    return groups


def _affine(map_id: str, anchors: list[Anchor], *, formal: bool) -> Calibration | None:
    masters = {a.master for a in anchors}
    if len(masters) != 1:
        return None
    master = masters.pop()
    # Reject a single outlier before rounding. A median alone can conceal a shifted marker.
    # 须在舍入前逐点检查误差，因为中位数可能掩盖个别地标的偏移。
    dx = median(a.pixel_x - a.x for a in anchors)
    dy = median(a.pixel_y + a.z for a in anchors)
    residual = max(a.residual(a.x + dx, dy - a.z) for a in anchors)
    if not math.isfinite(residual) or residual > MAX_CALIBRATION_RESIDUAL:
        return None
    result: Calibration = {"mapId": map_id, "master": master}
    if not formal:
        result.update(signX=1, signZ=-1)
    result.update(
        offsetX=round(dx, 6),
        offsetY=round(dy, 6),
        anchorCount=len(anchors),
        maxResidualPixels=round(residual, 6),
        confidence="exact_map_affine" if len(anchors) >= 2 else "single_exact_anchor",
    )
    if formal:
        result.update(projectionId=f"{map_id}-to-{master}:pixelX=x+{dx:.6f};pixelY={dy:.6f}-z", kind="affine")
    else:
        result["anchorNodeIds"] = sorted(a.node for a in anchors if a.node)
    return result


def project_pixel(calibration: Calibration | None, position: dict | None) -> dict[str, float] | None:
    """Keep the same precision as the published affine label.
    换算结果与已发布的变换说明都保留六位小数。
    """
    if not calibration or not position:
        return None
    try:
        x = float(calibration.get("signX", 1)) * float(position["x"]) + float(calibration["offsetX"])
        y = float(calibration.get("signZ", -1)) * float(position["z"]) + float(calibration["offsetY"])
    except (KeyError, TypeError, ValueError):
        return None
    if not math.isfinite(x) or not math.isfinite(y):
        return None
    return {"x": round(x, 6), "y": round(y, 6)}


def grid_world(i: int, j: int, x: float, z: float, *, level: int = 0) -> tuple[float, float]:
    width = 256 * (2**level)
    return i * width + width // 2 + x, j * width + width // 2 + z


def grid_pixel(i: int, j: int, x: float, z: float, *, level: int = 0) -> tuple[float, float]:
    u, v = grid_world(i, j, x, z, level=level)
    return world_pixel(u, v)


def world_pixel(u: float, v: float) -> tuple[float, float]:
    return u - 7168, 16640 - v


def area_grid_calibration(map_id: str, anchors: Iterable[Anchor] | None = None) -> Calibration | None:
    """Check display grids against matching anchors when supplied.
    显示用格网须与传入的同底图地标逐点比对。
    """
    match = AREA_GRID_RE.fullmatch(map_id)
    if not match:
        return None
    area, i, j = map(int, match.groups())
    # Include both verified margins of the Shadow Realm, including the eastern summit.
    # 幽影之地东西两侧均已校准，东侧包括狂龙所在的峰顶。
    west, east = (33, 54) if area == 60 else (42, 57)
    if not west <= i <= east:
        return None
    master = "M00" if area == 60 else "M10"
    rows = [a for a in anchors or () if a.master == master]
    residual = max((a.residual(*grid_pixel(i, j, a.x, a.z)) for a in rows), default=None)
    if residual is not None and residual > MAX_CALIBRATION_RESIDUAL:
        return None
    result: Calibration = {"mapId": map_id, "master": master}
    if anchors is not None:
        result.update(signX=1, signZ=-1)
    dx, dy = grid_pixel(i, j, 0, 0)
    result.update(
        gridX=i,
        gridZ=j,
        offsetX=dx,
        offsetY=dy,
        anchorCount=len(rows),
        maxResidualPixels=round(residual, 6) if rows else None,
        confidence="area_grid_formula_cross_checked" if rows else "area_grid_formula",
    )
    if anchors is None:
        result.update(projectionId=f"{map_id}-to-{master}:{GRID_FORMULA}", kind="area_grid")
    else:
        result["sourceEvidence"] = [
            "data/v1/source-snapshots/mapforgoblins-boss-positions-20260818.json:area/grid/map-instance-contract",
            "data/v1/source-snapshots/mapforgoblins-map-conversions-base-20260818.json:master-grid-origin",
            "data/v1/source-snapshots/mapforgoblins-map-conversions-dlc-20260818.json:master-grid-origin",
            f"map-projection:{GRID_FORMULA}",
        ]
    return result


def _fit(payloads: Iterable[dict], *, formal: bool, grid_maps: Iterable[str] = ()) -> dict[str, Calibration]:
    groups = _groups(payloads, formal=formal)
    result = {}
    for map_id, anchors in sorted(groups.items()):
        calibration = _affine(map_id, anchors, formal=formal)
        if calibration is not None:
            result[map_id] = calibration
    for map_id in sorted(grid_maps):
        grid = area_grid_calibration(map_id, groups.get(map_id, ()))
        if grid is not None:
            result[map_id] = grid
    return result


def route_frames(sites: Iterable[dict]) -> dict[str, dict]:
    """Retain the display origin for each calibrated coordinate frame.
    按已校准的位置保留各坐标系在底图上的原点。
    """
    groups = defaultdict(list)
    for site in sites:
        position = xyz(site.get("position"))
        pixel = site.get("pixel")
        if position and pixel and site.get("map") and site.get("panel"):
            groups[site["map"]].append(Anchor(site["panel"], position[0], position[2], *pixel, None))
    frames = {}
    for tile, anchors in groups.items():
        if AREA_GRID_RE.fullmatch(tile):
            fit = area_grid_calibration(tile, anchors)
            if not fit:
                if area_grid_calibration(tile):
                    raise ValueError(f"Inconsistent grid calibration: {tile}")
                continue
            # Outdoor routes already use world coordinates. Applying the grid offset twice displaces the line.
            # 户外路线已经使用世界坐标。再次加上格网偏移会把路线画到别处。
            offset = world_pixel(0, 0)
        else:
            fit = _affine(tile, anchors, formal=False)
            if not fit or fit["maxResidualPixels"] > .003:
                continue
            offset = fit["offsetX"], fit["offsetY"]
        if fit:
            frames[tile] = {"layer": fit["master"], "point": list(offset)}
    return frames


def route_frame(frames: dict[str, dict], tile: str) -> dict:
    if tile in frames:
        return frames[tile]
    # A traversed outdoor tile may have no pickups. Its grid still fixes the display origin.
    # 途经的户外格网可能没有拾取点，仍可用格网确定底图原点。
    fit = area_grid_calibration(tile)
    if fit:
        return {"layer": fit["master"], "point": list(world_pixel(0, 0))}
    raise ValueError(f"Missing map calibration: {tile}")


def formal_calibrations(formal_payload: dict) -> dict[str, Calibration]:
    return _fit([formal_payload], formal=True)


def display_calibrations(*payloads: dict, grid_maps: Iterable[str] = ()) -> dict[str, Calibration]:
    return _fit(payloads, formal=False, grid_maps=grid_maps)
