"""Walk-forward playing-time benchmark; does not change the deployed curves.

Reads annual regular-season frontend totals. The historical exports are
reconstructed and coverage-limited, not authenticated forecast vintages.
Unknown outcomes are counted separately and never assumed to be league exits.
"""
import argparse
from collections import defaultdict
import json
from pathlib import Path
from statistics import mean
from math import sqrt, isfinite


def load(path):
    panel, conflicts = {}, {}
    for f in sorted(path.glob("*.json")):
        if not f.stem.isdecimal():
            continue
        year = int(f.stem)
        players = {}
        repeated = set()
        for row in json.loads(f.read_text()):
            pid, gp, minutes, age = (row.get(k) for k in ("nba_id", "games", "Minutes", "age"))
            if not pid or any(not isinstance(x, (float, int)) or not isfinite(x) for x in (gp, minutes, age)):
                continue
            if gp <= 0 or minutes < 0 or not 16 <= age <= 50:
                continue
            # Preserve the previously used 82-game equivalent for shortened
            # source seasons. Actual forecast targets are full seasons only.
            rate = 82 / (72 if year in (2020, 2021) else 82)
            gp_per_82 = min(82, gp * rate)
            mpg = minutes / gp
            if not 0 <= mpg <= 48:
                continue
            record = (gp_per_82, mpg, age)
            if pid in players and players[pid] != record:
                repeated.add(pid)
            players[pid] = record
        panel[year] = {pid: row for pid, row in players.items() if pid not in repeated}
        conflicts[year] = len(repeated)
    return panel, conflicts


def features(panel, year, pid):
    gp, mpg, age = panel[year][pid]
    previous = panel.get(year-1, {}).get(pid)
    # Prior participation change supplements the last season, if available.
    return age, gp, mpg, gp - previous[0] if previous else 0.


def benchmark(panel, final, first=2022):
    scales = (4., 20., 7., 20.)
    samples, origins = defaultdict(list), []
    for target in range(first, final+1):
        for horizon in range(1, 5):
            origin = target-horizon
            if origin < first-1 or origin not in panel or target not in panel:
                continue
            training = [
                (features(panel, y, pid), panel[y+horizon][pid][:2])
                for y in sorted(panel) if y+horizon <= origin and y+horizon in panel
                for pid, (gp, mpg, age) in panel[y].items()
                if gp >= 5 and pid in panel[y+horizon]
            ]
            if len(training) < 60:
                continue
            matched = missing = 0
            for pid, (gp, mpg, age) in panel[origin].items():
                if gp < 5:
                    continue
                observed = panel[target].get(pid)
                if observed is None:
                    missing += 1
                    continue
                matched += 1
                query = features(panel, origin, pid)
                def distance(pair):
                    return sum(((a-b)/s)**2 for a, b, s in zip(pair[0], query, scales))
                nearest = sorted(training, key=distance)[:60]
                w = [1/(.35+distance(pair)) for pair in nearest]
                pred_gp = sum(v*p[1][0] for v,p in zip(w,nearest))/sum(w)
                pred_minutes = sum(v*p[1][0]*p[1][1] for v,p in zip(w,nearest))/sum(w)
                pred_mpg = pred_minutes/pred_gp
                actual = observed[0], observed[1], observed[0]*observed[1]
                for label, z in (("flat", (gp, mpg, gp*mpg)),
                                 ("comparable", (pred_gp, pred_mpg, pred_minutes))):
                    for metric, p, a in zip(("gp", "conditional_mpg", "minutes"), z, actual):
                        samples[horizon, label, metric].append(p-a)
            origins.append(dict(origin=origin, target=target, horizon=horizon,
                                training_pairs=len(training), matched=matched, unknown=missing))
    scores = [
        dict(horizon=h, model=model, metric=m, n=len(v), bias=mean(v),
             mae=mean(map(abs,v)), rmse=sqrt(mean(e*e for e in v)))
        for (h, model, m), v in sorted(samples.items())
    ]
    return origins, scores


def historical_column_coverage(data, last):
    """Count complete column triples without claiming dated forecast custody."""
    rows = []
    for f in sorted(data.glob("*.json")):
        if not f.stem.isdecimal() or not 2021 <= int(f.stem) <= last + 1:
            continue
        year = int(f.stem)
        players = json.loads(f.read_text())
        for h in range(1, 5):
            col = h + 1
            keys = [f"projection_{x}_y{col}" for x in ("games", "mpg", "minutes")]
            count = sum(all(row.get(k) is not None for k in keys) for row in players)
            if count:
                rows.append(dict(origin_export=year, horizon=h, complete_projection_triples=count,
                                 target_completed=year+h<=last,
                                 status="vintage_not_authenticated"))
    return rows


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("data", type=Path, help="frontend/public/data/v2/impact_players")
    p.add_argument("--last-completed", type=int, required=True)
    a = p.parse_args()
    panel, conflicts = load(a.data)
    origins, scores = benchmark(panel, a.last_completed)
    print(json.dumps(dict(
        evidence="matched-survivor reconstructed walk-forward; not the deployed model or archived vintages",
        target_years=list(range(2022,a.last_completed+1)), exports={k: len(v) for k,v in panel.items()},
        historical_column_coverage=historical_column_coverage(a.data, a.last_completed),
        excluded_conflicting_ids=conflicts, origins=origins, scores=scores
    ), indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
