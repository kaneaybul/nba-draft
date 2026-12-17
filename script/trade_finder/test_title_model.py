"""Run from the repo root via python -m unittest script.trade_finder.test_title_model."""

import json
import math
import unittest
from .build_trade_suggestions import OUTPUT_PATH, apron_ok, pick_legal, apply_rights, leg
from .title_model import (
    bracket,
    rotation,
    series_prob,
    player_path,
    gaussian_curve,
    YEARS,
    DISCOUNT_RATE,
)


class Rules(unittest.TestCase):
    def test_role_limits_and_minutes(self):
        def player(id, net, positions):
            return {"id": id, "shares": positions, "path": [(net, 48, 0)]}

        a = player("a", 3, (0.75, 0.25, 0, 0, 0))
        b = player("b", 2, (1, 0, 0, 0, 0))
        c = player("c", -3, (0, 1, 0, 0, 0))
        _, _, used, room = rotation([c, b, a], 0)
        self.assertEqual(used, {"a": 48, "b": 12, "c": 36})
        self.assertEqual(sum(used.values()) + sum(room), 240)
        self.assertEqual(room, [0, 0, 48, 48, 48])

    def test_endpoint_and_contract_control(self):
        p = dict(val=12.0, mpg=20.0, net=1.0, age=20.0, control=1)
        det = dict(
            annual_values=[dict(season=2028, production=4e6, asset=6e6)],
            dcf=dict(tail_pv=2e6, nba_weight=1.0),
        )
        imp = dict(projection_mpg_y4=18, projection_mpg_y5=36, projection_games_y4=82)
        player_path(p, imp, det, {}, dict(slope=0, intercept=0))
        self.assertEqual(p["path"][4][1], 9)
        self.assertEqual(p["path"][0][:2], (1.0, 20.0))
        self.assertAlmostEqual(p["controlled"], 12 - 3 / (1 + DISCOUNT_RATE) - 1)
        self.assertAlmostEqual(p["residual"], p["controlled"] - 2 / (1 + DISCOUNT_RATE))

    def test_analytic_odds_against_numerical_integral(self):
        curve = [0.0, 0.1, 0.7, 1.0]
        for mu in (-1.3, 1.5, 4.2):
            direct = (
                sum(
                    gaussian_curve(curve, mu + 1.7 * i / 1000, 0) * math.exp(-0.5 * (i / 1000) ** 2)
                    for i in range(-8000, 8001)
                )
                / 1000
                / math.sqrt(2 * math.pi)
            )
            self.assertAlmostEqual(gaussian_curve(curve, mu, 1.7), direct, places=6)

    def test_pick_price_and_order(self):
        picks = [dict(id=i, team="A", val=v) for i, v in [(1, 12.0), (2, 2.0)]]
        player = dict(id=3, team="B")
        terms = {
            t: dict(gain=g, residual=0, controlled=0, val_net=0, title_delta=delta)
            for t, g, delta in [("A", 18, 0.01), ("B", -10, -0.01)]
        }

        def price(ks):
            return apply_rights({"A": leg([], [player], ks, []), "B": leg([player], [], [], ks)}, terms)

        scores = price(picks)
        self.assertEqual(scores, price(picks[::-1]))
        self.assertEqual(scores["A"]["gain"], 4)
        self.assertEqual(scores["B"]["gain"], 4)
        terms["A"]["title_delta"] = 0
        self.assertIsNone(price(picks))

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


class GeneratedFeed(unittest.TestCase):
    def test_integrity(self):
        d = json.loads(OUTPUT_PATH.read_text())
        self.assertEqual(d["model"], "title-dcf-v2")
        profiles = d["team_profiles"]
        self.assertEqual(len(profiles), 30)
        for h in YEARS:
            self.assertAlmostEqual(sum(p["before"][h] for p in profiles.values()), 1)
        index = {r["id"]: r for r in d["deals"]}
        self.assertEqual(len(index), len(d["deals"]))
        self.assertTrue(index)
        for team, indices in d["by_team"].items():
            scores = [index[i]["score"] for i in indices]
            self.assertEqual(scores, sorted(scores, reverse=True))
            self.assertTrue(all(team in index[i]["teams"] for i in indices))
        for r in d["deals"]:
            self.assertIn(r["review"], ("legal", "warning"))
            self.assertEqual(bool(r["warnings"]), r["review"] == "warning")
            received, sent = [], []
            gains = []
            for t, s in r["sides"].items():
                self.assertEqual(len(s["after"]), len(YEARS))
                self.assertTrue(all(0 <= x <= 1 for x in s["after"]))
                self.assertAlmostEqual(s["gain"], s["court"] + s["residual"])
                self.assertTrue(min(s["controlled"], s["val_net"]) > 0 or s["title_delta"] > 0)
                self.assertAlmostEqual(
                    s["title_delta"], sum(s["after"]) - sum(profiles[t]["before"]), places=7
                )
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
