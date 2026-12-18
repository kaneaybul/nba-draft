import copy
import unittest
from .stage_pick_reconciliation import PICKS, apply_reviewed_signings, ledger_id, reconcile


def fixtures(cutoff):
    picks, assets = [], []
    for origin, year, rnd, description in PICKS:
        ident=ledger_id(origin,year,rnd)
        picks.append(dict(origin_team=origin,draft_year=year,round=rnd,asset_type="team_pick",
                          team="CLE",asset_id=ident,protection="",convey_probability=1,
                          description=description))
        assets.append(dict(id=ident,value=1000,holding_probability=1))
    books={t:dict(snapshots=[dict(date=cutoff,assets=copy.deepcopy(assets) if t=="DEN" else [],
                                  total=2000 if t=="DEN" else 0)]) for t in ("CLE","DEN","LAC")}
    return picks,books


class Reconciliation(unittest.TestCase):
    def test_pretrade_links_only(self):
        p,b=fixtures("2026-12-16")
        result=reconcile(p,b)
        self.assertEqual({x["owner"] for x in result},{"DEN"})
        self.assertEqual(len(b["DEN"]["snapshots"][-1]["assets"]),2)

    def test_posttrade_transfer_and_replay(self):
        p,b=fixtures("2026-12-17")
        reconcile(p,b)
        first=copy.deepcopy((p,b))
        reconcile(p,b)
        self.assertEqual((p,b),first)
        self.assertEqual(b["DEN"]["snapshots"][-1]["total"],0)
        self.assertEqual(b["LAC"]["snapshots"][-1]["total"],2000)

    def test_protected_or_later_data_fail_closed(self):
        p,b=fixtures("2026-12-17")
        p[0]["protection"]="top four"
        with self.assertRaises(ValueError):
            reconcile(p,b)
        p,b=fixtures("2026-12-18")
        with self.assertRaises(ValueError):
            reconcile(p,b)

    def test_signing_rejects_different_agreement(self):
        with self.assertRaises(ValueError):
            apply_reviewed_signings({"contracts":[dict(nba_id=1629637,team="UTA",row_type="player",
                    contract_type="VETERAN EXTENSION",contract_notes="Signed agreement known from 2026-07-10")]})


if __name__=="__main__":
    unittest.main()
