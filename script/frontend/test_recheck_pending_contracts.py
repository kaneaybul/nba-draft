"""Offline unit tests for pending contract reconciliation and duplicate signing anchoring."""
from __future__ import annotations

import io
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "script/frontend"))

from build_shared_contracts import _earliest_contiguous_signing
from recheck_pending_contracts import (
    _names_compatible,
    fetch_official_nba_profile,
    find_team_roster_urls,
    recheck,
)


class _FakeResponse:
    def __init__(self, html: str, url: str):
        self._buf = io.BytesIO(html.encode("utf-8"))
        self._url = url

    def geturl(self) -> str:
        return self._url

    def read(self, n: int = -1) -> bytes:
        return self._buf.read(n)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _make_agreement(
    nba_id: int,
    player_name: str,
    source_profile_name: str,
    dob: str,
    team: str,
    known_from: str,
    url: str,
    *,
    two_way: bool = True,
    amount: float = 569637.0,
):
    return {
        "nba_id": nba_id,
        "player_name": player_name,
        "source_profile_name": source_profile_name,
        "source_profile_birthdate": dob,
        "signing_team": team,
        "known_from": known_from,
        "source": url,
        "contract_type": "TWO-WAY CONTRACT" if two_way else "VETERAN CONTRACT (REST OF SEASON)",
        "resets_prior_schedule": True,
        "schedule_complete": True,
        "table_complete": True,
        "expiry_season": 2027,
        "salaries": [{"year": 2027, "amount": amount, "known_from": known_from}],
    }


class EarliestContiguousSigningTests(unittest.TestCase):
    def test_duplicate_espn_repost_anchors_to_original_signing(self):
        events = [
            {
                "date": "2026-11-30",
                "event_id": "ESPN_ORIG",
                "source": "https://site.api.espn.com/...",
                "roster_capture": False,
                "parsed_actions": [{"action": "add", "nba_id": 1630560, "to_team": "UTA", "two_way": False}],
            },
            {
                "date": "2026-12-02",
                "event_id": "ESPN_DUP",
                "source": "https://site.api.espn.com/...",
                "roster_capture": False,
                "parsed_actions": [{"action": "add", "nba_id": 1630560, "to_team": "UTA", "two_way": False}],
            },
        ]
        eff_date, eff_id = _earliest_contiguous_signing(events, 1630560, "UTA", False, "2026-12-02", "ESPN_DUP")
        self.assertEqual((eff_date, eff_id), ("2026-11-30", "ESPN_ORIG"))

    def test_intervening_waiver_blocks_walkback(self):
        events = [
            {
                "date": "2026-11-20",
                "event_id": "ESPN_1",
                "source": "https://site.api.espn.com/...",
                "parsed_actions": [{"action": "add", "nba_id": 100, "to_team": "UTA", "two_way": False}],
            },
            {
                "date": "2026-11-25",
                "event_id": "ESPN_WAIVE",
                "source": "https://site.api.espn.com/...",
                "parsed_actions": [{"action": "remove", "nba_id": 100, "from_team": "UTA"}],
            },
            {
                "date": "2026-11-28",
                "event_id": "ESPN_2",
                "source": "https://site.api.espn.com/...",
                "parsed_actions": [{"action": "add", "nba_id": 100, "to_team": "UTA", "two_way": False}],
            },
        ]
        eff_date, eff_id = _earliest_contiguous_signing(events, 100, "UTA", False, "2026-11-28", "ESPN_2")
        self.assertEqual((eff_date, eff_id), ("2026-11-28", "ESPN_2"))

    def test_two_way_conversion_blocks_walkback(self):
        events = [
            {
                "date": "2026-11-20",
                "event_id": "ESPN_TW",
                "source": "https://site.api.espn.com/...",
                "parsed_actions": [{"action": "add", "nba_id": 100, "to_team": "CLE", "two_way": True}],
            },
            {
                "date": "2026-11-28",
                "event_id": "ESPN_STD",
                "source": "https://site.api.espn.com/...",
                "parsed_actions": [{"action": "add", "nba_id": 100, "to_team": "CLE", "two_way": False}],
            },
        ]
        eff_date, eff_id = _earliest_contiguous_signing(events, 100, "CLE", False, "2026-11-28", "ESPN_STD")
        self.assertEqual((eff_date, eff_id), ("2026-11-28", "ESPN_STD"))


class NameCompatibilityTests(unittest.TestCase):
    def test_exact_match_without_dob(self):
        self.assertTrue(_names_compatible("JONAS AIDOO", "Jonas Aidoo", dob_verified=False))
        self.assertFalse(_names_compatible("ZACH AUSTIN", "Zack Austin", dob_verified=False))

    def test_spelling_and_nickname_variants_require_dob(self):
        self.assertTrue(_names_compatible("ZACH AUSTIN", "Zack Austin", dob_verified=True))
        self.assertTrue(_names_compatible("CAMERON THOMAS", "Cam Thomas", dob_verified=True))
        self.assertTrue(_names_compatible("NICOLAS CLAXTON", "Nic Claxton", dob_verified=True))

    def test_twins_with_same_initial_rejected(self):
        self.assertFalse(_names_compatible("Amen Thompson", "Ausar Thompson", dob_verified=True))
        self.assertFalse(_names_compatible("Keegan Murray", "Kris Murray", dob_verified=True))
        self.assertFalse(_names_compatible("Caleb Martin", "Cody Martin", dob_verified=True))
        self.assertFalse(_names_compatible("Marcus Morris Sr.", "Markieff Morris", dob_verified=True))


class OfficialProfileAndRosterFallbackTests(unittest.TestCase):
    def test_fetch_official_nba_profile_valid_and_invalid(self):
        payload = {
            "props": {
                "pageProps": {
                    "player": {
                        "info": {
                            "PERSON_ID": 1643265,
                            "DISPLAY_FIRST_LAST": "Jonas Aidoo",
                            "BIRTHDATE": "2002-12-10T00:00:00",
                        }
                    }
                }
            }
        }
        html = f'<html><script id="__NEXT_DATA__">{json.dumps(payload)}</script></html>'
        res = fetch_official_nba_profile(
            1643265,
            "Jonas Aidoo",
            opener=lambda req: _FakeResponse(html, "https://www.nba.com/player/1643265"),
        )
        self.assertEqual(res, ("2002-12-10", "https://www.nba.com/player/1643265"))

        # Reject non-nba.com redirect
        bad_host = fetch_official_nba_profile(
            1643265,
            "Jonas Aidoo",
            opener=lambda req: _FakeResponse(html, "https://evil.example/player/1643265"),
        )
        self.assertIsNone(bad_host)

        # Reject mismatched NBA ID
        bad_id = fetch_official_nba_profile(
            1643113,
            "Jonas Aidoo",
            opener=lambda req: _FakeResponse(html, "https://www.nba.com/player/1643113"),
        )
        self.assertIsNone(bad_id)

    def test_find_team_roster_urls_matches_last_name(self):
        html = (
            '<a href="/players/donovan-mitchell">Donovan Mitchell</a>'
            '<a href="/players/zach-austin">Zach Austin</a>'
            '<a href="/players/evan-mobley">Evan Mobley</a>'
        )
        urls = find_team_roster_urls(
            "CLE",
            "Zack Austin",
            opener=lambda req: _FakeResponse(html, "https://www.salaryswish.com/teams/cavaliers"),
        )
        self.assertEqual(urls, ["https://www.salaryswish.com/players/zach-austin"])

    def test_recheck_resolves_spelling_variant_via_team_roster_fallback(self):
        pending = [
            {
                "nba_id": 1643113,
                "player_name": "Zack Austin",
                "team": "CLE",
                "known_from": "2026-11-18",
                "two_way": True,
                "event_id": "ESPN_AUSTIN",
                "verified_official_birthdate": "2001-08-11",
                "official_identity_source": "https://www.nba.com/player/1643113",
            }
        ]
        alt_url = "https://www.salaryswish.com/players/zach-austin"

        def fake_fetcher(player, out, refresh, raw_dir, asof):
            if player.get("source_url") == alt_url:
                return {
                    "nba_id": 1643113,
                    "status": "available",
                    "url": alt_url,
                    "agreements": [
                        _make_agreement(
                            1643113,
                            "Zack Austin",
                            "ZACH AUSTIN",
                            "Aug 11, 2001",
                            "CLE",
                            "2026-11-18",
                            alt_url,
                        )
                    ],
                }
            return {"nba_id": 1643113, "status": "unavailable", "url": "https://www.salaryswish.com/players/zack-austin", "agreements": []}

        res = recheck(
            pending,
            [],
            "2026-12-05",
            fetcher=fake_fetcher,
            team_url_finder=lambda team, name: [alt_url] if team == "CLE" else [],
        )
        self.assertEqual(len(res["reviewed_additions"]), 1)
        self.assertEqual(res["reviewed_additions"][0]["source"], alt_url)
        self.assertEqual(res["reviewed_additions"][0]["pending_event_id"], "ESPN_AUSTIN")
        self.assertEqual(res["pending"], [])

    def test_recheck_rejects_spelling_variant_when_dob_mismatches(self):
        pending = [
            {
                "nba_id": 1643113,
                "player_name": "Zack Austin",
                "team": "CLE",
                "known_from": "2026-11-18",
                "two_way": True,
                "event_id": "ESPN_AUSTIN",
                "verified_official_birthdate": "2001-08-11",
                "official_identity_source": "https://www.nba.com/player/1643113",
            }
        ]
        alt_url = "https://www.salaryswish.com/players/zach-austin"

        def fake_fetcher(player, out, refresh, raw_dir, asof):
            if player.get("source_url") == alt_url:
                return {
                    "nba_id": 1643113,
                    "status": "available",
                    "url": alt_url,
                    "agreements": [
                        _make_agreement(
                            1643113,
                            "Zack Austin",
                            "ZACH AUSTIN",
                            "Jan 1, 1999",  # Wrong DOB!
                            "CLE",
                            "2026-11-18",
                            alt_url,
                        )
                    ],
                }
            return {"nba_id": 1643113, "status": "unavailable", "url": "https://www.salaryswish.com/players/zack-austin", "agreements": []}

        res = recheck(
            pending,
            [],
            "2026-12-05",
            fetcher=fake_fetcher,
            team_url_finder=lambda team, name: [alt_url],
        )
        self.assertEqual(res["reviewed_additions"], [])
        self.assertEqual(len(res["pending"]), 1)

    def test_recheck_reuses_saved_profile_with_spelling_variant(self):
        alt_url = "https://www.salaryswish.com/players/zach-austin"
        saved = [
            _make_agreement(
                1643113,
                "Zack Austin",
                "ZACH AUSTIN",
                "Aug 11, 2001",
                "CLE",
                "2026-11-18",
                alt_url,
                two_way=True,
            )
        ]
        pending = [
            {
                "nba_id": 1643113,
                "player_name": "Zack Austin",
                "team": "CLE",
                "known_from": "2026-12-05",
                "two_way": False,
                "event_id": "ESPN_CONV",
            }
        ]

        def fake_fetcher(player, out, refresh, raw_dir, asof):
            self.assertEqual(player.get("source_url"), alt_url)
            return {
                "nba_id": 1643113,
                "status": "available",
                "url": alt_url,
                "agreements": [
                    _make_agreement(
                        1643113,
                        "Zack Austin",
                        "ZACH AUSTIN",
                        "Aug 11, 2001",
                        "CLE",
                        "2026-12-05",
                        alt_url,
                        two_way=False,
                        amount=1500000.0,
                    )
                ],
            }

        res = recheck(pending, saved, "2026-12-05", fetcher=fake_fetcher)
        self.assertEqual(len(res["reviewed_additions"]), 1)
        self.assertEqual(res["reviewed_additions"][0]["pending_event_id"], "ESPN_CONV")


if __name__ == "__main__":
    unittest.main()
