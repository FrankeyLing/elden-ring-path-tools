"""Admit reviewed pickup walks without changing the frozen acquisition catalog.
在保留原始取物目录的前提下，登记已经复核的步行路线。
"""

from collections import defaultdict
from math import dist

from scripts.connection_proofs import check_connection
from scripts.snapshot_reader import content_digest


def _rebuild(route, row, original):
    key = route["id"]
    parts = route["parts"]
    gaps = route["receipt"]["gaps"]
    if (route.get("returnParts") or route.get("retrace") or route["receipt"].get("approachOnly")
            or not gaps or len(gaps) + 1 != len(parts)):
        raise ValueError(f"Unexpected pickup structure: {key}")
    proof = original
    if revision := row.get("landing"):
        points, updated = revision["points"], revision["gaps"]
        if (len(points) != len(parts) or len(updated) != len(gaps)
                or points[0][0] != parts[0]["points"][0] or points[-1][-1] != parts[-1]["points"][-1]):
            raise ValueError(f"Pickup endpoints changed: {key}")
        for old, fresh in zip(gaps, updated, strict=True):
            if old["reason"] != fresh["reason"] or old.get("transition") != fresh.get("transition"):
                raise ValueError(f"Transfer changed: {key}")
        # Keep the same mesh faces. The survey only replaces the approach and landing coordinates.
        # 保留原来的地形面，只调整接近和离开衔接处时的站位。
        for part, line in zip(parts, points, strict=True):
            trace, prior = part["trace"], part["points"]
            if len(line) < 2 or len(trace) < 2 or (trace[0], trace[-1]) != (prior[0], prior[-1]):
                raise ValueError(f"Inconsistent ground trace: {key}")
            trace[0], trace[-1] = line[0], line[-1]
            part["points"] = line
        # A previous terrain drawing describes the old landing and is never a projection input.
        # 旧地形示意图对应原站位，重建后不再保留。
        route.pop("terrain", None)
        route["receipt"]["gaps"] = updated
        proof = revision["proof"]
    return proof


def register_pickups(records, catalog, featured):
    """Reconcile every reviewed route with all rewards sharing the same stance.
    一条路线可能通往同一站位上的多种奖励，登记时逐个核对。
    """
    selected = defaultdict(dict)
    for source in catalog["sources"]:
        for site in source["sites"]:
            access = site["access"]
            key = access["routeId"]
            if key not in records:
                continue
            if site["siteId"] in selected[key] or access["level"] != "recorded":
                raise ValueError(f"Ambiguous pickup: {key}")
            selected[key][site["siteId"]] = (source["sourceId"], access)

    fixed = {entry["routeId"] for entry in featured["guides"].values()}
    for key, row in records.items():
        sites = selected[key]
        bindings = {site: source for site, (source, _) in sites.items()}
        if key in fixed or not sites or bindings != row["sites"] or not key.startswith("walk-"):
            raise ValueError(f"Pickup binding changed: {key}")
        for _, access in sites.values():
            if access["origin"] != row["origin"]:
                raise ValueError(f"Pickup origin changed: {key}")
            access.update(level="walk", meters=row["guide"]["length"])


def apply_pickup(route, stamp, proofs, row):
    """Validate the archived bytes before changing any point or junction.
    先核对归档原件，再更新受审路线的站位和岔口。
    """
    key = route["id"]
    check_connection(proofs[key], stamp, route)
    if stamp != row["original"] or route["origin"] != row["origin"]:
        raise ValueError(f"Pickup source changed: {key}")

    proof = _rebuild(route, row, proofs[key])
    guide = row["guide"]
    steps = guide["steps"]
    if (not steps or len(guide["labels"]) != len(steps)
            or [step[0] for step in steps if step[-1] == "衔接"] != list(range(len(proof["links"])))):
        raise ValueError(f"Missing pickup guidance: {key}")
    route["guide"] = guide
    # Both proofs travel through the ordinary writer. Only reviewed ground transitions may be used.
    # 原有和重建的接续凭据都交给分包程序复验。步行只接入已经核实的地面衔接。
    for gap, link in zip(route["receipt"]["gaps"], proof["links"], strict=True):
        kind = gap["reason"]
        if kind == "map_edge":
            allowed = link["reverse"] and dist(gap["end"], gap["start"]) < .10
        else:
            allowed = kind == "native_transfer" and gap.get("forwardOnly") is True and not link["reverse"]
        if not allowed or not link["forward"]:
            raise ValueError(f"Invalid pickup transfer: {key}")
    proofs[key] = {**proof, "digest": content_digest(route)}
