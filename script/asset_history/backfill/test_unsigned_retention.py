import gzip
import json
import sys
import unittest
from pathlib import Path

BACKFILL = Path(__file__).resolve().parent
REPO = BACKFILL.parents[2]
sys.path.insert(0, str(BACKFILL))

import unsigned_retention as ur


class UnsignedRetentionTest(unittest.TestCase):
    def test_fallback_prior_ordering_and_bounds(self):
        model = ur.UnsignedRetentionModel()
        p_star = model.predict(2022, total=4.5, age=27.0, mpg=35.0, is_rfa=False)
        p_starter = model.predict(2022, total=1.5, age=28.5, mpg=32.0, is_rfa=False)
        p_fringe = model.predict(2022, total=-2.5, age=30.0, mpg=12.0, is_rfa=False)
        p_rfa = model.predict(2022, total=1.0, age=23.0, mpg=30.0, is_rfa=True)
        p_ufa_same = model.predict(2022, total=1.0, age=23.0, mpg=30.0, is_rfa=False)
        self.assertGreater(p_star, p_starter)
        self.assertGreater(p_starter, p_fringe)
        self.assertGreater(p_rfa, p_ufa_same)
        for p in (p_star, p_starter, p_fringe, p_rfa):
            self.assertGreaterEqual(p, ur.MIN_RETENTION_PROB)
            self.assertLessEqual(p, ur.MAX_RETENTION_PROB)

    def test_is_rfa_boundary(self):
        self.assertTrue(ur.is_rfa_boundary((2022, 10), 2027, 4.0))
        self.assertFalse(ur.is_rfa_boundary((2022, 10), 2028, 5.0))
        self.assertFalse(ur.is_rfa_boundary((2022, 40), 2027, 4.0))
        self.assertTrue(ur.is_rfa_boundary((2022, 40), 2026, 3.0))
        self.assertTrue(ur.is_rfa_boundary(None, 2027, 2.0))
        self.assertFalse(ur.is_rfa_boundary(None, 2027, 6.0))

    def test_empirical_fit_strictly_respects_completed_year(self):
        # Build a synthetic runtime_root with impact_{yr}.json for 2022..2025
        import tempfile

        agreements_gz = REPO / 'processed/asset_history/contracts/contract_agreements.json.gz'
        if not agreements_gz.is_file():
            self.skipTest('contract_agreements.json.gz not present')
        agreements = json.loads(gzip.decompress(agreements_gz.read_bytes()))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app_model = root / 'app_model'
            app_model.mkdir()
            src_dir = REPO / 'frontend/public/data/v2/impact_players'
            for yr in range(2022, 2027):
                p = src_dir / f'{yr}.json'
                if p.is_file():
                    (app_model / f'impact_{yr}.json').write_bytes(p.read_bytes())

            model = ur.UnsignedRetentionModel(root, agreements)
            _, _, method_2022, n_2022 = model.fit_asof(2022)
            _, _, method_2023, n_2023 = model.fit_asof(2023)
            _, _, method_2026, n_2026 = model.fit_asof(2026)

            self.assertEqual(method_2022, 'explicit_retention_prior_v1')
            self.assertEqual(n_2022, 0)
            self.assertEqual(method_2023, 'asof_empirical_retention_logistic_v1')
            self.assertGreaterEqual(n_2023, 100)
            self.assertGreater(n_2026, n_2023)

            # Check realistic 2026 archetype ordering
            p_mpj = model.predict(2026, total=1.7, age=28.9, mpg=32.7, is_rfa=False)
            p_superstar = model.predict(2026, total=6.0, age=28.0, mpg=35.0, is_rfa=False)
            p_fringe = model.predict(2026, total=-2.5, age=30.0, mpg=12.0, is_rfa=False)
            p_good_rfa = model.predict(2026, total=1.0, age=23.0, mpg=32.0, is_rfa=True)
            self.assertGreater(p_superstar, 0.80)
            self.assertTrue(0.45 <= p_mpj <= 0.68, f'Expected MPJ p_retain in [0.45, 0.68], got {p_mpj}')
            self.assertLess(p_fringe, 0.20)
            self.assertGreater(p_good_rfa, 0.68)


    def test_unsigned_year_cost_identity_and_redeployment(self):
        from unsigned_retention import (
            UNSIGNED_REDEPLOYMENT_VALUE,
            unsigned_year_asset,
            unsigned_year_cost,
        )
        p, c, p_ret = 30e6, 30e6, 0.50
        asset = unsigned_year_asset(p, c, p_ret)
        self.assertAlmostEqual(asset, 30e6 * (0.50 + 0.50 * UNSIGNED_REDEPLOYMENT_VALUE), places=2)
        c_eff = unsigned_year_cost(p, c, p_ret)
        self.assertAlmostEqual(1.8 * p - 0.8 * c_eff, asset, places=2)
        self.assertAlmostEqual(unsigned_year_cost(p, c, 1.0), c, places=2)
        star_signed = 1.8 * 60e6 - 0.8 * 50e6
        star_unsigned = unsigned_year_asset(60e6, 50e6, 0.85)
        self.assertLess(star_unsigned, star_signed)


if __name__ == '__main__':
    unittest.main()
