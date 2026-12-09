"""Regression cases for misleading return dates and schedule-based absences."""
from datetime import date, datetime, timezone
import json
from pathlib import Path
import unittest

from refresh_injury_outlook import apply_news_report, calculate_absence, parse_timeline, schedule_games


class InjuryOutlookTests(unittest.TestCase):
    today = date(2026, 10, 19)

    def injury(self, text, reported="2026-10-15T18:00Z", estimated="2026-10-21"):
        return dict(date=reported, shortComment=text, longComment="", details=dict(returnDate=estimated))

    def parse(self, text, **kwargs):
        return parse_timeline(self.injury(text, **kwargs), 2027, self.today)

    def test_review_is_not_a_return(self):
        row = self.parse("The player will be re-evaluated in six weeks.")
        self.assertEqual(row["reevaluation_date"], "2026-11-26")
        self.assertIsNone(row["return_expected"])
        self.assertEqual(row["return_earliest"], "2026-11-26")

    def test_unknown_overrides_next_game_placeholder(self):
        row = self.parse("The player is without a definitive timetable for a return.")
        self.assertIsNone(row["return_expected"])
        self.assertEqual(row["provider_return_date"], "2026-10-21")

    def test_month_window_crosses_year(self):
        row = self.parse("A return between December and January is possible.")
        self.assertEqual(row["return_earliest"], "2026-12-01")
        self.assertEqual(row["return_latest"], "2027-01-31")
        self.assertEqual(row["return_expected"], "2026-12-31")

    def test_minimum_duration_is_not_exact(self):
        row = self.parse("He will miss at least the next four weeks.", reported="2026-10-07T18:00Z")
        self.assertEqual(row["return_earliest"], "2026-11-04")
        self.assertIsNone(row["return_expected"])
        self.assertIsNone(row["return_latest"])

    def test_months_use_calendar(self):
        row = self.parse("He is expected to miss six months.", reported="2026-08-24T18:00Z")
        self.assertEqual(row["return_expected"], "2027-02-24")

    def test_old_season_ending_report_does_not_end_new_season(self):
        row = self.parse("He will miss the remainder of the season.", reported="2026-02-09T18:00Z", estimated="2027-01-01")
        self.assertFalse(row["season_ending"])
        self.assertEqual(row["return_expected"], "2027-01-01")
        self.assertTrue(row["stale_report"])

    def test_current_season_ending_report(self):
        row = self.parse("He will miss the entirety of the 2026-27 season.")
        self.assertTrue(row["season_ending"])
        absence = calculate_absence(row, [], self.today, completed=10)
        self.assertEqual(absence["games_missed_expected"], 72)

    def test_unrelated_season_in_long_comment_does_not_change_season_ending_scope(self):
        injury = self.injury("He suffered a season-ending injury.")
        injury["longComment"] = "He was out of the league after the 2024-25 season."
        self.assertTrue(parse_timeline(injury, 2027, self.today)["season_ending"])
        injury = self.injury("He will miss the remainder of the season.", reported="2026-02-09T18:00Z")
        injury["longComment"] = "His absence could extend into the start of the 2026-27 season. No timetable has been announced."
        row = parse_timeline(injury, 2027, self.today)
        self.assertFalse(row["season_ending"])
        self.assertIsNone(row["return_expected"])

    def test_about_a_month_is_recognized(self):
        row = self.parse("He remains about a month away from returning to the court.", reported="2026-09-28T18:00Z")
        self.assertEqual(row["return_expected"], "2026-10-28")

    def test_expired_dates_are_not_rolled_forward(self):
        row = self.parse("Recovery continues.", estimated="2026-10-17")
        self.assertIsNone(row["return_expected"])

    def test_reported_games_do_not_reset_each_refresh(self):
        row = self.parse("He is expected to miss at least the first five or six games of the regular season.")
        self.assertEqual(row["minimum_games"], 5)
        absence = calculate_absence(row, [], self.today, completed=3)
        self.assertEqual(absence["games_missed_min"], 2)
        self.assertIsNone(absence["games_missed_expected"])

    def test_schedule_count_excludes_return_day(self):
        row = self.parse("Recovery continues.", estimated="2026-10-24")
        games = [dict(date=d, id=str(i)) for i, d in enumerate(["2026-10-21", "2026-10-23", "2026-10-24", "2026-10-27"])]
        self.assertEqual(calculate_absence(row, games, self.today)["games_missed_expected"], 2)

    def test_next_games_are_anchored_to_report_not_season_start(self):
        row = self.parse("He will miss at least the next five games.")
        absence = calculate_absence(row, [], self.today, completed=30, completed_since_report=2)
        self.assertEqual(absence["games_missed_min"], 3)

    def test_incomplete_schedule_fails(self):
        with self.assertRaisesRegex(ValueError, "Incomplete"):
            schedule_games(dict(season=dict(year=2027), events=[]), 2027, datetime.now(timezone.utc))

    def test_excludes_nba_cup_championship_83rd_game(self):
        now = datetime(2026, 12, 9, 15, 0, tzinfo=timezone.utc)
        events = [
            dict(id=str(i), season=dict(year=2027), seasonType=dict(type=2),
                 date="2026-12-20T01:00Z", competitions=[dict(status=dict(type=dict(completed=False)), notes=[])])
            for i in range(82)
        ]
        events.append(dict(
            id="999999", season=dict(year=2027), seasonType=dict(type=2),
            date="2026-12-12T01:00Z",
            competitions=[dict(status=dict(type=dict(completed=False)), notes=[dict(type="event", headline="NBA Cup Championship")])],
        ))
        games, completed, tbd = schedule_games(dict(season=dict(year=2027), events=events), 2027, now)
        self.assertEqual((len(games), completed, tbd), (82, 0, 0))

    def test_expired_review_remains_uncertain(self):
        row = self.parse("He will be re-evaluated in two weeks.", reported="2026-10-01T18:00Z")
        self.assertIsNone(row["return_earliest"])
        self.assertIsNone(row["return_expected"])

    def test_reported_six_to_eight_week_window(self):
        row = self.parse("He will be sidelined for 6-to-8 weeks.", reported="2026-10-27T20:00Z")
        self.assertEqual(row["return_earliest"], "2026-12-08")
        self.assertEqual(row["return_expected"], "2026-12-15")
        self.assertEqual(row["return_latest"], "2026-12-22")

    def news_reports(self):
        return json.loads((Path(__file__).resolve().parents[2] / "raw/injury_news_reports.json").read_text())["reports"]

    def news_row(self, name="jarenjackson", team="UTA", reported="2026-10-27T02:06Z"):
        row = self.parse("Recovery continues.")
        return dict(row, season=2027, team=team, name_key=name, report_date=reported,
                    status="Day-To-Day", injury_type="Knee", schedule_games_remaining=76)

    def test_latest_jaren_news_replaces_old_next_game_estimate(self):
        row = apply_news_report(self.news_row(), self.news_reports(), date(2026, 10, 27))
        self.assertEqual(row["status"], "Out")
        self.assertEqual(row["basis"], "reported_duration")
        self.assertEqual(row["return_expected"], "2026-12-15")
        games = [dict(date=d) for d in ["2026-10-28", "2026-12-08", "2026-12-14", "2026-12-21", "2026-12-22"]]
        absence = calculate_absence(row, games, date(2026, 10, 27))
        self.assertEqual((absence["games_missed_min"], absence["games_missed_expected"], absence["games_missed_max"]), (1, 3, 4))

    def test_cason_keeps_provider_estimate_and_season_out_uncertainty(self):
        row = apply_news_report(self.news_row("casonwallace", "OKC", "2026-10-26T22:05Z"), self.news_reports(), date(2026, 10, 27))
        self.assertEqual(row["return_expected"], "2027-03-02")
        self.assertFalse(row["season_ending"])
        self.assertEqual(row["confidence"], "low")
        self.assertIn("possibly the rest of the season", row["timeline_note"])

    def test_newer_feed_report_supersedes_news_supplement(self):
        row = self.news_row(reported="2026-10-28T12:00Z")
        self.assertEqual(apply_news_report(row, self.news_reports(), date(2026, 10, 28)), row)

    def test_expired_supplement_does_not_freeze_the_outlook(self):
        row = self.news_row()
        self.assertEqual(apply_news_report(row, self.news_reports(), date(2026, 12, 23)), row)

    def test_news_does_not_apply_before_observation_or_to_other_identity(self):
        row = self.news_row()
        self.assertEqual(apply_news_report(row, self.news_reports(), date(2026, 10, 26)), row)
        other = self.news_row(team="MEM")
        self.assertEqual(apply_news_report(other, self.news_reports(), date(2026, 10, 27)), other)


if __name__ == "__main__":
    unittest.main()

