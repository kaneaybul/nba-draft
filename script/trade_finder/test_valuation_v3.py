import unittest
import numpy as np

from .valuation_v3 import Valuation, centered, player_draws
from .search_v3 import alternatives, dominates, status


class ValuationV3(unittest.TestCase):
    def test_persistent_paired_draws_leave_point_workload_unchanged(self):
        p = dict(id="player", path=[(1.2, 22, 0)] * 8, roles=[30] * 8, control=2, keep=.45)
        impact = {h: centered([-1, 0, 1]) for h in range(1, 5)}
        roles = {None: (centered([-10, 0, 10]), centered([-5, 0, 5]))}
        a, m = player_draws(p, impact, roles, 11, 32)
        b, n = player_draws(dict(p, team="other"), impact, roles, 11, 32)
        np.testing.assert_array_equal(a, b)
        np.testing.assert_array_equal(m, n)
        np.testing.assert_allclose(m.mean(axis=1), np.ones(8)*22, atol=1e-6)
        np.testing.assert_array_equal(a[0], 1.2)
        np.testing.assert_array_equal(m[0], 22)
        np.testing.assert_array_equal(a[1], a[4])

    def test_tail_report_does_not_overwrite_first_five(self):
        s = Valuation.summary(np.zeros(8), np.arange(8)/100.)
        self.assertAlmostEqual(s["expected_titles_delta_5"], .10)
        self.assertAlmostEqual(s["tail_titles_delta_6_to_8"], .18)
        self.assertAlmostEqual(s["expected_titles_delta_8"], .28)

    def test_same_roster_odds_and_league_normalization(self):
        v = object.__new__(Valuation)
        v.base_mean_weights = {"UTA": np.ones((8,1)), "DEN": np.ones((8,1))*2}
        v.mean_den = sum(v.base_mean_weights.values())
        q = v.odds({}, v.base_mean_weights)
        np.testing.assert_allclose(sum(q.values()), 1)
        same = v.odds({"UTA": v.base_mean_weights["UTA"]}, q)
        np.testing.assert_array_equal(same["UTA"], q["UTA"])

    def test_no_arbitrary_exchange_rate(self):
        self.assertEqual(status(.01, -1.), "requires_tradeoff")
        self.assertEqual(status(-.01, 1.), "requires_tradeoff")
        self.assertEqual(status(.01, 0.), "improves_vs_hold")
        self.assertEqual(status(-.01, -1.), "not_better_than_hold")
        self.assertFalse(dominates([.01, -1], [0, 0]))

    def test_outside_options_share_neither_roster_nor_right(self):
        def d(i, teams, assets):
            return dict(id=i, teams=teams, assets=[dict(id=a) for a in assets])
        offered=d("offer", ["UTA","DEN"], ["A","B"])
        candidates=[d("a", ["UTA","BOS"], ["A","C"]),d("b", ["DEN","BOS"], ["B","C"]),
                    d("c", ["DEN","LAL"], ["B","D"]),d("d", ["SEA","LAL"], ["E","D"])]
        self.assertEqual(alternatives(offered,candidates), ["a","c"])


if __name__ == "__main__":
    unittest.main()
