"""Ten annual title shares. All salary/production inputs in reporting $M."""

from collections import defaultdict
from functools import lru_cache
import json
import math
from pathlib import Path
from statistics import mean, pstdev, correlation
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from asset_history.dcf_pricing import DISCOUNT_RATE, REPORTING_CAP, aging_multiplier, retention_decay

YEAR = 2027
YEARS = range(10)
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


def player_path(p, imp, det, errors):
    rows = {int(r["season"]): r for r in det.get("annual_values") or []}
    aging = {int(r["season"]): r for r in (det.get("aging_basis") or {}).get("annual", [])}
    path = []
    age = int(p["age"] // 5)
    for h in range(5):
        row = rows.get(YEAR + h, {})
        net = aging.get(YEAR + h, {}).get("total")
        if h == 0 or net is None:
            net = p["net"] if not h else imp.get(f"projection_y{h+1}")
        if net is None:
            net = path[-1][0]
        mpg = imp.get(f"projection_mpg_y{h+1}")
        mpg = p["mpg"] if mpg is None else mpg
        games = imp.get(f"projection_games_y{min(h+1,4)}")
        avail = min(1.0, games / 82) if games is not None else 1.0
        if h == 0:
            avail = (
                imp.get("minutes_play_probability")
                if imp.get("minutes_play_probability") is not None
                else avail
            )
            mpg = max(mpg, p["mpg"])
        # v22's asset minus production already includes K_PAYROLL, exactly once.
        adjustment = (row.get("asset", 0) - row.get("production", 0)) / 1e6
        sigma = errors.get((h, age), errors.get((h, None), 0.0))
        path.append((net, min(48.0, mpg) * max(0.0, min(1.0, avail)), adjustment, sigma))
    p["path"] = path
    # Allocate only the already-discounted v22 continuation stock to years 6+.
    # Preserve its PV, including the part falling after the ten-year cutoff.
    dcf = det.get("dcf") or {}
    tail = (dcf.get("tail_pv") or 0.0) / 1e6
    last = rows.get(YEAR + 4, {}).get("production", 0.0)
    weights, w = [], 1.0
    for h in range(5, 19):
        a = (dcf.get("age") or p["age"]) + h - 1
        w *= aging_multiplier(a) * retention_decay(a, last >= 30e6) if a <= 40 else 0.0
        weights.append(w)
    pv = sum(x / (1 + DISCOUNT_RATE) ** (5 + i) for i, x in enumerate(weights))
    p["tail"] = [tail * x / (pv or 1.0) for x in weights[:5]]


def rotation(players, h):
    """Max-cost fractional assignment. Process highest impact first and
    reroute previous allocations along augmenting paths without losing minutes.
    Vacancies are filled at replacement. No skill or position bonuses."""
    slots = [[] for _ in range(5)]
    room = [48.0] * 5
    used = {}
    production = variance = 0.0
    for p in sorted(players, key=lambda x: (-x["path"][h][0], x["id"])):
        net, limit, _, sigma = p["path"][h]
        if net <= FLOOR:
            break
        left = limit
        while left > 1e-8:
            link = {j: None for j in p["eligible"]}
            queue = list(link)
            for j in queue:
                if room[j] > 1e-8:
                    break
                for entry in slots[j]:
                    if entry[1] > 1e-8:
                        for k in entry[0]["eligible"]:
                            if k not in link:
                                link[k] = (j, entry)
                                queue.append(k)
            else:
                break
            step = min(left, room[j])
            end = j
            while link[j]:
                j, entry = link[j]
                step = min(step, entry[1])
            room[end] -= step
            j = end
            while link[j]:
                prev, entry = link[j]
                entry[1] -= step
                slots[j].append([entry[0], step])
                j = prev
            slots[j].append([p, step])
            left -= step
        used[p["id"]] = limit - left
        production += (limit - left) * (net - FLOOR) / 48
        variance += ((limit - left) * sigma / 48) ** 2
    return production, variance, used, room


def roster(players):
    means, variances = [], []
    for h in range(5):
        prod, var, minutes, _ = rotation(players, h)
        if not h:
            now = minutes
        # Current payroll is already committed. Future redeployment represented
        # only by the surplus/liability flow, never the full asset PV.
        adj = sum(p["path"][h][2] for p in players) if h else 0.0
        means.append(prod + adj / PER_NET)
        variances.append(var)
    for h in range(5):
        means.append(sum(p["tail"][h] for p in players) / PER_NET)
        variances.append(variances[4])
    return means, variances, now


@lru_cache(None)
def pick_path(year):
    # Hold path: an equivalent annual flow over four rookie seasons plus
    # declining years of control. Discount only to recover the original PV.
    start = year - YEAR + 1
    weights = [0.0] * start + [1.0] * 4
    for age in range(23, 41):
        weights.append(weights[-1] * aging_multiplier(age) * retention_decay(age, False))
    pv = sum(w / (1 + DISCOUNT_RATE) ** i for i, w in enumerate(weights))
    return [weights[i] / pv / PER_NET for i in YEARS]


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
                    elif a["kind"] == "pick" and 0 <= a["draft_year"] - season <= 6:
                        value += a["value"] / 1e6 * pick_path(YEAR + a["draft_year"] - season)[h]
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
    return b, c, mean(spread), len(samples), ratings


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
        from statistics import NormalDist

        self.teams = profiles
        b, c, spread, n, ratings = calibrate(data)
        corr = persistence(history, ratings)
        self.scale = []
        self.calibration = dict(playoff_games=n, slope=b, home=c, spread=spread, persistence=corr)
        self.nodes = [NormalDist().inv_cdf((i + 0.5) / 15) for i in range(15)]
        self.base = {}
        self.pick_holders = defaultdict(list)
        for t, p in profiles.items():
            m, v, _ = roster(p["players"])
            p["offset"] = p["net_rating"] - m[0]
            m[0] = p["net_rating"]
            for k in p["inventory"]:
                self.pick_holders[k["origin"]].append((t, k))
                for h, x in enumerate(pick_path(k["year"])):
                    m[h] += k["val"] * x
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

    def weight(self, m, v):
        out = []
        for h, curve in enumerate(self.curves):
            x = 24 + (m[h] - self.center[h]) * self.scale[h]
            sd = math.sqrt(max(0.0, self.noise[h] + v[h]))
            total = 0.0
            for z in self.nodes:
                y = x + z * sd
                if y < 0:
                    y = 0.0
                elif y >= 48:
                    y = 47.999999
                i = int(y)
                total += curve[i] + (curve[i + 1] - curve[i]) * (y - i)
            out.append(total / len(self.nodes))
        return out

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
