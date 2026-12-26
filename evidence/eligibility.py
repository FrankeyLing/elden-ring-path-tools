"""Follow item dependencies without allowing a cycle to unlock itself.
按物品编号追溯前置材料，循环依赖必须另有可用的起点。
"""

from collections import defaultdict
from dataclasses import dataclass, field


@dataclass(slots=True)
class Method:
    source: str
    item: str
    needs: list[dict]
    sites: list[dict]
    proofs: list[str]
    problems: list[str]
    quantity: int = 1
    event: bool | None = None
    excluded: dict[str, list[str]] = field(default_factory=dict)


def _satisfied(need, claims):
    stock = {}
    permitted = need.get("sources")
    for source, awards in claims.get(need["item"], {}).items():
        if permitted and source not in permitted:
            continue
        for key, amount in awards.items():
            stock[key] = max(stock.get(key, 0), amount)
    return sum(stock.values()) >= need.get("quantity", 1)


def unmet(needs, claims):
    missing = [n for n in needs if n.get("role") != "oneOf" and not _satisfied(n, claims)]
    alternatives = [n for n in needs if n.get("role") == "oneOf"]
    if alternatives and not any(_satisfied(n, claims) for n in alternatives):
        missing.extend(alternatives)
    return missing


def resolve(methods: list[Method]) -> dict[tuple[str, str], list[dict]]:
    # The same stock flag can appear under several merchants. Count its contents once.
    # 不同商人可能共用库存标志，同一份库存只能计入一次。
    claims = defaultdict(dict)
    pending = [m for m in methods if m.proofs and not m.problems and m.sites]
    while pending:
        next_round = []
        for method in pending:
            if unmet(method.needs, claims):
                next_round.append(method)
                continue
            claims[method.item][method.source] = {site["claimId"]: method.quantity for site in method.sites}
        if len(next_round) == len(pending):
            break
        pending = next_round
    return {(m.source, m.item): unmet(m.needs, claims) for m in methods}


def selection(methods: list[Method], missing: dict, allowed: bool) -> dict:
    grouped = defaultdict(dict)
    if not allowed:
        return {}
    for method in methods:
        if method.problems or not method.proofs or missing[method.source, method.item]:
            continue
        for place in method.sites:
            row = grouped[method.source].setdefault(place["siteId"], {
                "items": [], "siteId": place["siteId"], "routeId": place["routeId"]})
            row["items"].append(method.item)
    return {source: list(places.values()) for source, places in grouped.items()}
