"""Offline diagnostics. Run python -m script.trade_finder.validate_model."""

from . import build_trade_suggestions as builder
from .title_model import League, roster, calibrate
import sys
from collections import defaultdict
import math
from statistics import mean
import json
import tempfile
from pathlib import Path

src = Path(__file__).resolve().parents[2] / "frontend/public/data/v2/team_schedules"
with tempfile.TemporaryDirectory() as td:
    d = Path(td) / "v2/team_schedules"
    d.mkdir(parents=True)
    preds = []
    for f in sorted(src.glob("*.json")):
        if not f.stem.isdigit() or int(f.stem) >= 2027:
            continue
        if int(f.stem) >= 2022:
            b, c, _, _, _ = calibrate(Path(td))
            games = json.loads(f.read_text())
            margins = defaultdict(list)
            for g in games:
                if g["season_type"] == "Regular Season" and g["is_completed"]:
                    m = g["home_score"] - g["away_score"]
                    margins[g["home_team"]].append(m)
                    margins[g["away_team"]].append(-m)
            for g in games:
                if g["season_type"] == "Playoffs" and g["is_completed"]:
                    diff = mean(margins[g["home_team"]]) - mean(margins[g["away_team"]])
                    preds.append(
                        (
                            1 / (1 + math.exp(-b * diff - c)),
                            1 / (1 + math.exp(-c)),
                            float(g["home_score"] > g["away_score"]),
                        )
                    )
        (d / f.name).symlink_to(f.resolve())
    print(
        "Playoff games, Brier, home-only Brier",
        len(preds),
        mean(((p - y) ** 2 for p, q, y in preds)),
        mean(((q - y) ** 2 for p, q, y in preds)),
    )

data = json.loads((src.parents[1] / "trade_suggestions.json").read_text())
deals = data["deals"]
print(
    "Deals, teams, warnings",
    len(deals),
    len(data["by_team"]),
    sum(d["review"] == "warning" for d in deals),
)
sides = [s for d in deals for s in d["sides"].values()]
print(
    "Sides surrendering controlled DCF, also losing titles",
    sum(s["controlled"] < 0 for s in sides),
    sum(s["controlled"] < 0 and s["title_delta"] <= 0 for s in sides),
)
print("Max firsts in one offer", max(sum(k["round"] == 1 for k in s["out_picks"]) for s in sides))
print(
    "Deals with at least one $30M salary",
    sum(any(p["sal27"] >= 30 for s in d["sides"].values() for p in s["in_players"]) for d in deals),
)

# Reprice identical packages. Keep the fitted odds curve and its dollar
# conversion fixed so only the changes to rotation inputs are measured.


def replay(league, thresholds, feed):
    lookup = {q["id"]: q for team in league.teams.values() for q in team["players"] + team["inventory"]}
    accepted = set()
    for d in feed["deals"]:
        legs = {
            t: {
                k: [lookup[q["id"]] for q in s[k]]
                for k in ("in_players", "out_players", "in_picks", "out_picks")
            }
            for t, s in d["sides"].items()
        }
        terms = builder.player_terms(league, legs, thresholds, {})
        scores = terms and builder.apply_rights(legs, terms)
        if scores and all(s["gain"] > 0 for s in scores.values()):
            accepted.add(d["id"])
    return len(accepted), len(accepted.intersection(feed["by_team"].get("UTA", [])))


inputs = builder.load_inputs()
league = League(builder.build_team_profiles(inputs), builder.DATA_DIR, inputs["history"])
feeds = [data] + [json.loads(Path(f).read_text()) for f in sys.argv[1:]]
for feed in feeds:
    if feed["as_of"] != data["as_of"]:
        raise ValueError("Fixed-package comparisons need the same snapshot date")
    print(
        feed["model"],
        "deals",
        len(feed["deals"]),
        "passing (league, Utah)",
        replay(league, inputs["thresholds"], feed),
    )

for t, p in league.teams.items():
    for q in p["players"]:
        shares = q["shares"]
        top = sorted(range(5), key=shares.__getitem__, reverse=True)[:2]
        scale = sum(shares[j] for j in top)
        q["shares"] = tuple(x / scale if i in top else 0.0 for i, x in enumerate(shares))
    m, v, _ = roster(p["players"])
    p["offset"] = p["net_rating"] - m[0]
    m[0] = p["net_rating"]
    league.base[t] = m, v
    league.weights[t] = league.weight(m, v)
league.sums = [sum(col) for col in zip(*league.weights.values())]
league.before = league.odds({})
for feed in feeds:
    print(feed["model"], "top two positions (league, Utah)", replay(league, inputs["thresholds"], feed))
