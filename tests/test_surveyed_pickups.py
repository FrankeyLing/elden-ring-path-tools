from copy import deepcopy
import unittest

from scripts.connection_proofs import check_connection, transfer
from scripts.snapshot_reader import content_digest
from scripts.surveyed_pickups import apply_pickup, register_pickups


KEY = "walk-fern"


def example():
    lines = [[[0, 0, 0], [1, 0, 0]], [[1.05, 0, 0], [3, 0, 0]]]
    pieces = [{"faces": [["m60_00_00_00", 1]], "points": line, "trace": deepcopy(line)} for line in lines]
    gap = {"reason": "map_edge", "end": lines[0][-1], "start": lines[1][0], "boundary": "cliff"}
    route = {"id": KEY, "origin": "pasture", "parts": pieces, "receipt": {"gaps": [gap]}}
    stamp = content_digest(route)
    proof = {"routeId": KEY, "digest": stamp, "canDepart": True,
             "parts": [{"floor": "m60", "anchors": [None, None], "reverse": True} for _ in pieces],
             "links": [transfer(gap, gap["end"], gap["start"], reversible_seam=True)]}
    row = {"sites": {"fern": "field", "flower": "meadow"}, "original": stamp, "origin": "pasture",
           "guide": {"steps": [[0, "衔接"]], "labels": ["cross"], "length": 3}}
    return route, {KEY: proof}, row


class SurveyedPickups(unittest.TestCase):
    def test_shared_stop(self):
        _, _, row = example()
        access = {"routeId": KEY, "origin": "pasture", "level": "recorded"}
        catalog = {"sources": [{"sourceId": source, "sites": [{"siteId": site, "access": access.copy()}]}
                               for site, source in row["sites"].items()]}
        register_pickups({KEY: row}, catalog, {"guides": {}})
        for source in catalog["sources"]:
            self.assertEqual(source["sites"][0]["access"], {**access, "level": "walk", "meters": 3})

    def test_incomplete_or_featured_binding(self):
        row = example()[2]
        access = {"routeId": KEY, "origin": "pasture", "level": "recorded"}
        catalog = {"sources": [{"sourceId": "field", "sites": [{"siteId": "fern", "access": access}]}]}
        with self.assertRaisesRegex(ValueError, "binding"):
            register_pickups({KEY: row}, catalog, {"guides": {}})
        del row["sites"]["flower"]
        with self.assertRaisesRegex(ValueError, "binding"):
            register_pickups({KEY: row}, catalog, {"guides": {"flower": {"routeId": KEY}}})
        self.assertEqual(access["level"], "recorded")

    def test_ground_seam(self):
        route, proofs, row = example()
        apply_pickup(route, row["original"], proofs, row)
        check_connection(proofs[KEY], content_digest(route), route)
        self.assertTrue(proofs[KEY]["links"][0]["reverse"])

    def test_reject_changed_evidence(self):
        route, proofs, row = example()
        with self.assertRaisesRegex(ValueError, "wrong walk"):
            apply_pickup(route, "changed", proofs, row)
        with self.assertRaisesRegex(ValueError, "source changed"):
            apply_pickup(route, row["original"], proofs, {**row, "original": "stale"})
        row["guide"]["steps"] = []
        with self.assertRaisesRegex(ValueError, "guidance"):
            apply_pickup(route, row["original"], proofs, row)

    def test_moved_pickup(self):
        route, proofs, row = example()
        lines = deepcopy([piece["points"] for piece in route["parts"]])
        lines[-1][-1][0] += 1
        row["landing"] = {"points": lines, "gaps": route["receipt"]["gaps"]}
        with self.assertRaisesRegex(ValueError, "endpoints"):
            apply_pickup(route, row["original"], proofs, row)

    def test_drop_can_only_narrow_permission(self):
        left, right = [1, 3, 0], [3, 0, 0]
        gap = {"reason": "native_transfer", "end": left, "start": right,
               "transition": {"flags": [20, 20], "depart": left, "arrival": right}}
        self.assertTrue(transfer(gap, left, right)["reverse"])
        link = transfer({**gap, "forwardOnly": True}, left, right)
        self.assertTrue(link["forward"])
        self.assertFalse(link["reverse"])
        gap["transition"]["flags"] = [20, 52]
        self.assertFalse(transfer({**gap, "forwardOnly": False}, left, right)["reverse"])
        with self.assertRaisesRegex(ValueError, "direction"):
            transfer({**gap, "forwardOnly": "no"}, left, right)
