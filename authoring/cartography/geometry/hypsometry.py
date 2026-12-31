"""Sample the original terrain at two-metre intervals within each elevation band.
在各高度带内，每隔两米从原始地形面采样海拔。
"""
from base64 import b64encode

import numpy as np
import shapely as sh


_SPACING = 2
BAND_HEIGHT = 12
_BATCH = 65536
_MAX_CELLS = 1 << 20


def _cross(a, b):
    return a[:, 0] * b[:, 1] - a[:, 1] * b[:, 0]


def _triangles(local, counts, valid):
    """Keep the source fan unless it crosses the boundary of a concave face.
    沿用原始顶点顺序做扇形剖分。扇形越过凹面边界时改用约束三角剖分。
    """
    start = counts.cumsum() - counts
    sizes = np.where(valid, counts - 2, 0)
    face = np.repeat(np.arange(len(counts)), sizes)
    root = start[face]
    # Local offsets restart at the first edge after each fan centre.
    # 每块面的扇形都从首顶点之后的第一条边开始。
    offset = np.arange(len(face)) - (sizes.cumsum() - sizes)[face]
    j = root + offset + 1
    triangles = local[np.column_stack((root, j, j + 1))]
    a, b, c = triangles.transpose(1, 0, 2)[:, :, ::2]
    area = _cross(b-a, c-a)
    signs = np.zeros((2, len(counts)), dtype=bool)
    signs[0, face[area > 0]] = True
    signs[1, face[area < 0]] = True
    replace = signs[0] & signs[1]
    if not replace.any():
        return triangles, face

    ids = np.flatnonzero(replace)
    use = np.repeat(replace, counts)
    rings = sh.linearrings(local[use][:, [0, 2, 1]], indices=np.repeat(np.arange(len(ids)), counts[ids]))
    parts, owners = sh.get_parts(sh.constrained_delaunay_triangles(sh.polygons(rings)), return_index=True)
    coords = sh.get_coordinates(parts, include_z=True).reshape(-1, 4, 3)[:, :3]
    keep = ~replace[face]
    return np.concatenate((triangles[keep], coords[:, :, [0, 2, 1]])), np.r_[face[keep], ids[owners]]


def _raster(triangles, base):
    # Expand only the even-metre points in each bounding box. Bound scratch space even for a large face.
    # 每个三角形仅枚举包围框内的偶数米格点。大三角形也分批计算，限制临时内存。
    xz = triangles[:, :, ::2] / _SPACING
    lo = np.ceil(xz.min(axis=1)).astype(np.int64)
    hi = np.floor(xz.max(axis=1)).astype(np.int64)
    left, top = lo.min(axis=0)
    width, height = hi.max(axis=0) - [left, top] + 1
    if int(width) * int(height) > _MAX_CELLS:
        raise ValueError("Terrain band exceeds sample grid")
    grid = np.full((height, width), -np.inf)
    cols, rows = (hi-lo+1).T
    sizes = cols * rows
    ends = sizes.cumsum()
    starts = ends - sizes
    a, b, c = xz.transpose(1, 0, 2)
    ab, ac = b-a, c-a
    area = _cross(ab, ac)
    for start in range(0, ends[-1], _BATCH):
        index = np.arange(start, min(start + _BATCH, ends[-1]))
        i = np.searchsorted(ends, index, side="right")
        dz, dx = np.divmod(index - starts[i], cols[i])
        x, z = lo[i, 0] + dx, lo[i, 1] + dz
        ap = np.column_stack((x, z)) - a[i]
        u, v = _cross(ap, ac[i]), _cross(ab[i], ap)
        sign = np.sign(area[i])
        inside = (sign != 0) & (sign*u >= 0) & (sign*v >= 0) & (sign*(area[i]-u-v) >= 0)
        j = i[inside]
        ya, yb, yc = triangles[j, :, 1].T
        y = ya + (u[inside]*(yb-ya) + v[inside]*(yc-ya)) / area[j]
        np.maximum.at(grid, (z[inside]-top, x[inside]-left), y)

    # Resolve overlaps before quantising. An out-of-range roof must not reveal a lower floor.
    # 重叠处先取最高点再量化。最高点越界时留空，不能露出下层。
    encoded = np.rint((grid - base) * 4) + 96
    valid = (encoded > 0) & (encoded <= 255)
    z, x = valid.nonzero()
    if not x.size:
        return None
    x0, z0 = x.min(), z.min()
    image = np.where(valid, encoded, 0).astype(np.uint8)[z0:z.max()+1, x0:x.max()+1]
    return [int(left+x0)*_SPACING, int(top+z0)*_SPACING, image.shape[1], image.shape[0],
            b64encode(image.tobytes()).decode("ascii")]


def samples(local, counts, levels, valid, heights):
    """Use the same face assignment and layer order as the terrain outlines.
    采样沿用地形轮廓的分层和输出顺序。
    """
    if levels.shape != counts.shape or valid.shape != counts.shape or valid.dtype.kind != "b":
        raise ValueError("Inconsistent face bands")
    if not valid.any():
        return [None for _ in heights]
    triangles, owners = _triangles(local, counts.astype(np.int64, copy=False), valid)
    bands = levels[owners] * BAND_HEIGHT
    result = []
    for base in heights:
        selected = triangles[bands == base]
        result.append(_raster(selected, base) if len(selected) else None)
    return result
