"""Small counterexamples for argument layout, scope and lot boundaries.
用最小反例检查参数布局、调用作用域和掉落边界。
"""

import struct
import unittest

from events import EventIndex, Location, TUTORIAL, lot_chain
from events.index import LOCAL, SHARED, Layout
from events.rewards import DIRECT, LOT


def layout(*codes):
    return Layout.parse({"name": "example", "args": [{"type": n, "name": str(i)}
                                                       for i, n in enumerate(codes)]})


LAYOUTS = {LOCAL: layout(5, 2, 2), SHARED: layout(5, 2, 2), LOT: layout(5),
           TUTORIAL: layout(5, 0, 0), DIRECT: layout(0, 5, 2, 2)}


def event(number, instructions, *parameters):
    return {
        "id": number,
        "instructions": [{"index": i, "bank": code[0], "id": code[1], "args_hex": data.hex()}
                         for i, (code, data) in enumerate(instructions)],
        "parameters": [{"instruction_index": i, "target_start_byte": target,
                        "source_start_byte": source, "byte_count": count}
                       for i, target, source, count in parameters],
    }


def add(index, name, *events):
    index._add(name, {"source_file": name + ".emevd.dcx", "source_sha256": "0" * 64,
                      "schema": "elden-ring-local-emevd-file@1", "format": "Sekiro",
                      "events": events}, LAYOUTS)


class Reader(unittest.TestCase):
    def test_natural_alignment_and_signedness(self):
        data = struct.pack("<BxHIbxhif", 251, 65530, 4000000000, -7, -300, -70000, 2.5)
        definition = layout(0, 1, 2, 3, 4, 5, 6)
        self.assertEqual([f.offset for f in definition.fields], [0, 2, 4, 8, 10, 12, 16])
        self.assertEqual(definition.decode(data), (251, 65530, 4000000000, -7, -300, -70000, 2.5))
        for bad in (data[:-1], data + bytes(4)):
            with self.assertRaises(ValueError):
                definition.decode(bad)
        with self.assertRaises(ValueError):
            layout(7)

    def test_same_id_in_three_files(self):
        index = EventIndex()
        template = event(12, [(LOT, bytes(4)), (TUTORIAL, bytes(8))], (0, 0, 0, 4), (1, 0, 4, 4))
        add(index, "common_func", template)
        for name, number in (("west", 41), ("east", 51)):
            call = event(0, [(LOCAL, struct.pack("<4I", 0, 12, number, number + 1)),
                             (SHARED, struct.pack("<4I", 0, 12, number + 2, number + 3))])
            add(index, name, template, call)
        for code, values in [(LOT, [43, 53, 41, 51]), (TUTORIAL, [44, 54, 42, 52])]:
            rows = list(index.resolve(code))
            self.assertEqual([row.values[0] for row in rows], values)
            self.assertEqual([row.site for row in rows], [
                Location("west", 0, 1), Location("east", 0, 1),
                Location("west", 0, 0), Location("east", 0, 0)])
            self.assertEqual([row.instruction.location.file for row in rows],
                             ["common_func", "common_func", "west", "east"])
            self.assertTrue(all(row.instruction.values[0] == 0 for row in rows))

    def test_local_override_is_scoped_to_one_verified_call(self):
        template = event(12, [(LOT, bytes(4))], (0, 0, 0, 4))
        call = event(0, [(SHARED, struct.pack("<3I", 0, 12, 41))])
        index = EventIndex()
        add(index, "west", template, call)
        add(index, "east", template, call)
        self.assertEqual([r.values for r in index.resolve(LOT)], [(None,), (None,)])
        index._bind_local({Location("west", 0, 0): 12})
        self.assertEqual([r.values for r in index.resolve(LOT)], [(41,), (None,)])
        add(index, "common_func", template)
        with self.assertRaisesRegex(ValueError, "Unproven local event"):
            index._bind_local({Location("east", 0, 0): 12})

    def test_missing_argument_is_not_zero(self):
        index = EventIndex()
        data = struct.pack("<B3xiII", 3, 9101, 0, 1)
        add(index, "east", event(7, [(DIRECT, data)], (0, 8, 0, 4)))
        result, = index.resolve(DIRECT)
        self.assertEqual(result.values, (3, 9101, None, 1))
        self.assertEqual(result.instruction.raw, data)

    def test_multiple_patches_use_the_same_call(self):
        index = EventIndex()
        template = event(1, [(DIRECT, bytes(16))], (0, 0, 0, 1), (0, 4, 4, 4), (0, 8, 8, 4))
        call = event(0, [(LOCAL, struct.pack("<5I", 0, 1, 3, 812, 700530))])
        add(index, "east", template, call)
        result, = index.resolve(DIRECT)
        self.assertEqual(result.values, (3, 812, 700530, 0))

    def test_reject_partial_or_overlapping_parameters(self):
        for patches in ([(0, -1, 0, 4)], [(0, 0, -1, 4)], [(0, 0, 0, 0)],
                        [(0, 1, 0, 4)], [(0, 0, 0, 2), (0, 1, 1, 2)], [(1, 0, 0, 4)]):
            with self.subTest(patches=patches), self.assertRaises(ValueError):
                add(EventIndex(), "west", event(7, [(LOT, bytes(4))], *patches))
        index = EventIndex()
        add(index, "west", event(0, [(LOCAL, struct.pack("<3I", 0, 7, 0))]),
            event(7, [(LOT, bytes(4))], (0, 0, 4, 4)))
        with self.assertRaisesRegex(ValueError, "Short parameter buffer"):
            list(index.resolve(LOT))

    def test_reject_duplicate_events_and_dynamic_calls(self):
        with self.assertRaisesRegex(ValueError, "Duplicate event"):
            add(EventIndex(), "west", event(7, []), event(7, []))
        with self.assertRaisesRegex(ValueError, "Dynamic invocation"):
            add(EventIndex(), "west", event(7, [(LOCAL, bytes(12))], (0, 4, 0, 4)))

    def test_next_root_and_missing_row_end_the_chain(self):
        rows = {10010, 10011, 10012, 10013, 10015}
        roots = {10010, 10012}
        self.assertEqual(lot_chain(10010, rows, roots), (10010, 10011))
        self.assertEqual(lot_chain(10012, rows, roots), (10012, 10013))
        self.assertEqual(lot_chain(10014, rows, roots), ())


if __name__ == "__main__":
    unittest.main()
