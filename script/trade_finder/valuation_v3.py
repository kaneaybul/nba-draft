"""Experimental shared player scenarios and roster title valuations.

Nothing here writes a production feed. Players are keyed by stable ID; use
the same draws when comparing holding and trading. Years 6–8 are scenarios,
not validated forecasts. Expected titles is the sum of marginal title odds.
"""
from collections import defaultdict
import hashlib
import json
from pathlib import Path

import numpy as np

from . import build_trade_suggestions as b
from .rotation_v3 import optimize_rotation
from .title_model import League

HORIZON = 8
START = 2027
FLOOR = -1.65


def december_residuals(history):
    """Paired v22 reconstructed impact errors; no survivor imputation."""
    snapshots = {}
    for team in history.values():
        for s in team:
            date = s["date"]
            if date[5:7] != "12":
                continue
            rows = snapshots.setdefault(date, {})
            for a in s["assets"]:
                d = a.get("details") or {}
                if a["kind"] != "player" or d.get("healthy_current_total") is None:
                    continue
                key = a["id"]
                obs = (float(d["healthy_current_total"]),
                       {int(r["season"]): float(r["total"])
                        for r in (d.get("aging_basis") or {}).get("annual", [])
                        if r.get("total") is not None})
                if key not in rows:
                    rows[key] = obs
                elif rows[key] != obs:
                    rows[key] = None
    dated = {int(d[:4]): rows for d, rows in sorted(snapshots.items())}
    bank = defaultdict(list)
    for y, rows in dated.items():
        for h in range(1, 5):
            actual = dated.get(y + h, {})
            for pid, row in rows.items():
                season = y + h + 1
                if row is not None and actual.get(pid) is not None and season in row[1]:
                    bank[h].append(actual[pid][0] - row[1][season])
    if any(len(bank[h]) < 30 for h in range(1, 5)):
        raise ValueError("Insufficient paired December impact observations")
    return {h: centered(x) for h, x in bank.items()}


def centered(values):
    a = np.array(values, dtype=float)
    return np.sort(a - np.median(a))


def observed_role_variation(data):
    """Historical year-to-year GP/MPG variation, not a forecast-error test."""
    pools = defaultdict(list)
    retention, drift = defaultdict(list), defaultdict(list)
    prev = {}
    for year in range(2017, START):
        file = data / "v2" / "impact_players" / f"{year}.json"
        if not file.exists():
            prev = {}
            continue
        rows = json.loads(file.read_text())
        now = {r["nba_id"]: r for r in rows if r.get("games", 0) and r.get("Minutes", 0)}
        for pid in now.keys() & prev.keys():
            old, new = prev[pid], now[pid]
            if old["team"] and new["team"]:
                retention["matched"].append(old["team"] == new["team"])
            age = int((old.get("age") or 25) // 5)
            old_mpg = old["Minutes"] / old["games"]
            new_mpg = new["Minutes"] / new["games"]
            role = int(old_mpg // 10)
            shifts = (new["games"] - old["games"], new_mpg - old_mpg)
            for key in (role, None):
                pools[key].append(shifts)
            if old.get("total") is not None and new.get("total") is not None:
                drift[age].append(new["total"] - old["total"])
        prev = now
    if not pools[None]:
        raise ValueError("Missing completed-season workload history")
    changes = {}
    for key, values in pools.items():
        a = np.asarray(values)
        changes[key] = (centered(a[:, 0]), centered(a[:, 1]))
    return changes, {k: float(np.median(a)) for k, a in drift.items() if len(a) >= 30}, float(
        np.mean(retention["matched"])) if retention["matched"] else 1.


def quantile(sorted_bank, u):
    n = len(sorted_bank)
    ix = u * (n - 1)
    return np.interp(ix, np.arange(n), sorted_bank)


def draw_rng(pid, seed):
    key = hashlib.sha256(f"{seed}:{pid}".encode()).digest()[:8]
    return np.random.default_rng(int.from_bytes(key, "big"))


def nominal_path(player, source, drift, matched_retention):
    """Preserve the first five projected ratings and expected workloads.

    The final three years extend the fifth-year workload, with empirical
    conditional incumbent turnover and median age drift as explicit assumptions.
    """
    p = dict(player)
    p["path"] = list(player["path"])
    roles = []
    for h, (_, allocated, _) in enumerate(player["path"]):
        col = min(h + 1, 4)
        role = source.get(f"projection_mpg_y{col}")
        if role is None:
            role = max(allocated, player["mpg"], 1)
        role = min(48., max(float(role), allocated, 1.))
        if h == 0:
            role = min(48., max(role, player["mpg"]))
        roles.append(role)
    for h in range(5, HORIZON):
        impact, workload, sigma = p["path"][-1]
        turnover = player["keep"] if h == 5 and player["control"] >= 5 else matched_retention
        impact += drift.get(int((player["age"] + h - 1) // 5), 0.)
        p["path"].append((impact, workload * turnover, sigma))
        roles.append(roles[-1])
    p["roles"] = roles
    return p


def player_draws(p, impact_bank, role_bank, seed, draws):
    """Joint scenarios use persistent player quantiles, stable across teams.

    Workload spreads come from historical transitions of continuing players.
    Their scale is not a calibrated multi-year GP or MPG error forecast.
    """
    rng = draw_rng(p["id"], seed)
    impact_u, gp_u, mpg_u = rng.random((3, draws))
    ratings = np.empty((HORIZON, draws))
    minutes = np.empty_like(ratings)
    for h, (rating, workload, _) in enumerate(p["path"]):
        if h == 0:
            ratings[h], minutes[h] = rating, workload
            continue
        mpg = p["roles"][h]
        games = 82 * workload / mpg
        keep = 1.0 if h < p["control"] else p["keep"]
        gp_spread, mpg_spread = role_bank.get(int(mpg // 10), role_bank[None])
        ratings[h] = rating + quantile(impact_bank[min(h, 4)], impact_u)
        sim_gp = np.clip(games + quantile(gp_spread, gp_u) * keep, 0, 82)
        sim_mpg = np.clip(mpg + quantile(mpg_spread, mpg_u), 0, 48)
        sim = sim_gp * sim_mpg / 82
        # Recenter and reproject onto [0,48] so the comparisons don't silently
        # change the published mean workload just by introducing uncertainty.
        if workload == 0 or workload == 48:
            minutes[h] = workload
        else:
            lo, hi = -48., 48.
            for _ in range(28):
                offset = (lo + hi) / 2
                if np.clip(sim + offset, 0, 48).mean() < workload:
                    lo = offset
                else:
                    hi = offset
            minutes[h] = np.clip(sim + (lo + hi) / 2, 0, 48)
    return ratings, minutes


class Valuation:
    def __init__(self, data, *, seed=20261217, draws=32, min_share=0.05):
        self.data = Path(data)
        self.seed, self.draws, self.min_share = seed, draws, min_share
        b.DATA_DIR = self.data
        self.inputs = b.load_inputs()
        self.teams = b.build_team_profiles(self.inputs)
        self.league = League(self.teams, self.data, self.inputs["history"])
        self.impact_bank = december_residuals(self.inputs["history"])
        self.role_bank, self.drift, self.retention = observed_role_variation(self.data)
        self.rosters = {t: [nominal_path(p, self.inputs["impact_by_id"].get(p["nba_id"], {}),
                                         self.drift, self.retention)
                            for p in team["players"]] for t, team in self.teams.items()}
        self.players = {p["id"]: p for roster in self.rosters.values() for p in roster}
        self.scenarios = {pid: player_draws(p, self.impact_bank, self.role_bank, seed, draws)
                          for pid, p in self.players.items()}
        self.mean_ratings = {t: self.ratings(roster)[:, 0] for t, roster in self.rosters.items()}
        self.current_offset = {t: self.teams[t]["net_rating"] - ratings[0]
                               for t, ratings in self.mean_ratings.items()}
        for t, m in self.mean_ratings.items():
            m[0] += self.current_offset[t]
        self.centers = np.mean(list(self.mean_ratings.values()), axis=0)
        self.rival_uniforms = np.random.default_rng(seed).standard_normal((len(self.teams), HORIZON, draws))
        self.noise = dict(zip(self.teams, self.rival_uniforms))
        self.base_sample_weights = {t: self.roster_weights(t, roster, sampled=True)
                                    for t, roster in self.rosters.items()}
        self.base_mean_weights = {t: self.roster_weights(t, roster, sampled=False)
                                  for t, roster in self.rosters.items()}
        self.sample_den = sum(self.base_sample_weights.values())
        self.mean_den = sum(self.base_mean_weights.values())
        self.base_conditional_probs = self.conditional_probabilities({}, self.teams, sampled=True)
        self.base_odds = {t: x.mean(axis=1) for t, x in self.base_conditional_probs.items()}
        self.base_mean_odds = self.odds({}, self.teams, sampled=False)

    def ratings(self, roster, sampled=False):
        rows = np.empty((HORIZON, self.draws if sampled else 1))
        for h in range(HORIZON):
            if not sampled or h == 0:
                rows[h] = optimize_rotation(roster, h, min_share=self.min_share)[0]
                continue
            for s in range(self.draws):
                impact = {p["id"]: self.scenarios[p["id"]][0][h, s] for p in roster}
                caps = {p["id"]: self.scenarios[p["id"]][1][h, s] for p in roster}
                rows[h, s] = optimize_rotation(roster, h, minute_caps=caps, impact=impact,
                                                min_share=self.min_share)[0]
        return rows

    def roster_weights(self, team, roster, sampled=False):
        raw = self.ratings(roster, sampled)
        raw[0] += self.current_offset[team]
        weights = np.empty_like(raw)
        for h in range(HORIZON):
            fit_h = min(h, 4)
            # Apply the existing bracket conversion out to eight years only
            # as a tail scenario. Softening late certainty is not a new fit.
            scale = self.league.scale[fit_h] * (self.retention ** max(0, h - 4))
            axis = 24 + (raw[h] - self.centers[h]) * scale
            if sampled:
                axis += self.noise[team][h] * np.sqrt(self.league.noise[fit_h])
            else:
                # The scouting matrix is fast. Its point estimate ranks leads,
                # not full deals; finalists use common roster scenarios.
                pass
            weights[h] = np.interp(axis, np.arange(49), self.league.curves[fit_h])
        return weights

    def conditional_probabilities(self, changed_weights, teams, sampled=False):
        base = self.base_sample_weights if sampled else self.base_mean_weights
        den = (self.sample_den if sampled else self.mean_den).copy()
        for t, weights in changed_weights.items():
            den += weights - base[t]
        return {t: np.divide(changed_weights.get(t, base[t]), den,
                             out=np.zeros_like(den), where=den > 0)
                for t in teams}

    def odds(self, changed_weights, teams, sampled=False):
        return {t: a.mean(axis=1) for t, a in
                self.conditional_probabilities(changed_weights, teams, sampled).items()}

    def project_trade(self, legs):
        changed = {}
        for t, (outgoing, incoming) in legs.items():
            old = self.rosters[t]
            if len(set(outgoing)) != len(outgoing) or not set(outgoing) <= {p["id"] for p in old}:
                raise ValueError(f"{t}: outgoing player not owned or repeated")
            changed[t] = [p for p in old if p["id"] not in outgoing] + [self.players[i] for i in incoming]
        cond = self.conditional_probabilities(
            {t: self.roster_weights(t, roster, True) for t, roster in changed.items()},
            changed, sampled=True)
        out = {}
        for t, after in cond.items():
            before = self.base_conditional_probs[t]
            result = self.summary(self.base_odds[t], after.mean(axis=1))
            for n in (5, 8):
                a = 1 - np.prod(1-after[:n], axis=0)
                z = 1 - np.prod(1-before[:n], axis=0)
                result[f"title_at_least_one_delta_{n}_conditional"] = float((a-z).mean())
                deltas = (after[:n]-before[:n]).sum(axis=0)
                result[f"paired_title_delta_{n}_p10_p90"] = np.quantile(deltas,[.1,.9]).tolist()
            healthy_allocations = []
            for roster in (self.rosters[t], changed[t]):
                ratings, mins, unfilled = optimize_rotation(
                    roster, minute_caps={p["id"]: p["roles"][0] for p in roster},
                    min_share=self.min_share)
                healthy_allocations.append(dict(above_replacement=ratings,
                    minutes={p["name"]: round(mins[p["id"]],2) for p in roster if mins[p["id"]] > 0},
                    unfilled=unfilled))
            result["all_available_rotation_before_after"] = healthy_allocations
            out[t] = result
        return out

    @staticmethod
    def summary(before, after):
        d = after - before
        return dict(before=before.tolist(), after=after.tolist(), annual_delta=d.tolist(),
                    expected_titles_delta_5=float(sum(d[:5])),
                    expected_titles_delta_8=float(sum(d)),
                    tail_titles_delta_6_to_8=float(sum(d[5:])))

    def asset_matrix(self):
        """Basketball-only marginal title impact; no claim of legal acquisition."""
        result = {}
        for t, roster in self.rosters.items():
            owned = {p["id"] for p in roster}
            cells = {}
            for pid, p in self.players.items():
                keep = pid in owned
                new = [q for q in roster if q["id"] != pid] if keep else roster + [p]
                odds = self.odds({t: self.roster_weights(t, new)}, [t])[t]
                delta = (self.base_mean_odds[t] - odds) if keep else (odds - self.base_mean_odds[t])
                cells[pid] = dict(marginal_titles_5=float(sum(delta[:5])),
                                  marginal_titles_8=float(sum(delta)),
                                  is_owned=keep, salary_m=p["sal27"],
                                  published_dcf_m=p["val"])
            result[t] = cells
        return result
