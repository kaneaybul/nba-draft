import unittest

from .rotation_v3 import optimize_rotation


def player(pid, net, minutes, shares):
    return {"id": pid, "path": [(net, minutes, 0)], "shares": shares}


class RotationTest(unittest.TestCase):
    def test_reassigning_incumbent_preserves_minutes(self):
        a = player("star", 4, 48, (.5, .5, 0, 0, 0))
        b = player("pg", 2, 48, (1, 0, 0, 0, 0))
        score, used, open_slots = optimize_rotation([a, b], floor=0)
        self.assertEqual((score, used, open_slots),
                         (6, {"star": 48, "pg": 48}, [0, 0, 48, 48, 48]))

    def test_fractional_time_and_replacement(self):
        a = player("a", 4, 26.5, (1, 0, 0, 0, 0))
        b = player("b", 2, 30, (1, 0, 0, 0, 0))
        c = player("c", -1, 48, (0, 1, 0, 0, 0))
        _, used, room = optimize_rotation([a,b,c], floor=0, minute_caps={"a": 28.5})
        self.assertEqual(used, {"a": 28.5, "b": 19.5, "c": 0})
        self.assertEqual(room, [0,48,48,48,48])

    def test_impact_draw_and_eligibility_sensitivity(self):
        a = player("a", 4, 48, (.99,.01,0,0,0))
        b = player("b", 2, 48, (1,0,0,0,0))
        _, used, _ = optimize_rotation([a,b], impact={"b":5}, min_share=.05)
        self.assertEqual(used, {"a":0, "b":48})

    def test_duplicates_and_invalid_cap(self):
        a = player("a", 4, 48, (1,0,0,0,0))
        with self.assertRaises(ValueError):
            optimize_rotation([a,a])
        with self.assertRaises(ValueError):
            optimize_rotation([a],minute_caps={"a":49})
