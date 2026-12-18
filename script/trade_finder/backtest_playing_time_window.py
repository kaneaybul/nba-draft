"""Score a predated roster's rest-of-season playing time rates on a later window.

Usage: python -m script.trade_finder.backtest_playing_time_window OPENING.json CLOSING.json
Same-team players only. Prorating a season projection is not a date-specific
injury forecast, but it gives a fair common-denominator rate diagnostic.
"""
import argparse
from collections import Counter, defaultdict
from datetime import date
import json
from math import isfinite, sqrt
from pathlib import Path
from statistics import mean


def rows_by_id(rows):
    output = {}
    for r in rows:
        pid = r["nba_id"]
        if pid in output:
            raise ValueError(f"Duplicate player {pid}")
        output[pid] = r
    return output


def timestamp(rows):
    counts = Counter(r["minutes_checked_at"][:10] for r in rows if r.get("minutes_checked_at"))
    if not counts:
        raise ValueError("No dated minutes ledger")
    result, _ = counts.most_common(1)[0]
    return date.fromisoformat(result)


def records(initial, final):
    opening, closing = timestamp(initial), timestamp(final)
    if opening >= closing:
        raise ValueError("Require a strictly earlier forecast")
    a, z = rows_by_id(initial), rows_by_id(final)
    drops, usable = Counter(), []
    for pid, old in a.items():
        team = old.get("current_roster_team")
        if team in (None, "", "FA") or old.get("pool_status") not in ("roster", None):
            drops["not_rostered_at_open"] += 1
            continue
        new = z.get(pid)
        if not new or new.get("current_roster_team") != team or new.get("pool_status") not in ("roster", None):
            drops["team_changed_or_unmatched"] += 1
            continue
        if any(r.get("minutes_checked_at","")[:10] != d.isoformat()
               for r, d in [(old, opening), (new, closing)]):
            drops["ledger_date_mismatch"] += 1
            continue
        keys = ("minutes_actual_games", "minutes_actual", "minutes_remaining_team_games")
        if any(not isinstance(r.get(k),(int,float)) or not isfinite(r[k]) for r in (old,new) for k in keys):
            drops["missing_actuals"] += 1
            continue
        if any(not isinstance(old.get(k),(int,float)) or not isfinite(old[k])
               for k in ("minutes_remaining_games", "minutes_remaining", "minutes_remaining_mpg")):
            drops["missing_forecast"] += 1
            continue
        old_rem, new_rem = old[keys[2]], new[keys[2]]
        elapsed = old_rem - new_rem
        old_gp, old_mp = old[keys[0]], old[keys[1]]
        actual_gp, actual_min = new[keys[0]]-old_gp, new[keys[1]]-old_mp
        elapsed_before = 82-old_rem
        if not 0 < elapsed <= old_rem or not 0 <= actual_gp <= elapsed or actual_min < 0:
            drops["non_reconciling_actuals"] += 1
            continue
        if not 0 < old_gp <= elapsed_before:
            drops["no_opening_flat_baseline"] += 1
            continue
        predicted = (old["minutes_remaining_games"]/old_rem*elapsed,
                     old["minutes_remaining"]/old_rem*elapsed, old["minutes_remaining_mpg"])
        flat = (old_gp/elapsed_before*elapsed, old_mp/elapsed_before*elapsed, old_mp/old_gp)
        actual = (actual_gp, actual_min, actual_min/actual_gp if actual_gp > 0 else None)
        usable.append(dict(pid=pid, name=old["player_name"], team=team, team_games=elapsed,
                           forecast=predicted, flat=flat, observed=actual))
    return opening, closing, usable, drops


def trained_blend(training):
    """Convex least-squares blends on GP and conditional MPG, fit before scoring."""
    weights = {}
    for i, metric in ((0, "games"), (2, "conditional_mpg")):
        terms = [(r["forecast"][i]-r["flat"][i], r["observed"][i]-r["flat"][i])
                 for r in training if r["observed"][i] is not None]
        denominator=sum(x*x for x, _ in terms)
        weights[metric] = min(1.,max(0.,sum(x*y for x,y in terms)/denominator)) if denominator else 0.
    return weights


def score(initial, final, fit=None):
    opening, closing, usable, drops = records(initial, final)
    samples, focal = defaultdict(list), {}
    w = None
    if fit is not None:
        _, fit_closing, training, _ = records(*fit)
        if fit_closing > opening or not training:
            raise ValueError("Require a non-overlapping completed training window")
        w = trained_blend(training)
    for row in usable:
        predicted, flat, actual = (row[k] for k in ("forecast","flat","observed"))
        models = {"dated_forecast": predicted,"season_to_date_rate": flat}
        if w is not None:
            gp = flat[0] + w["games"]*(predicted[0]-flat[0])
            mpg = flat[2] + w["conditional_mpg"]*(predicted[2]-flat[2])
            models["blend_fitted_on_prior_window"] = (gp, gp*mpg, mpg)
        for name, f in models.items():
            for metric, x, y in zip(("games","minutes","conditional_mpg"),f,actual):
                if y is not None:
                    samples[name,metric].append(x-y)
        pid = row["pid"]
        if pid in (1628374, 1630200, 1641718, 1643408):
            focal[str(pid)] = row
    return dict(opening=opening.isoformat(), closing=closing.isoformat(),
                dated_forecast_blend_weights=w,
                scores=[dict(model=m, metric=k, n=len(x), bias=mean(x), mae=mean(map(abs,x)),
                             rmse=sqrt(mean(e*e for e in x))) for (m,k),x in sorted(samples.items())],
                exclusions=dict(drops), focal=focal)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("opening", type=Path)
    p.add_argument("closing", type=Path)
    p.add_argument("--fit", type=Path, nargs=2, metavar=("EARLIER_OPENING","EARLIER_CLOSING"))
    args=p.parse_args()
    read = lambda f: json.loads(f.read_text())
    print(json.dumps(score(read(args.opening),read(args.closing), tuple(map(read,args.fit)) if args.fit else None),
                     indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
