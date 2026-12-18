import unittest

from .audit_trade_valuation import acceptable_interval, audit


class ValuationAudit(unittest.TestCase):
    def test_break_even(self):
        self.assertEqual(acceptable_interval(10, -5), (0.5, None))
        self.assertEqual(acceptable_interval(-10, 6), (0.0, 0.6))
        self.assertIsNone(acceptable_interval(-10, 0))
        self.assertIsNone(acceptable_interval(0, 0))
        self.assertEqual(acceptable_interval(0, 1), (0.0, None))

    def test_joint_band_and_title_path(self):
        a = dict(after=[0.1, 0.3], court=10, residual=-5, gain=5, val_net=2,
                 sal_delta=5, in_players=[], out_players=[], in_picks=[], out_picks=[])
        b = dict(a, after=[0.05, 0.05], court=-10, residual=6, gain=-4)
        report = audit(dict(as_of="2026-12-17", model="test", team_profiles={
            "UTA": {"before": [0.15, 0.25]}, "DEN": {"before": [0.1, 0.1]}},
            deals=[dict(id="fixed", headline="Fixed trade", sides={"UTA": a, "DEN": b})]))
        deal = report["deals"][0]
        self.assertEqual(deal["joint_positive_scale_band"], [0.5, 0.6])
        self.assertAlmostEqual(deal["sides"]["UTA"]["delta_expected_titles"], 0)
        self.assertAlmostEqual(deal["sides"]["DEN"]["delta_expected_titles"], -0.1)
