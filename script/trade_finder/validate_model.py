"""Offline diagnostics. Run python -m script.trade_finder.validate_model."""

from .title_model import calibrate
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

# A bounded policy comparison on the exact same opportunity set.
# It measures sensitivity to choice of objective, not realized historical skill.
data = json.loads((src.parents[1] / "trade_suggestions.json").read_text())
deals = {d["id"]: d for d in data["deals"]}
for label, criterion in [
    ("DCF", lambda side, gains: side["val_net"]),
    ("Win now", lambda side, gains: gains[0]),
    ("Seven years", lambda side, gains: sum(gains[:7])),
    ("Ten years", lambda side, gains: sum(gains)),
]:
    outcomes = []
    for team, profile in data["team_profiles"].items():
        choices = [(0.0, [0.0] * 10)]
        for key in data["by_team"].get(team, []):
            side = deals[key]["sides"][team]
            gains = [new - old for new, old in zip(side["after"], profile["before"])]
            choices.append((criterion(side, gains), gains))
        outcomes.append(max(choices, key=lambda pair: pair[0])[1])
    print(
        label,
        "mean title gains at 1/7/10 years",
        [round(mean(sum(g[:h]) for g in outcomes), 6) for h in (1, 7, 10)],
    )
