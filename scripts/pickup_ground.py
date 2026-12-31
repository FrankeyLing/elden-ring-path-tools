"""Redirect pickup walks through a single, independently measured stretch of ground.
让多个取物点共用一段经过独立核验的山坡步道。
"""

from scripts.connection_proofs import walk_meters, walk_relief
from scripts.snapshot_reader import content_digest
from scripts.pickup_moat import HIGH_BANK, TUNNEL


# Pin the common survey and the exact branches it reaches, separately from the edition digest.
# 单独锁定共用的山坡测量和实际可达的分支，版本摘要变化时仍须核对此处。
_SURVEY = "97adfebf9d39ef01356069fbd81cd49ba9a5e7644843507fba62bd469350a1ab"
_BRANCHES = "fe149b5696e78e003ceeb4d402693d8c627ba860c61106b2d368423db0405016"
_COAST = "grace_gravesite_plain_cerulean_coast_cerulean_coast"
_RIVER = "grace_gravesite_plain_main_ellac_river_downstream"
_TILE = "m61_48_39_00"
_MESH = "n61_48_39_00_483900.hkx"


def bind_ground(records, survey):
    """Authenticate the roster before resolving shared contours and the measured footpath.
    先核对整组地点，再解析共用的地形轮廓和实测步道。
    """
    chosen = {key: row for key, row in records.items() if "groundApproach" in row}
    if not chosen and survey is None:
        return records
    if content_digest(survey) != _SURVEY or content_digest(chosen) != _BRANCHES:
        raise ValueError("Unapproved ground approach or pickup roster")
    result = records.copy()
    for key, row in chosen.items():
        result[key] = dict(row, survey=survey, branchDigest=content_digest(row))
    return result


def rebind_origins(records, starts, routes, notices):
    """Keep the original grace as a valid departure on an existing, directed path.
    原起点沿原有的有向实线接入新起点，旧行程仍可从原赐福出发。
    """
    for key, row in records.items():
        if "moatBranch" in row:
            # The high bank was never reachable on foot. Keep its registered directions separate.
            # 高岸原先只有分段指引。替换低处步道时不更改高岸的通行条件。
            if (starts.get(key) != HIGH_BANK or row["priorOrigin"] != HIGH_BANK or row["origin"] != TUNNEL
                    or key in notices or "survey" not in row):
                raise ValueError(f"Invalid moat departure: {key}")
            starts[key] = TUNNEL
            continue
        if "groundApproach" not in row:
            continue
        if (starts.get(key) != row["priorOrigin"] or row["priorOrigin"] != _RIVER
                or row["origin"] != _COAST or key in notices or "survey" not in row
                or routes.get("grace-deaee356cc493c") != [_RIVER, _COAST, 726, 75]):
            raise ValueError(f"Invalid pickup departure: {key}")
        starts[key] = row["origin"]


def rebuild_approach(route, row, original):
    """Join only the surveyed ends. The slope itself has no routing junctions.
    共用山坡只在两端接到导航面，坡道中途不设转向站位。
    """
    key = route["id"]
    receipt = route["receipt"]
    survey = row["survey"]
    branch = row["groundApproach"]
    raw = {k: v for k, v in row.items() if k not in ("survey", "branchDigest")}
    if (content_digest(raw) != row["branchDigest"] or route["origin"] != row["priorOrigin"]
            or row["origin"] != _COAST or row["priorOrigin"] != _RIVER
            or route["guide"]["length"] != row["priorMeters"] or not original["canDepart"]
            or len(original["links"]) != 8 or any(link["kind"] != "native_transfer" for link in original["links"])
            or any(gap["reason"] != "native_transfer" for gap in receipt["gaps"])
            or receipt.get("variant") or receipt.get("approachOnly")):
        raise ValueError(f"Unapproved ground approach: {key}")
    first, last, slope = survey["entry"], branch["leg"], survey["guide"]
    anchors = branch["anchors"]
    if (first["faces"][-1] != [_MESH, 11022] or last["faces"][0] != [_MESH, 9798]
            or first["points"][-1] != slope[0] or slope[-1] != last["points"][0]
            or last["faces"][-1] != route["parts"][-1]["faces"][-1]
            or last["points"][-1] != route["parts"][-1]["points"][-1]
            or anchors[-1] != original["parts"][-1]["anchors"][-1]
            or survey["anchors"][0] != "a59b7d45ae95da345904ff85"):
        raise ValueError(f"Changed ground approach landing: {key}")
    points = first["points"] + slope[1:-1] + last["points"]
    corridor = dict(digest=survey["digest"], first=len(first["points"]) - 1, last=len(points) - len(last["points"]),
                    faceBreak=len(first["faces"]), native=[first, last])
    part = dict(points=points, faces=first["faces"] + last["faces"], groundSurvey=corridor)
    updated = dict(map=_TILE, endMap=receipt["endMap"], start=[12317.292, 49.959, 10071.108],
                   end=receipt["end"], gaps=[], variant=False)
    for name in ("trigger", "interaction"):
        if name in receipt:
            if (receipt[name]["stand"] != points[-1] or receipt[name].get("nightWindow")
                    or row["guide"]["steps"][-1][3:] != route["guide"]["steps"][-1][3:]
                    or row["guide"]["labels"][-1] != route["guide"]["labels"][-1]):
                raise ValueError(f"Changed pickup action: {key}")
            updated[name] = receipt[name]
    terrain = [[survey["polygons"][i] for i in layer] for layer in branch["layers"]]
    new = dict(id=key, schema=1, version=route["version"], origin=row["origin"], fieldVerified=False,
               parts=[part], receipt=updated, guide=row["guide"], retrace=branch["retrace"],
               sources=branch["sources"], terrain=terrain)
    if (content_digest(new) != branch["expected"] or walk_meters([part]) != row["guide"]["length"]
            or row["guide"]["length"] != branch["retrace"]["length"]
            or row["guide"]["relief"] != walk_relief([part], [])):
        raise ValueError(f"Changed pickup walk: {key}")
    route.clear()
    route.update(new)
    marks = survey["anchors"] + [None] * (len(slope) - 2) + anchors
    return dict(original, parts=[dict(floor="m61", anchors=marks, reverse=True)], links=[])
