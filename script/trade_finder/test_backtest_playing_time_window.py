import unittest
from .backtest_playing_time_window import score, trained_blend


def row(d, gp, minutes, remaining):
    return dict(nba_id=1, player_name="Test", current_roster_team="UTA",
                pool_status="roster", minutes_checked_at=d, minutes_actual_games=gp,
                minutes_actual=minutes, minutes_remaining_team_games=remaining,
                minutes_remaining_games=remaining*.5, minutes_remaining=remaining*10,
                minutes_remaining_mpg=20)


class TestWindows(unittest.TestCase):
    def test_no_appearances_is_not_zero_mpg(self):
        a = [row("2026-12-01", 10, 200, 62)]
        b = [row("2026-12-10", 10, 200, 58)]
        report = score(a,b)
        self.assertEqual({r["metric"] for r in report["scores"]}, {"games","minutes"})
        self.assertEqual(report["scores"][0]["rmse"], 2.)

    def test_training_cannot_overlap_test(self):
        a = [row("2026-12-01", 10, 200, 62)]
        b = [row("2026-12-10", 12, 241, 58)]
        with self.assertRaisesRegex(ValueError, "non-overlapping"):
            score(a,b,(a,b))

    def test_learn_convex_coefficient(self):
        records = [dict(forecast=(3.,84.,28.), flat=(5.,100.,20.), observed=(4.,96.,24.))]
        self.assertEqual(trained_blend(records), {"games":.5, "conditional_mpg":.5})


if __name__ == "__main__":
    unittest.main()
