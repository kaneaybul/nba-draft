"""Five explicit seasons plus residual asset economics. All salary/production inputs in reporting $M."""

from collections import defaultdict
from functools import lru_cache
import json
import math
from pathlib import Path
from statistics import mean, pstdev, correlation
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from asset_history.dcf_pricing import DISCOUNT_RATE, REPORTING_CAP

YEAR = 2027
YEARS = range(5)
FLOOR = -1.65  # v22 replacement net
CAP = REPORTING_CAP / 1e6
# Production of five league-average players above replacement = one cap.
PER_NET = CAP / (-5 * FLOOR)


def forecast_errors(history):
    """One observation per player per December. Compare a dated projection
    to the same player's later impact estimate, including team changes."""
    actual, forecasts = {}, []
    for snapshots in history.values():
        for snap in snapshots:
            date = snap["date"]
            if date[5:7] != "12":
                continue
            year = int(date[:4])
            for a in snap["assets"]:
                if a["kind"] != "player":
                    continue
                det = a.get("details", {})
                rows = (det.get("aging_basis") or {}).get("annual", [])
                if not rows or det.get("healthy_current_total") is None:
                    continue
                actual[year, a["id"]] = float(det["healthy_current_total"])
                for r in rows:
                    h = int(r["season"]) - year - 1
                    if h > 0 and r.get("total") is not None:
                        forecasts.append((year + h, a["id"], h, int((r["age"] - h) // 5), r["total"]))
    pools = defaultdict(list)
    for y, pid, h, age, pred in forecasts:
        if (y, pid) in actual:
            err = actual[y, pid] - pred
            pools[h, age].append(err)
            pools[h, None].append(err)
    return {k: pstdev(v) for k, v in pools.items() if len(v) >= 30}


def retention_fit(history):
    """Estimate December return conditional on July free agency and June role."""
    observations = []
    norm = lambda name: "".join(c for c in name.lower() if c.isalnum())
    for snaps in history.values():
        months = {s["date"][:7]: s for s in snaps}
        for date, june in months.items():
            year = date[:4]
            if date[5:] != "06" or year + "-12" not in months or year + "-07" not in months:
                continue
            july = {
                norm(x["description"].split(", previously")[0])
                for x in months[year + "-07"]["moves"]
                if "became a free agent" in x.get("description", "")
            }
            dec = {a["id"] for a in months[year + "-12"]["assets"] if a["kind"] == "player"}
            for a in june["assets"]:
                if a["kind"] == "player" and norm(a["name"]) in july:
                    mpg = a["details"].get("healthy_forecast_conditional_MPG")
                    if mpg not in (None, ""):
                        observations.append((float(mpg), int(a["id"] in dec)))
    if not observations:
        raise ValueError("No dated free-agent observations")
    b, c = logistic(observations)
    return dict(n=len(observations), returned=sum(v for _, v in observations), slope=b, intercept=c)


def player_path(p, imp, det, errors, fit):
    rows = {int(r["season"]): r for r in det.get("annual_values") or []}
    aging = {int(r["season"]): r for r in (det.get("aging_basis") or {}).get("annual", [])}
    role = float(det.get("healthy_forecast_conditional_MPG") or p["mpg"])
    keep = 1 / (1 + math.exp(-fit["slope"] * role - fit["intercept"]))
    path = []
    # Replace only v22's explicit basketball production with its contribution
    # to the actual rotation. Preserve salary economics and residual capital.
    control_value = p["val"]
    explicit = 0.0
    pricing = det.get("dcf") or {}
    nba_weight = pricing.get("nba_weight", 1.0)
    end = p["control"]
    for h in YEARS:
        row = rows.get(YEAR + h, {})
        net = aging.get(YEAR + h, {}).get("total")
        if not h:
            net = p["net"]
        elif net is None:
            net = imp.get(f"projection_y{min(h+1,4)}")
            if net is None:
                net = path[-1][0]
        # Fifth column represents a fractional endpoint. Never extrapolate
        # its 500-minute minimum into a full-season workload.
        col = min(h + 1, 4)
        mpg = imp.get(f"projection_mpg_y{col}")
        mpg = p["mpg"] if mpg is None else mpg
        games = imp.get(f"projection_games_y{col}")
        avail = games / 82 if games is not None else 1.0
        if h == 0:
            if imp.get("minutes_play_probability") is not None:
                avail = imp["minutes_play_probability"]
            mpg = max(mpg, p["mpg"])
        survive = 1.0 if h < end else keep
        exposure = float(row.get("exposure", 1)) if not h else 1.0
        discount = exposure * nba_weight / (1 + DISCOUNT_RATE) ** h / 1e6
        control_value -= (1 - survive) * row.get("asset", 0) * discount
        explicit += survive * row.get("production", 0) * discount
        sigma = errors.get((h, int(p["age"] // 5)), errors.get((h, None), 0.0))
        path.append(
            (
                net,
                min(48.0, max(mpg, role) if h == 0 else mpg) * max(0.0, min(1.0, avail)) * survive,
                sigma,
            )
        )
    if end < 5:
        control_value -= (1 - keep) * nba_weight * pricing.get("tail_pv", 0) / 1e6
    p.update(path=path, keep=keep, controlled=control_value, residual=control_value - explicit)


def rotation(players, h):
    """Maximum production with each player's projected minutes partitioned
    by observed position shares. Current ceilings also allow the healthy projected role."""
    room = [48.0] * 5
    used = {p["id"]: 0.0 for p in players}
    # Share ceilings prevent a tiny position probability becoming a full role.
    ranked = sorted(players, key=lambda x: (-x["path"][h][0], x["id"]))
    for p in ranked:
        _, limit, _ = p["path"][h]
        for j, share in enumerate(p["shares"]):
            take = min(room[j], limit * share)
            room[j] -= take
            used[p["id"]] += take
    production = variance = 0.0
    for p in players:
        net, _, sigma = p["path"][h]
        minutes = used[p["id"]]
        production += minutes * (net - FLOOR) / 48
        variance += (minutes * sigma / 48) ** 2
    return production, variance, used, room


def roster(players):
    rows = [rotation(players, h) for h in YEARS]
    return [r[0] for r in rows], [r[1] for r in rows], rows[0][2]


def series_prob(gap, slope, home):
    """Exact best-of-seven, four games at the higher seed's home."""
    probs = [1.0]
    for venue in (1, 1, -1, -1, 1, -1, 1):
        q = 1 / (1 + math.exp(-slope * gap - home * venue))
        probs = [a * (1 - q) + b * q for a, b in zip(probs + [0.0], [0.0] + probs)]
    return sum(probs[4:])


def persistence(history, ratings):
    """Estimate predictable fraction of end-of-season cross-team dispersion.
    Center each December cohort independently to remove league trends."""
    samples = defaultdict(list)
    for team, snaps in history.items():
        for snap in snaps:
            if snap["date"][5:7] != "12":
                continue
            season = int(snap["date"][:4]) + 1
            for h in range(1, 5):
                actual = ratings.get(season + h, {}).get(team)
                if actual is None:
                    continue
                value = 0.0
                for a in snap["assets"]:
                    if a["kind"] == "player":
                        value += (
                            sum(
                                r["asset"]
                                for r in a["details"].get("annual_values", [])
                                if r["season"] == season + h
                            )
                            / 1e6
                            / PER_NET
                        )
                samples[season, h].append((value, actual))
    result = []
    # Pool the last two horizons. No five-year realized v22 cohort exists yet.
    for group in ((1,), (2,), (3, 4)):
        pairs = []
        for (_, h), rows in samples.items():
            if h in group and len(rows) == 30:
                center = mean(x for x, _ in rows)
                pairs.extend((x - center, y) for x, y in rows)
        if len(pairs) < 30:
            raise ValueError("Insufficient complete seasons for persistence calibration")
        result.append(max(0.0, correlation(*zip(*pairs))))
    return result


def calibrate(data):
    """Logistic playoff game win probability from completed prior seasons."""
    samples, spread, ratings = [], [], {}
    for path in sorted((data / "v2/team_schedules").glob("*.json")):
        if not path.stem.isdigit() or int(path.stem) >= YEAR:
            continue
        games = json.loads(path.read_text())
        margins = defaultdict(list)
        for g in games:
            if g["season_type"] == "Regular Season" and g["is_completed"]:
                m = g["home_score"] - g["away_score"]
                margins[g["home_team"]].append(m)
                margins[g["away_team"]].append(-m)
        rating = {t: mean(v) for t, v in margins.items()}
        if len(rating) != 30:
            continue
        ratings[int(path.stem)] = rating
        spread.append(pstdev(rating.values()))
        for g in games:
            if g["season_type"] == "Playoffs" and g["is_completed"]:
                samples.append(
                    (
                        rating[g["home_team"]] - rating[g["away_team"]],
                        float(g["home_score"] > g["away_score"]),
                    )
                )
    if not samples:
        raise ValueError("Historical playoff schedules missing")
    b, c = logistic(samples)
    return b, c, mean(spread), len(samples), ratings


def logistic(samples):
    b = c = 0.0
    for _ in range(8):
        xx = xy = yy = dx = dy = 0.0
        for x, y in samples:
            p = 1 / (1 + math.exp(-b * x - c))
            w = p * (1 - p)
            xx += w * x * x
            xy += w * x
            yy += w
            dx += (y - p) * x
            dy += y - p
        det = xx * yy - xy * xy
        b += (dx * yy - dy * xy) / det
        c += (dy * xx - dx * xy) / det
    return b, c


def bracket(field, series):
    """Seed-ordered lists of (team, rating) per conference."""

    def meet(a, b):
        out = defaultdict(float)
        for (i, x), u in a.items():
            for (j, y), v in b.items():
                q = series(x - y) if x >= y else 1 - series(y - x)
                out[i, x] += u * v * q
                out[j, y] += u * v * (1 - q)
        return out

    nodes = [{conf[i]: 1.0} for conf in field for i in (0, 7, 3, 4, 1, 6, 2, 5)]
    while len(nodes) > 1:
        nodes = [meet(a, b) for a, b in zip(nodes[::2], nodes[1::2])]
    return {t: p for (t, _), p in nodes[0].items()}


class League:
    """Precompute annual odds against representative seeded fields.
    Normalize the changed team's integrated weights jointly with its rivals."""

    def __init__(self, profiles, data, history):

        self.teams = profiles
        b, c, spread, n, ratings = calibrate(data)
        corr = persistence(history, ratings)
        self.scale = []
        self.calibration = dict(playoff_games=n, slope=b, home=c, spread=spread, persistence=corr)

        self.base = {}
        self.baseline_minutes = {}
        for t, p in profiles.items():
            m, v, self.baseline_minutes[t] = roster(p["players"])
            p["offset"] = p["net_rating"] - m[0]
            m[0] = p["net_rating"]
            self.base[t] = m, v
        self.curves, self.center, self.noise = [], [], []

        @lru_cache(None)
        def series(gap):
            return series_prob(gap, b, c)

        for h in YEARS:
            vals = [m[h] for m, v in self.base.values()]
            center = mean(vals)
            self.center.append(center)
            # Unexplained cross-team spread after known roster differences
            # and individual forecast errors. No simulated transactions.
            scale = 1.0 if not h else corr[min(h - 1, 2)] * spread / (pstdev(vals) or spread)
            self.scale.append(scale)
            self.noise.append(
                max(
                    0.0,
                    spread**2 - (scale * pstdev(vals)) ** 2 - mean(v[h] for m, v in self.base.values()),
                )
            )
            # Use order statistics of this year's field, rescaled to historical
            # end-of-season dispersion. Average over all 15 displaced seeds.
            ordered = sorted(vals, reverse=True)
            ranks = [
                round((mean(ordered[i : i + 2]) - center) * spread / (pstdev(vals) or 1), 2)
                for i in range(0, len(vals), 2)
            ]
            field = list(enumerate(ranks))
            curve = []
            for x in range(-24, 25):
                odds = []
                for drop in range(15):
                    conf = field[:drop] + field[drop + 1 :] + [(-1, x)]
                    conf.sort(key=lambda z: -z[1])
                    odds.append(bracket([conf, [(i + 15, r) for i, r in field]], series).get(-1, 0.0))
                # Avoid rewarding a worse seed solely for a softer bracket.
                curve.append(max(curve[-1] if curve else 0.0, mean(odds)))
            self.curves.append(curve)
        self.weights = {t: self.weight(m, v) for t, (m, v) in self.base.items()}
        self.sums = [sum(col) for col in zip(*self.weights.values())]
        self.before = self.odds({})

        # Reprice a standardized +1 net-rating change at the same league
        # conversion rate in each season. No discretionary multiplier.
        slopes = []
        for t, (m, v) in self.base.items():
            hi = self.odds({t: self.weight([x + 0.5 for x in m], v)}, [t])[t]
            lo = self.odds({t: self.weight([x - 0.5 for x in m], v)}, [t])[t]
            slopes.append([x - y for x, y in zip(hi, lo)])
        self.marginal = [mean(col) for col in zip(*slopes)]
        self.calibration["title_gain_per_net"] = self.marginal
        # A contender could spend the same capital adding production elsewhere.
        # Price at its local marginal return whenever it exceeds the league rate.
        self.rate = {
            t: [max(a, b) for a, b in zip(row, self.marginal)] for t, row in zip(self.teams, slopes)
        }

    def weight(self, m, v):
        return [
            gaussian_curve(
                self.curves[h],
                24 + (m[h] - self.center[h]) * self.scale[h],
                math.sqrt(self.noise[h] + v[h]),
            )
            for h in YEARS
        ]

    def odds(self, changed, only=None):
        sums = self.sums.copy()
        for t, w in changed.items():
            for h in YEARS:
                sums[h] += w[h] - self.weights[t][h]
        return {
            t: [a / b for a, b in zip(changed.get(t, self.weights[t]), sums)]
            for t in (self.teams if only is None else only)
        }

    def favorite(self, t, changed, h):
        order = [(changed.get(u, self.weights[u])[h], u) for u in self.teams]
        return t in [u for _, u in sorted(order, reverse=True)[:3]]


def gaussian_curve(curve, mu, sd):
    # A piecewise-linear curve is a sum of weighted unit ramps.
    # E[(X-k)+] = (mu-k) Phi(z) + sd phi(z). Constant outside the grid.
    if sd <= 1e-9:
        x = min(len(curve) - 1, max(0.0, mu))
        i = min(len(curve) - 2, int(x))
        return curve[i] + (x - i) * (curve[i + 1] - curve[i])

    def positive(k):
        d = mu - k
        z = d / sd
        return d * 0.5 * math.erfc(-z / math.sqrt(2)) + sd * math.exp(-0.5 * z * z) / math.sqrt(
            2 * math.pi
        )

    last = positive(0)
    result = curve[0]
    for k in range(1, len(curve)):
        value = positive(k)
        result += (curve[k] - curve[k - 1]) * (last - value)
        last = value
    return max(0.0, min(1.0, result))
