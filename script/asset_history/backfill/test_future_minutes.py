import math
import sys
import unittest
from pathlib import Path

import numpy as np

BACKFILL = Path(__file__).resolve().parent
REPO = BACKFILL.parents[2]
sys.path.insert(0, str(BACKFILL))
sys.path.insert(0, str(REPO / 'script/frontend'))
sys.path.insert(0, str(REPO / 'script/frontend/shared_minutes_rollout/core/candidate'))

import future_minutes as fm
import prepare_shared_minutes_config as psm
from shared_minutes import project_path


def _synthetic_training_data(n_players=260, seed=42):
    rng = np.random.default_rng(seed)
    X_rows, y_act, y_min, y_mpg = [], [], [], []
    for _ in range(n_players):
        age = float(rng.uniform(19.0, 35.0))
        yoe = max(0.0, age - 19.5)
        total = float(rng.normal(0.0, 2.2))
        games = float(rng.uniform(15.0, 80.0))
        mpg = float(np.clip(18.0 + 3.2 * total + rng.normal(0.0, 4.0), 8.0, 36.0))
        gs_rate = 1.0 if mpg >= 26.0 else 0.0
        prior = [{'games': max(5.0, games - 4.0), 'mpg': max(6.0, mpg - 1.0), 'total': total - 0.2}]
        for h in range(1, 6):
            fut_age = age + h
            age_pen = max(0.0, fut_age - 26.0) * 140.0 + max(0.0, fut_age - 30.0) * 180.0
            young_boost = max(0.0, 24.0 - fut_age) * 60.0
            latent = 1200.0 + 220.0 * total + 25.0 * mpg + young_boost - age_pen + float(rng.normal(0.0, 220.0))
            active = 1.0 if latent > 350.0 else 0.0
            mins = float(np.clip(latent, 0.0, fm.MAX_ANNUAL_MINUTES)) if active else 0.0
            out_mpg = float(np.clip(mpg + 0.5 * total - 0.5 * max(0.0, fut_age - 28.0), 6.0, 37.0)) if active else float('nan')
            X_rows.append(
                fm.pooled_feature_row(
                    age=age,
                    yoe=yoe,
                    total=total,
                    games=games,
                    mpg=mpg,
                    horizon=h,
                    prior_records=prior,
                    position='G',
                    gs_rate=gs_rate,
                    prev_gs_rate=gs_rate,
                )
            )
            y_act.append(active)
            y_min.append(mins)
            y_mpg.append(out_mpg)
    return (
        np.asarray(X_rows, dtype=float),
        np.asarray(y_act, dtype=float),
        np.asarray(y_min, dtype=float),
        np.asarray(y_mpg, dtype=float),
    )


class ReconcileGamesMpgTest(unittest.TestCase):
    def test_preserves_product_and_bounds(self):
        for emin, cond_mpg in [
            (0.0, 20.0),
            (400.0, 15.0),
            (1800.0, 30.0),
            (2900.0, 20.0),   # would exceed 82 games if mpg stayed at 20
            (4000.0, 42.0),   # exceeds MAX_ANNUAL_MINUTES
            (100.0, 2.0),     # below MIN_COND_MPG
        ]:
            g, m = fm.reconcile_games_mpg(emin, cond_mpg)
            self.assertGreaterEqual(g, 0.0)
            self.assertLessEqual(g, fm.MAX_GAMES)
            self.assertGreaterEqual(m, fm.MIN_COND_MPG)
            self.assertLessEqual(m, fm.MAX_MPG)
            expected = max(0.0, min(fm.MAX_ANNUAL_MINUTES, emin))
            self.assertAlmostEqual(g * m, expected, places=6)


class MonotonicMinutesEnsembleTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        X, y_act, y_min, y_mpg = _synthetic_training_data()
        cls.model = fm.MonotonicMinutesEnsemble(random_state=615).fit(X, y_act, y_min, y_mpg)

    def test_monotonic_in_impact_and_post_26_age(self):
        # Higher impact total must never reduce expected minutes.
        rows_impact = [
            fm.pooled_feature_row(
                age=25.0, yoe=5.0, total=tot, games=68.0, mpg=26.0, horizon=2,
                prior_records=[{'games': 65.0, 'mpg': 25.0, 'total': tot}],
                position='F', gs_rate=0.8, prev_gs_rate=0.8,
            )
            for tot in (-2.0, -0.5, 1.0, 2.5, 4.0)
        ]
        em_imp, gp_imp, mpg_imp = self.model.predict(rows_impact)
        for i in range(len(em_imp) - 1):
            self.assertLessEqual(em_imp[i], em_imp[i + 1] + 1e-6)

        # Older age past 26 (holding horizon, role, impact fixed) must never increase expected minutes.
        rows_age = [
            fm.pooled_feature_row(
                age=a, yoe=8.0, total=1.2, games=70.0, mpg=28.0, horizon=2,
                prior_records=[{'games': 70.0, 'mpg': 28.0, 'total': 1.2}],
                position='F', gs_rate=1.0, prev_gs_rate=1.0,
            )
            for a in (26.0, 28.0, 30.0, 32.0, 35.0)
        ]
        em_age, _, _ = self.model.predict(rows_age)
        for i in range(len(em_age) - 1):
            self.assertGreaterEqual(em_age[i], em_age[i + 1] - 1e-6)

    def test_rookie_missing_lags_produce_valid_finite_anchors(self):
        rookie_rows = [
            fm.pooled_feature_row(
                age=19.0, yoe=0.0, total=-0.3, games=57.0, mpg=30.5, horizon=h,
                prior_records=[], position='G', gs_rate=None, prev_gs_rate=None,
            )
            for h in range(1, 10)
        ]
        self.assertTrue(math.isnan(rookie_rows[0][10]))  # lag1_mpg is NaN for rookies
        emin, gp, mpg = self.model.predict(rookie_rows)
        self.assertTrue(np.all(np.isfinite(emin)))
        self.assertTrue(np.all((gp >= 0.0) & (gp <= fm.MAX_GAMES)))
        self.assertTrue(np.all((mpg >= fm.MIN_COND_MPG) & (mpg <= fm.MAX_MPG)))
        np.testing.assert_allclose(gp * mpg, emin, rtol=1e-6, atol=1e-6)

    def test_apply_forecast_compatibility(self):
        table = {
            '2026': {
                '101': {
                    '2027': {'games': 66.0, 'mpg': 28.0},
                    '2028': {'games': 64.0, 'mpg': 27.5},
                    '2029': {'games': 60.0, 'mpg': 26.5},
                }
            }
        }
        base_path = {
            2027: {'games': 65.0, 'mpg': 30.0},
            2028: {'games': 50.0, 'mpg': 24.0},
            2029: {'games': 45.0, 'mpg': 22.0},
        }
        updated = fm.apply_forecast(
            base_path, table, pid=101, current_year=2027, target_year=2027,
            regular_season_finished=False, observed_games=20, observed_minutes=640.0,
        )
        # Current year keeps base_path; future years use forecast table + observed role adjustment.
        self.assertEqual(updated[2027], base_path[2027])
        self.assertEqual(updated[2028]['games'], 64.0)
        self.assertGreater(updated[2028]['mpg'], 27.5)
        self.assertEqual(updated[2029]['games'], 60.0)


class SharedMinutesIntegrationTest(unittest.TestCase):
    def test_version_whitelisted_in_r_allocator(self):
        r_script = (REPO / 'script/frontend/shared_minutes_rollout/core/candidate/allocate_shared_roles.R').read_text()
        self.assertIn(f'"{psm.VERSION}"', r_script)

    def test_shared_minutes_fit_and_predict_respects_as_of_year(self):
        history = {}
        meta = {}
        rng = np.random.default_rng(7)
        for yr in range(2020, 2026):
            history[yr] = {}
            meta[yr] = {}
            for pid in range(1, 95):
                age = 20.0 + (pid % 14) + (yr - 2020)
                if age > 38:
                    continue
                games = float(rng.uniform(20.0, 78.0))
                mpg = float(np.clip(14.0 + (pid % 10) * 2.0 + rng.normal(0.0, 2.0), 8.0, 35.0))
                impact = float((pid % 10) * 0.6 - 2.0)
                history[yr][pid] = dict(age=age, experience=max(0, int(age - 20)), games=games, mpg=mpg, impact=impact)
                meta[yr][pid] = (f'player {pid}', 'G' if pid % 2 == 0 else 'C')

        model = psm.fit_shared_minutes_model(history, meta, {}, as_of_year=2024, horizons=4)
        # Veteran with prior
        vet_row = {
            'nba_id': 15, 'player_name': 'Player 15', 'position': 'C',
            'age': 26.0, 'yoe': 6, 'total': 1.0,
        }
        gp_v, mpg_v = psm.predict_roster_anchors(model, history, meta, {}, vet_row, season=2025, near_gp=68.0, near_mpg=26.0, horizons=4)
        self.assertEqual(len(gp_v), 4)
        curve_v = project_path(gp_v, mpg_v, 68.0, 26.0, elapsed=20, length=4 * 82 - 20, require_right_support=False)
        self.assertTrue(np.all(np.isfinite(curve_v.minutes)))

        # Rookie without prior
        rookie_row = {
            'nba_id': 9999, 'player_name': 'New Rookie', 'position': 'G',
            'age': 19.5, 'yoe': 0, 'total': -0.4,
        }
        gp_r, mpg_r = psm.predict_roster_anchors(model, history, meta, {}, rookie_row, season=2025, near_gp=58.0, near_mpg=29.0, horizons=4)
        self.assertEqual(len(gp_r), 4)
        curve_r = project_path(gp_r, mpg_r, 58.0, 29.0, elapsed=20, length=4 * 82 - 20, require_right_support=False)
        self.assertTrue(np.all(np.isfinite(curve_r.minutes)))


if __name__ == '__main__':
    unittest.main()
