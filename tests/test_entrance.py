"""Regress the reversible threshold between a local chamber and an outdoor tile.
回归检查室内场景和户外地块之间可往返的门槛。
"""
from copy import deepcopy
import unittest

from scripts.snapshot_reader import content_digest
from scripts.waypoints import register_approaches


class EntranceApproach(unittest.TestCase):
    def setUp(self):
        first, last = "m34_12_00_00", "m60_43_50_00"
        key = "walk-entrance"
        self.frames = {first: dict(layer="M00", point=[3968, 3712])}
        directions = [["a", "b", "bank", [], {"before": dict(routeId=key)}]]
        book = dict(routes={}, snapshotId="v", waypoints=dict(directions=directions))
        guide = dict(graces={"a": ["a", "", "", ["M00", 3968, 3713]]})
        self.registries = {"grace-walks": book, "player-guide": guide}
        delta = [11136, 0, 12928]
        parts, edges, proofs, sources = [], {}, [], {}
        for tile, floor, side, points, pin in (
            (first, first, "left", [[0, 0, -1], [0, 0, 0]], 1),
            (last, "m60", "right", [delta, [11136, 0, 12929]], 0),
        ):
            name = "n" + tile[1:] + "_000100.hkx"
            x, y, z = points[pin]
            parts.append(dict(faces=[[name, 3]], points=points, trace=points))
            proofs.append(dict(floor=floor, reverse=True, anchors=["a" * 24, "b" * 24]))
            sources[tile + ".json.gz"] = tile
            edges[side] = dict(file=name, face=3, edge=1, digest=tile,
                               interval=[[x-1, y, z], [x+1, y, z]])
        cells = dict(srcAreaNo=34, srcGridXNo=12, srcGridZNo=0, dstAreaNo=60, dstGridXNo=43, dstGridZNo=50,
                     srcPosX=0, srcPosY=0, srcPosZ=0, dstPosX=0, dstPosY=0, dstPosZ=0)
        gap = dict(reason="map_edge", subedge=edges, end=[0, 0, 0], start=delta, distance=0,
                   frameSource="WorldMapLegacyConvParam.json", frameRow=219, frameDigest="e" * 64,
                   frameOffset=delta, frameCells=cells)
        receipt = dict(map=first, endMap=last, partMaps=[first, last], crossMap=True, gaps=[gap],
                       count=2, end=parts[-1]["points"][-1])
        trace = dict(id=key, origin="a", version="v", parts=parts, guide=dict(length=2), receipt=receipt)
        link = dict(kind="map_edge", forward=True, reverse=True, rise=0, meters=0)
        proof = dict(routeId=key, canDepart=True, parts=proofs, links=[link])
        self.record = dict(trace=trace, proof=proof, sources=sources)

    def register(self, record):
        record["proof"]["digest"] = content_digest(record["trace"])
        return register_approaches([record], self.registries, {}, self.frames)

    def test_both_sides(self):
        self.assertEqual(self.register(self.record), {"walk-entrance": self.record["trace"]})

    def test_reject_mismatched_or_conditional_entrance(self):
        for path, value in (
            (("proof", "links", 0, "reverse"), False),
            (("trace", "receipt", "gaps", 0, "mechanism"), {"flag": 17}),
            (("trace", "receipt", "gaps", 0, "frameOffset"), [11135, 0, 12928]),
            (("trace", "receipt", "gaps", 0, "frameCells", "dstGridXNo"), 44),
            (("trace", "receipt", "gaps", 0, "subedge", "left", "face"), 4),
            (("trace", "receipt", "gaps", 0, "subedge", "right", "digest"), "wrong"),
            (("trace", "receipt", "gaps", 0, "reason"), "ladder"),
            (("trace", "receipt", "gaps", 0, "distance"), 1),
        ):
            candidate = deepcopy(self.record)
            target = candidate
            for key in path[:-1]:
                target = target[key]
            target[path[-1]] = value
            with self.subTest(path=path), self.assertRaises(ValueError):
                self.register(candidate)

    def test_reject_wrong_layer(self):
        self.frames["m34_12_00_00"]["layer"] = "M01"
        with self.assertRaisesRegex(ValueError, "Misaligned entrance"):
            self.register(self.record)
