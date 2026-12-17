"""Run from the repo root via python -m unittest script.trade_finder.test_title_model."""

import json
import math
import unittest
from .build_trade_suggestions import OUTPUT_PATH, apron_ok, pick_legal
from .title_model import bracket, rotation, series_prob, pick_path


class Rules(unittest.TestCase):
    def test_reassign_flexible_player(self):
        def player(id, net, positions):
            return {"id": id, "eligible": positions, "path": [(net, 48, 0, 0)]}

        a, b, c = player("a", 3, (0, 1)), player("b", 2, (0,)), player("c", 1, (1,))
        _, _, used, room = rotation([c, b, a], 0)
        self.assertEqual(used, {"a": 48, "b": 48, "c": 0})
        self.assertEqual(sum(used.values()) + sum(room), 240)
        self.assertEqual(room, [0, 0, 48, 48, 48])

    def test_series_and_bracket(self):
        field = [[(i + j, 0) for i in range(8)] for j in (0, 8)]
        result = bracket(field, lambda gap: series_prob(gap, 0.12, 0))
        for prob in result.values():
            self.assertAlmostEqual(prob, 1 / 16)
        self.assertGreater(series_prob(2, 0.12, 0.3), series_prob(0, 0.12, 0.3))

    def test_apron(self):
        self.assertTrue(apron_ok([11, 11, 10], [10] * 3, lambda h: True))
        self.assertFalse(apron_ok([11, 11, 11], [10] * 3, lambda h: True))
        self.assertFalse(apron_ok([10, 11, 10], [10] * 3, lambda h: False))

    def test_firsts(self):
        def first(year, key):
            return dict(year=year, id=key, round=1, clear=True)

        a, b, c = first(2027, "a"), first(2028, "b"), first(2029, "c")
        p = {"picks": [a, b, c]}
        self.assertFalse(pick_legal(p, [a, b], []))
        self.assertTrue(pick_legal(p, [a, b], [first(2028, "other")]))
        self.assertFalse(pick_legal(p, [dict(a, clear=False)], []))
        self.assertEqual(pick_path(2033)[:7], [0] * 7)


class GeneratedFeed(unittest.TestCase):
    def test_integrity(self):
        d = json.loads(OUTPUT_PATH.read_text())
        self.assertEqual(d["model"], "title-10-v1")
        profiles = d["team_profiles"]
        self.assertEqual(len(profiles), 30)
        for h in range(10):
            self.assertAlmostEqual(sum(p["before"][h] for p in profiles.values()), 1)
        index = {r["id"]: r for r in d["deals"]}
        self.assertEqual(len(index), len(d["deals"]))
        for team, indices in d["by_team"].items():
            scores = [index[i]["score"] for i in indices]
            self.assertEqual(scores, sorted(scores, reverse=True))
            self.assertTrue(all(team in index[i]["teams"] for i in indices))
        for r in d["deals"]:
            self.assertIn(r["review"], ("legal", "warning"))
            received, sent = [], []
            gains = []
            for t, s in r["sides"].items():
                self.assertEqual(len(s["after"]), 10)
                self.assertTrue(all(0 <= x <= 1 for x in s["after"]))
                self.assertAlmostEqual(s["gain"], sum(s["after"]) - sum(profiles[t]["before"]), places=7)
                self.assertGreater(s["gain"], 0)
                gains.append(s["gain"])
                self.assertTrue(s["out_players"] or s["out_picks"])
                received.extend(k["id"] for k in s["in_players"] + s["in_picks"])
                sent.extend(k["id"] for k in s["out_players"] + s["out_picks"])
                for k in s["in_picks"]:
                    self.assertTrue(k["asset_id"])
            self.assertCountEqual(received, sent)
            self.assertEqual(len(sent), len(set(sent)))
            self.assertAlmostEqual(r["score"], math.prod(gains) ** (1 / len(gains)))
