"""Exercise the event guards separately from the frozen game files.
用独立样例校验事件条件。
"""

from types import SimpleNamespace
from unittest import TestCase

from evidence.treasure import Branch, TREASURE, fixed_stack, reaches


def step(opcode, *values):
    return SimpleNamespace(opcode=opcode, values=values, patches=(), location="sample")


class Treasure(TestCase):
    def test_wait_for_either_report_and_quest_completion(self):
        order = [
            step((1003, 2), 0, 1, 0, 90),
            step((3, 0), -1, 1, 0, 10), step((3, 0), -1, 1, 0, 11),
            step((3, 0), 1, 1, 0, 20), step((0, 0), 1, 1, -1),
            step((1000, 0), 1, 1), step(TREASURE, 42),
        ]
        for flags in ({10, 20}, {11, 20}):
            self.assertTrue(reaches(order, flags))
        for flags in ({20}, {10, 11}, {11, 20, 90}):
            self.assertFalse(reaches(order, flags))

    def test_jump_must_bypass_the_exit(self):
        order = [step((1003, 101), 4, 1, 0, 82), step((1000, 4), 0),
                 step((1014, 4)), step(TREASURE, 42)]
        self.assertFalse(reaches(order, set()))
        self.assertTrue(reaches(order, {82}))
        with self.assertRaisesRegex(ValueError, "Unreviewed"):
            reaches([step((9, 9)), *order], {82})

    def test_same_flag_continuation_cannot_cross_another_root(self):
        branch = Branch(1, (82,), 90)
        data = {str(n): [90, [[3, 40 + n, 1, 1, 1000]]] for n in (1, 2, 3)}

        def reward(roots):
            return fixed_stack(data, roots, {1, 2, 3}, branch, {"lot": 3})

        self.assertTrue(reward({1}))
        self.assertFalse(reward({1, 2}))
        data["2"][0] = 91
        self.assertFalse(reward({1}))
        data["2"] = [90, [[3, 42, 1, 1, 990]]]
        self.assertFalse(reward({1}))
