"""Build one immutable terrain object per projected navigation mesh.
按导航网格生成独立、可复验的地形对象。
"""
from __future__ import annotations

import gzip
from hashlib import sha256
from pathlib import Path

import numpy as np
import orjson
import shapely as sh

from .hypsometry import BAND_HEIGHT, samples

CONTOUR_INTERVAL = 2


def contour_lines(vertices, count):
    # Intersect polygon edges with horizontal planes. Skip ambiguous multi-crossings.
    # 把地形边和水平面相交。交点多于两个时不猜测连接次序。
    face = np.repeat(np.arange(len(count)), count)
    following = np.arange(1, len(vertices) + 1)
    following[count.cumsum() - 1] = np.r_[0, count.cumsum()[:-1]]
    a, b = vertices, vertices[following]
    lo = np.floor(np.minimum(a[:, 1], b[:, 1]) / CONTOUR_INTERVAL).astype(int) + 1
    hi = np.floor(np.maximum(a[:, 1], b[:, 1]) / CONTOUR_INTERVAL).astype(int)
    n = hi - lo + 1
    idx = np.repeat(np.arange(len(n)), n)
    h = (np.repeat(lo - n.cumsum() + n, n) + np.arange(len(idx))) * CONTOUR_INTERVAL
    p = a[idx]
    d = b[idx] - p
    pt = (p + d * ((h - p[:, 1]) / d[:, 1])[:, None])[:, [0, 2]]
    order = np.lexsort((h, face[idx]))
    f = face[idx[order]]
    pair = np.r_[0, np.flatnonzero((np.diff(f) != 0) | (np.diff(h[order]) != 0)) + 1, len(f)]
    k = pair[:-1][np.diff(pair) == 2]
    ends = pt[order[np.c_[k, k + 1]]]
    valid = np.linalg.norm(ends[:, 0] - ends[:, 1], axis=1) > 0.001
    return f[k[valid]], ends[valid].round(3), h[order[k[valid]]]


def _line_levels(segments, altitudes, strokes):
    # Match every vertex retained by simplification. A shared point may span several floors.
    # 简化后保留的顶点须共同指向同一高度。同一投影点可能落在多个楼层。
    heights = {}
    for (a, b), height in zip(segments.tolist(), altitudes.tolist(), strict=True):
        for point in (a, b):
            heights.setdefault(tuple(point), set()).add(height)
    values = []
    for line in strokes:
        common = set.intersection(*(heights[tuple(p)] for p in line))
        values.append(common.pop() if len(common) == 1 else None)
    return values


def _rings(polygons, step=None):
    merged = sh.union_all(polygons, grid_size=step).simplify(.14)
    if step is not None:
        merged = sh.make_valid(merged)
    surface = sh.set_precision(merged, .001)
    return [sh.get_coordinates(r).round(3).tolist() for r in sh.get_rings(sh.get_parts(surface))]


def surface(flat, counts, centers, *, relief=False):
    if (counts.ndim != 1 or counts.dtype.kind not in "iu" or not counts.size or counts.min() < 3
            or flat.shape != (counts.sum(), 3)
            or centers.shape != (len(counts), 3) or not np.isfinite(flat).all()
            or not np.isfinite(centers).all()):
        raise ValueError("Invalid navigation mesh")
    # Translate the horizontal axes only. Vertical bands share world heights across seams.
    # 仅平移水平坐标，两侧地块沿用相同的世界高度分层。
    levels = np.floor(centers[:, 1] / BAND_HEIGHT).astype(int)
    origin = np.floor(flat.min(axis=0))
    local = flat.copy()
    local[:, 0] -= origin[0]
    local[:, 2] -= origin[2]
    counts = counts.astype(np.int64, copy=False)
    indices = np.repeat(np.arange(len(counts)), counts)
    polygons = sh.polygons(sh.linearrings(local[:, [0, 2]], indices=indices))
    valid = sh.is_valid(polygons) & (sh.area(polygons) > 1e-6)
    face, cuts, altitudes = contour_lines(local, counts)
    elevations = []
    layers, repaired = [], []
    for h in np.unique(levels):
        match = (levels == h) & valid
        if not match.any():
            continue
        height = int(h) * BAND_HEIGHT
        try:
            rings = _rings(polygons[match])
        except sh.errors.GEOSException:
            # Only overlapping projected edges need the centimetre precision fallback.
            # 仅在投影边界重合时使用厘米网格重算。
            rings = _rings(polygons[match], .01)
            repaired.append(height)
        strokes = []
        keep = match[face]
        if keep.any():
            lines = sh.get_parts(sh.line_merge(sh.multilinestrings(cuts[keep])))
            strokes = [sh.get_coordinates(p).round(3).tolist()
                       for p in sh.simplify(lines[sh.length(lines) > 1.2], .12)]
        layers.append([height, rings, strokes])
        if relief:
            elevations.append(_line_levels(cuts[keep], altitudes[keep], strokes))
    geometry = {"origin": origin.tolist(), "layers": layers}
    if relief:
        grids = samples(local, counts, levels, valid, [row[0] for row in layers])
        geometry["relief"] = list(zip(grids, elevations, strict=True))
    return geometry, repaired


def render(path: Path, expected: dict, source_digest: str):
    with np.load(path) as mesh:
        flat, counts, centers = mesh["flat"], mesh["count"], mesh["cent"]
        source = str(mesh["digest"])
    if source != source_digest or len(counts) != expected["faces"] or path.stem != expected["tile"]:
        raise ValueError(f"Unexpected mesh: {path.stem}")
    field = path.stem.startswith(("m60_", "m61_", "m12_"))
    geometry, repaired = surface(flat, counts, centers, relief=field)
    # Reproduce the sealed outlines byte for byte before attaching the height samples.
    # 添加高度样本之前，先逐字节复现封存的地面轮廓。
    relief = geometry.pop("relief", None)
    packed = gzip.compress(orjson.dumps(geometry), compresslevel=6, mtime=0)
    digest = sha256(packed).hexdigest()
    if (digest != expected["hashAll"] or len(packed) != expected["both"]
            or len(geometry["layers"]) != expected["layers"] or repaired != expected.get("fixed", [])):
        raise ValueError(f"Geometry mismatch: {path.stem} {digest} {len(packed)}")
    outline = (digest, len(packed))
    if relief is not None:
        geometry["relief"] = relief
        packed = gzip.compress(orjson.dumps(geometry), compresslevel=6, mtime=0)
        digest = sha256(packed).hexdigest()
    metadata = dict(id=path.stem, outline=outline, sha256=digest, size=len(packed), origin=geometry["origin"],
                    low=flat.min(axis=0).tolist(), high=flat.max(axis=0).tolist())
    return metadata, packed
