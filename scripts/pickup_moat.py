"""Enter the moat through the surveyed tunnel without granting a descent from the outer wall.
从实测坑道进出护城河，保留城外高岸的下行限制。
"""

from scripts.connection_proofs import check_connection, walk_meters, walk_relief
from scripts.snapshot_reader import content_digest

TUNNEL = "grace_capital_outskirts_sealed_tunnel"
HIGH_BANK = "grace_outer_wall_phantom_tree"
_SURVEY = "262edba2268f3cf144681e748200b48368d14d000b3c621da9adfce7ec07080c"
_BRANCHES = "b62d54135b3e2475652ad38836fcf71d13c1c355e041b1fe3de9004f8497b43c"


def bind_moat(records, survey):
    """Authenticate the tunnel, its coordinate transform and the complete shoreline together.
    一并核对坑道、洞口两侧坐标换算和沿岸全部站位。
    """
    chosen = {key: row for key, row in records.items() if "moatBranch" in row}
    if not chosen and survey is None:
        return records
    if content_digest(survey) != _SURVEY or content_digest(chosen) != _BRANCHES:
        raise ValueError("Unapproved moat approach")
    return records | {k: dict(v, survey=survey, branchDigest=content_digest(v)) for k, v in chosen.items()}


def rebuild_moat(route, row, original):
    """Keep the original item action and endpoint. The approach crosses the tunnel mouth once.
    保留原来的取物动作和终点。新路线只穿过一次坑道入口。
    """
    key, branch = route["id"], row["moatBranch"]
    registered = {k: v for k, v in row.items() if k not in ("survey", "branchDigest")}
    if (content_digest(registered) != row["branchDigest"] or content_digest(row["survey"]) != _SURVEY
            or route["origin"] != HIGH_BANK or row["priorOrigin"] != HIGH_BANK or row["origin"] != TUNNEL
            or route["guide"]["length"] != row["priorMeters"] or not original["canDepart"]
            or not original["parts"][-1]["reverse"] or len(original["links"]) != 3
            or any(link["kind"] != "native_transfer" for link in original["links"])):
        raise ValueError(f"Invalid old moat approach: {key}")
    stamp = row["survey"]["survey"]
    walk, proof = stamp["trace"], stamp["proof"]
    check_connection(proof, content_digest(walk), walk)
    old, points = route["receipt"], branch["points"]
    first = walk["parts"][0]
    if (walk["origin"] != TUNNEL or walk["version"] != route["version"]
            or points[0] != walk["parts"][1]["points"][0]
            or branch["faces"][0] != walk["parts"][1]["faces"][0]
            or branch["faces"][-1] != route["parts"][-1]["faces"][-1]
            or points[-1] != route["parts"][-1]["points"][-1]
            or branch["anchors"][-1] != original["parts"][-1]["anchors"][-1]
            or row["guide"]["steps"][-1][3:] != route["guide"]["steps"][-1][3:]
            or row["guide"]["labels"][-1] != route["guide"]["labels"][-1]):
        raise ValueError(f"Changed moat landing: {key}")
    last = dict(points=points, trace=points, faces=branch["faces"], joins=branch["joins"])
    parts = [first, last]
    receipt = dict(walk["receipt"], end=old["end"], endMap=old["endMap"],
                   count=sum(len(p["faces"]) for p in parts), joins=sum(len(p["joins"]) for p in parts))
    if "interaction" in old:
        receipt["interaction"] = old["interaction"]
    new = dict(id=key, schema=2, version=route["version"], origin=TUNNEL, fieldVerified=False,
               parts=parts, receipt=receipt, returnParts=[], sources=branch["sources"], guide=row["guide"],
               terrain=[row["survey"]["terrain"], branch["terrain"]])
    if (content_digest(new) != branch["expected"] or walk_meters(parts) != row["guide"]["length"]
            or walk_relief(parts, proof["links"]) != row["guide"]["relief"]):
        raise ValueError(f"Changed moat survey: {key}")
    route.clear()
    route.update(new)
    shore = dict(floor="m60", anchors=branch["anchors"], reverse=True)
    return dict(original, parts=[proof["parts"][0], shore], links=proof["links"])
