"""Exercise independent claims and dependency closure on small examples.
用小样例核查领取次数和材料依赖。
"""

from unittest import TestCase

from evidence.audit import source_needs
from evidence.eligibility import Method, resolve, selection
from evidence.__main__ import distribution
from evidence.routes import problem


def candidate(source, item, needs=(), *, site="ruins", issue=None, stock=None):
    return Method(source, item, list(needs),
                  [{"siteId": site, "claimId": stock or source, "routeId": "walk" if site else None}],
                  ["origin"], [issue] if issue else [])


def select(*methods):
    return selection(methods, resolve(methods), True)


class Selection(TestCase):
    def test_same_name_distinct_items(self):
        spell = candidate("merchant", "spell_golden_vow")
        skill = candidate("merchant", "ash_of_war_golden_vow", issue="missing_event")
        accepted = select(spell, skill)
        self.assertEqual(accepted["merchant"][0]["items"], [spell.item])
        self.assertEqual(distribution([spell.item, skill.item], accepted),
                         {"missing": 1, "single": 1, "multiple": 0})

    def test_one_site_keeps_a_verified_alternative(self):
        old = candidate("after_battle", "sword", issue="unresolved_trigger")
        other = candidate("chest", "sword")
        self.assertEqual(set(select(old, other)), {"chest"})

    def test_material_chain_requires_an_origin(self):
        a = candidate("converter", "a", [{"item": "b"}], site=None)
        b = candidate("recipe", "b", [{"item": "a"}], site=None)
        self.assertFalse(select(a, b))
        self.assertEqual(len(select(a, b, candidate("found", "a"))), 3)

    def test_alternative_can_restrict_source(self):
        choice = candidate("recipe", "result", [{"item": "a", "role": "oneOf", "sources": ["specific"]},
                                                {"item": "b", "role": "oneOf"}])
        first = candidate("different", "a")
        self.assertNotIn("recipe", select(choice, first))
        self.assertIn("recipe", select(choice, first, candidate("other", "b")))

    def test_either_miner_bell_unlocks_the_shop(self):
        book = {"items": {item: {"sources": [item]} for item in ("a", "b", "token")},
                "sources": {item: {"rewards": [{"item": item, "param": number}]}
                            for item, number in (("a", 1), ("b", 2), ("token", 3))}}
        store = {"kind": "商店购买", "bellEvidence": {"anyBell": [1, 2]},
                 "needs": [{"item": item, "quantity": 1} for item in book["items"]]}
        purchase = candidate("shop", "scrap", source_needs(store, book))
        token = candidate("quest", "token")
        for name in ("a", "b"):
            bell = candidate("cave", name)
            self.assertIn("shop", select(purchase, bell, token))
            self.assertNotIn("shop", select(purchase, bell))
        self.assertNotIn("shop", select(purchase, token))
        with self.assertRaisesRegex(ValueError, "Missing bell"):
            source_needs({**store, "needs": store["needs"][1:]}, book)
        with self.assertRaisesRegex(ValueError, "Ambiguous bell"):
            source_needs({**store, "needs": store["needs"] * 2}, book)

    def test_shared_stock_counts_once(self):
        rows = [candidate("north", "ore", stock="merchant"), candidate("south", "ore", stock="merchant"),
                candidate("quest", "reward", [{"item": "ore", "quantity": 2}])]
        self.assertNotIn("quest", select(*rows))
        self.assertIn("quest", select(*rows, candidate("vein", "ore")))

    def test_clearance_can_withhold_an_otherwise_complete_route(self):
        method = candidate("chest", "sword")
        self.assertFalse(selection([method], resolve([method]), False))

    def test_approach_and_unexplained_gaps_are_not_arrivals(self):
        route = {
            "guide": {"length": 1, "labels": ["first", "last"],
                      "steps": [[i, 0, 0, "title", "detail", "check", "recover"] for i in (0, 1)]},
            "terrain": [[1]], "parts": [{"points": [[i, 0, 0]]} for i in (0, 1)],
            "receipt": {"approachOnly": True},
        }
        self.assertEqual(problem(route, 1), "approach_only")
        route["receipt"].clear()
        self.assertEqual(problem(route, 1), "missing_transfer")
        route["receipt"]["gaps"] = [{"reason": "unknown", "detail": "check", "end": [0, 0, 0],
                                     "start": [1, 0, 0]}]
        self.assertEqual(problem(route, 1), "unverified_transfer:unknown")
