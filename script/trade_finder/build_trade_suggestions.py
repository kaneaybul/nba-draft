#!/usr/bin/env python3
"""Fast Coincidence-of-Wants NBA trade suggestion engine (v2).

Reads already-published asset valuations, cap_tracker.json, pick_assets.json,
impact_players, and team_projections, and generates CBA-legal 2-team and 3-team
trades across four archetypes (Buyer/Seller, Cap/Tax Relief, 3-Team, Challenge
Swap) in ~5 seconds into frontend/public/data/trade_suggestions.json.
"""
from __future__ import annotations

import gzip
import json
import math
import re
import time
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = ROOT / "frontend" / "public" / "data"
OUTPUT_PATH = DATA_DIR / "trade_suggestions.json"

SKILLS = ["PASS", "SHOOT", "RIM", "FTD", "OREB", "DREB", "RIMPRO", "SWITCH", "DPM"]
SKILL_LABELS = {
    "PASS": "Playmaking",
    "SHOOT": "Shooting",
    "RIM": "Rim Finishing",
    "FTD": "Foul Drawing",
    "OREB": "Off. Rebounding",
    "DREB": "Def. Rebounding",
    "RIMPRO": "Rim Protection",
    "SWITCH": "Perimeter Defense",
    "DPM": "Def. Playmaking",
}
POSITIONS = ["PG", "SG", "SF", "PF", "C"]
POS_KEYS = {"PG": "pg_share", "SG": "sg_share", "SF": "sf_share", "PF": "pf_share", "C": "c_share"}

# Notable active 2026-27 Traded Player Exceptions (still subject to hard caps).
CURATED_TPES = {
    "CLE": [("Strus TPE", 16.7), ("Ball TPE", 10.0)],
    "NOP": [("Murphy/MPJ TPE", 11.5)],
}


def norm_name(s: str) -> str:
    return "".join(ch for ch in (s or "").lower() if ch.isalnum())


def format_pick_label(year: int, origin: str, rnd: int, prob: float, raw_label: str = "", asset_type: str = "", protection: str = "") -> str:
    rnd_str = "1st" if rnd == 1 else "2nd"
    base = f"{year} {origin} {rnd_str}"
    if prob >= 0.995 and not protection and asset_type != "pick_swap":
        return base
    low = (raw_label or "").lower()
    prot = (protection or "").strip()
    if prot:
        return f"{base} ({prot} prot.)"
    m_top = re.search(r"top[- ](\d+)", low)
    if m_top:
        return f"{base} (top-{m_top.group(1)} prot.)"
    if "least favorable" in low:
        return f"{base} (least fav. pool)"
    if "most favorable" in low or "more favorable" in low:
        return f"{base} (most fav. swap)"
    if asset_type == "pick_swap" or "swap" in low:
        return f"{base} (swap)"
    if "if " in low or prob < 0.995:
        if prob >= 0.65:
            return f"{base} (protected/swap · {int(round(prob * 100))}%)"
        return f"{base} (swap/prot. · {int(round(prob * 100))}%)"
    return base


def load_inputs():
    cap_data = json.loads((DATA_DIR / "cap_tracker.json").read_text())
    season_row = next(s for s in cap_data["seasons"] if s.get("year") == 2027)
    thresholds = {
        "cap": float(season_row["salary_cap"]),
        "tax": float(season_row["tax_level"]),
        "apron1": float(season_row["first_apron"]),
        "apron2": float(season_row["second_apron"]),
    }

    hard_caps = {}
    for hc in cap_data.get("hard_caps", []):
        if hc.get("year") == 2027 and hc.get("team") and hc.get("hard_cap_amount"):
            hard_caps[hc["team"]] = float(hc["hard_cap_amount"])

    # Unused 2026-27 exceptions that can absorb trades under the 2023 CBA
    team_exceptions = defaultdict(list)
    for ex in cap_data.get("exceptions", []):
        if ex.get("year") != 2027 or not ex.get("team") or not ex.get("amount"):
            continue
        nm = str(ex.get("name") or "")
        if any(k in nm for k in ("Non-Taxpayer MLE", "Room Exception", "Bi-Annual", "Trade")):
            team_exceptions[ex["team"]].append((nm, round(float(ex["amount"]) / 1e6, 2)))
    for t, tpes in CURATED_TPES.items():
        team_exceptions[t].extend(tpes)

    team_cap = {}
    for ts in cap_data.get("team_seasons", []):
        if ts.get("year") == 2027 and ts.get("team"):
            t = ts["team"]
            team_cap[t] = {
                "active_salary": float(ts.get("active_salary") or ts.get("salary_on_books") or 0.0),
                "tax_room": float(ts.get("tax_room_renounced") or ts.get("tax_room") or 0.0),
                "apron1_room": float(ts.get("first_apron_room_renounced") or ts.get("first_apron_room") or 0.0),
                "apron2_room": float(ts.get("second_apron_room_renounced") or ts.get("second_apron_room") or 0.0),
                "hard_cap": hard_caps.get(t),
                "exceptions": sorted(team_exceptions.get(t, []), key=lambda x: -x[1]),
            }

    contracts_by_id = {}
    contracts_by_name = {}
    for r in cap_data.get("contracts", []):
        if r.get("row_type") != "player":
            continue
        t = r.get("team")
        cells = {c.get("year"): c for c in r.get("cells", [])}
        c27 = cells.get(2027) or {}
        c28 = cells.get(2028) or {}
        c29 = cells.get(2029) or {}
        s27 = float(c27.get("cap_amount") or c27.get("amount") or 0.0)
        s28 = float(c28.get("cap_amount") or c28.get("amount") or 0.0)
        s29 = float(c29.get("cap_amount") or c29.get("amount") or 0.0)
        k28 = c28.get("kind") or ("free_agent" if s28 == 0 else "guaranteed")
        k29 = c29.get("kind") or ("free_agent" if s29 == 0 else "guaranteed")
        info = {
            "sal27": s27,
            "sal28": s28,
            "sal29": s29,
            "kind28": k28,
            "kind29": k29,
            "expiring": s28 == 0 or k28 in ("team_option", "non_guaranteed", "cap_hold", "empty"),
            "guaranteed28": s28 if k28 in ("guaranteed", "player_option") else 0.0,
            "is_two_way": bool(r.get("is_two_way")),
        }
        if r.get("nba_id") is not None:
            contracts_by_id[(t, int(r["nba_id"]))] = info
        contracts_by_name[(t, norm_name(r.get("player_name", "")))] = info

    impact_rows = json.loads((DATA_DIR / "v2" / "impact_players" / "2027.json").read_text())
    impact_by_id = {}
    impact_by_name = {}
    for r in impact_rows:
        if r.get("nba_id") is not None:
            impact_by_id[int(r["nba_id"])] = r
        impact_by_name[norm_name(r.get("player_name", ""))] = r

    tp_rows = json.loads((DATA_DIR / "v2" / "team_projections" / "2027.json").read_text())
    team_proj = {r["team"]: r for r in tp_rows if r.get("scenario_id") == "base"}

    # Human-readable pick descriptions from pick_assets.json
    pick_meta = {}
    pa_path = DATA_DIR / "pick_assets.json"
    if pa_path.exists():
        for row in json.loads(pa_path.read_text()):
            key = (row.get("team"), row.get("draft_year"), row.get("round"), row.get("origin_team"))
            pick_meta.setdefault(key, row)
            # Also fallback by (team, year, round)
            key2 = (row.get("team"), row.get("draft_year"), row.get("round"))
            pick_meta.setdefault(key2, row)

    v21_teams = {}
    release_path = DATA_DIR / "asset_history_release.json"
    ah_ver = json.loads(release_path.read_text()).get("asset_history_version", "v22") if release_path.exists() else "v22"
    as_of_date = ""
    raw_snaps_by_team = {}
    for path in sorted((DATA_DIR / "asset_history" / ah_ver / "teams").glob("*.json.gz")):
        with gzip.open(path, "rt") as f:
            d = json.load(f)
        raw_snaps_by_team[d["team"]] = d["snapshots"]
        snap = d["snapshots"][-1]
        v21_teams[d["team"]] = snap
        as_of_date = max(as_of_date, snap.get("date", ""))

    # Real NBA CBA 1-year re-acquisition restriction: track teams each player was on within 12 months
    reacq_cutoff = f"{int(as_of_date[:4]) - 1}{as_of_date[4:]}" if len(as_of_date) >= 10 else "2025-12-15"
    seen_teams_12m = defaultdict(set)
    for tm, snaps in raw_snaps_by_team.items():
        for sn in snaps:
            if sn.get("date", "") < reacq_cutoff:
                continue
            for a in sn.get("assets", []):
                if a.get("kind") == "player":
                    seen_teams_12m[a["id"]].add(tm)

    return {
        "as_of": as_of_date,
        "thresholds": thresholds,
        "team_cap": team_cap,
        "contracts_by_id": contracts_by_id,
        "contracts_by_name": contracts_by_name,
        "impact_by_id": impact_by_id,
        "impact_by_name": impact_by_name,
        "team_proj": team_proj,
        "pick_meta": pick_meta,
        "v21_teams": v21_teams,
        "seen_teams_12m": dict(seen_teams_12m),
    }


def allocate_roster_minutes(players: list[dict]) -> dict[str, float]:
    """Fast 240-mpg positional allocator (48 mpg per position) for post-trade role projection."""
    if not players:
        return {}
    # Squared quality weighting keeps starters at 30-35 mpg and prevents 13th-15th men from stealing starter minutes
    weights = {pos: {} for pos in POSITIONS}
    for p in players:
        if p["mpg"] < 6.0 and p["net"] < -1.0:
            continue
        q = max(2.0, p["mpg"] * 0.85 + max(-2.5, p["net"]) * 3.0)
        q2 = q * q
        for pos in POSITIONS:
            sh = p["pos_shares"][pos]
            if sh > 0.03:
                weights[pos][p["id"]] = sh * q2

    alloc = defaultdict(float)
    for pos in POSITIONS:
        tot_w = sum(weights[pos].values())
        if tot_w <= 1e-6:
            continue
        for pid, w in weights[pos].items():
            alloc[pid] += 48.0 * (w / tot_w)

    out = {}
    for p in players:
        raw = alloc.get(p["id"], 0.0)
        # Respect strict positional crowding: if a position is logjammed (raw < p["mpg"]),
        # don't let old mpg bypass the 48-mpg ceiling!
        if raw < p["mpg"]:
            blended = 0.85 * raw + 0.15 * p["mpg"]
        else:
            blended = 0.65 * raw + 0.35 * p["mpg"]
        out[p["id"]] = round(max(4.0, min(36.5, blended)), 1)
    return out


def roster_skill_profile(players: list[dict], mpg_map: dict[str, float]) -> dict[str, float]:
    """Compute minutes-weighted team skill z-score across the 9 skills."""
    tot_m = sum(mpg_map.get(p["id"], p["mpg"]) for p in players) or 1.0
    out = {}
    for sk in SKILLS:
        out[sk] = sum(p["skill_z"][sk] * mpg_map.get(p["id"], p["mpg"]) for p in players) / tot_m
    return out


def deficit_cost(skill_map: dict[str, float]) -> float:
    """Deficit-only concave penalty: moving 98th->80th costs 0; fixing a bottom-10 hole pays big."""
    cost = 0.0
    for sk in SKILLS:
        z = skill_map[sk]
        if z < 0.0:
            cost += (-z) ** 1.45
    return cost


WINDOW_HORIZON = 5  # Active window seasons t=0..4 (2027..2031); Years 5-9+ captured by V_future(K_future)
WINDOW_DISCOUNT = 1.0 / 1.08  # Matches v22 8% DCF discount rate
CONTINUATION_DISCOUNT = WINDOW_DISCOUNT ** WINDOW_HORIZON  # ~0.6806
PICK_RAMP = (0.35, 0.70, 0.92, 1.00, 1.00)


def title_equity(net: float, t: int = 0) -> float:
    """Expected NBA single-season championship probability E[Title(Net_t + eps_t)].

    At t=0 (sigma=0), the curve is sharp: flat below +2 Net, steepest at +4..+7.5 Net,
    flattening above +8.5 Net. For future seasons t=1..4, roster/breakout/lottery
    uncertainty widens the expected S-curve smoothly.
    """
    scale_t = math.sqrt(1.85 ** 2 + (1.35 * math.sqrt(max(0, t))) ** 2)
    return 0.44 / (1.0 + math.exp(-(net - 6.5) / scale_t))


def young_core_weight(age: float) -> float:
    """Smooth fraction of a player's value that carries into Years 5-9+ window capital (zero hard cliffs)."""
    return 1.0 / (1.0 + math.exp((age - 25.0) / 1.8))


def future_window_equity(k_future: float) -> float:
    """Smooth concave Years 5-9+ championship equity as a function of storable future capital ($M).

    Steep when K_future is low (treadmill teams tearing down to open a path), flattening when
    K_future is already huge (pick-rich teams facing diminishing returns on hoarding more picks).
    """
    k_pos = max(0.0, k_future)
    return 0.85 * (1.0 - math.exp(-k_pos / 550.0))


def build_player_trajectory(p: dict) -> list[tuple[float, float, float]]:
    """Precompute 5-year (net_t, mpg_t, ret_t) trajectory for a player using v22 aging physics."""
    net = float(p["net"])
    mpg = float(p["mpg"])
    age = float(p["age"])
    val = float(p["val"])
    expiring = bool(p["expiring"])
    sal29 = float(p.get("sal29") or 0.0)

    traj = [(net, mpg, 1.0)]
    ret = 1.0
    for t in range(1, WINDOW_HORIZON):
        a_prev = age + (t - 1)
        # Empirical Net impact aging curve
        if a_prev < 21.5:
            net += 0.65 if val >= 50.0 else 0.42
        elif a_prev < 23.5:
            net += 0.42 if val >= 50.0 else 0.25
        elif a_prev < 25.5:
            net += 0.14 if val >= 40.0 else 0.06
        elif a_prev < 28.5:
            net -= 0.05
        elif a_prev < 31.0:
            net -= 0.24
        elif a_prev < 33.5:
            net -= 0.48
        elif a_prev < 36.0:
            net -= 0.80
        else:
            net -= 1.15
        net = max(-4.5, min(9.5, net))

        # Minutes progression
        if a_prev < 24.5 and val >= 25.0:
            mpg = min(34.5, mpg * 1.05 + 1.0)
        elif a_prev >= 33.5:
            mpg = max(6.0, mpg * 0.86)
        elif a_prev >= 30.5:
            mpg = max(8.0, mpg * 0.94)

        # Contract control / incumbent retention probability
        if t == 1:
            if expiring:
                ret = 0.66 if val >= 65.0 else (0.48 if val >= 15.0 else 0.30)
            else:
                ret = 0.96
        elif t == 2:
            if not expiring and sal29 > 0.5:
                ret *= 0.95
            else:
                ret *= 0.90 if age <= 25.0 else (0.86 if val >= 65.0 else 0.78)
        else:
            ret *= 0.92 if age <= 25.0 else (0.88 if val >= 65.0 else 0.80)

        traj.append((net, mpg, ret))
    return traj


def project_window_curve(
    players: list[dict],
    picks: list[dict],
    base_offset: float,
    active_sal: float,
    committed28: float,
    thresholds: dict,
    own_2027_first_prob: float = 0.0,
    mpg0_map: dict[str, float] | None = None,
) -> dict:
    """2-term Bellman Championship Window Model: Active Window (t=0..4) + Future Continuation (Years 5-9+).

    - Active Window (t=0..4): strict 5x48 positional Net curve + empirical TitleEquity S-curve.
    - Future Continuation (Years 5-9+): concave V_future(K_future) over time-agnostic draft picks,
      smoothly age-weighted young core players, own-pick lottery optionality, and long-term cap health.
    """
    cap_m = thresholds["cap"] / 1e6
    apron2_m = thresholds["apron2"] / 1e6

    # Smooth cap/apron backfill quality for unfilled future rotation minutes (zero hard cliffs)
    eff_sal = 0.45 * active_sal + 0.55 * committed28
    sal_frac = max(0.0, min(1.0, (eff_sal - (cap_m - 25.0)) / max(1.0, (apron2_m - (cap_m - 25.0)))))
    backfill_net = -0.25 - 0.95 * sal_frac  # Smoothly ranges from -0.25 (cap space) to -1.20 (2nd apron)

    roster_nets = []
    for t in range(WINDOW_HORIZON):
        # Strict 5-position x 48-min playoff rotation allocator (prevents stacking 65+ min of pure C)
        net_sum = 0.0
        for pos in POSITIONS:
            pos_entries = []
            for p in players:
                sh = p["pos_shares"][pos]
                if sh < 0.04:
                    continue
                net_t, mpg_t, ret_t = p["traj"][t]
                if t == 0 and mpg0_map is not None:
                    mpg_t = mpg0_map.get(p["id"], mpg_t)
                eff_m = mpg_t * ret_t * sh
                if eff_m >= 1.0:
                    pos_entries.append((net_t, eff_m, mpg_t * ret_t))
            pos_entries.sort(key=lambda x: -x[0])

            used_pos = 0.0
            for net_t, eff_m, tot_eff_m in pos_entries:
                take = min(eff_m, 48.0 - used_pos)
                if take <= 0.0:
                    break
                rel = min(1.0, (tot_eff_m / 26.0) ** 0.5)
                net_sum += (net_t * (0.65 + 0.35 * rel)) * take
                used_pos += take
            if used_pos < 48.0:
                net_sum += backfill_net * (48.0 - used_pos)
        # 0.68 empirical translation from sum of individual Net ratings to actual Team Net Rating
        r_net = 0.68 * (net_sum / 48.0) + base_offset * (0.65 ** t)
        roster_nets.append(r_net)

    # Own-2027-pick lottery feedback: losing in t=0 improves own 2027 1st value for both Active & Future windows
    own_27_bonus_val = 0.0
    if own_2027_first_prob > 0.0 and roster_nets[0] < 2.0:
        own_27_bonus_val = min(24.0, (2.0 - roster_nets[0]) * 3.0 * own_2027_first_prob)

    raw_pick_net = [0.0] * WINDOW_HORIZON
    pick_capital = own_27_bonus_val
    for k in picks:
        d = int(k["year"]) - 2027
        k_val = float(k["val"])
        pick_capital += k_val
        if k["year"] == 2027 and k["round"] == 1 and own_27_bonus_val > 0.0:
            k_val += own_27_bonus_val
            own_27_bonus_val = 0.0
        peak_net = k_val / 85.0
        for t in range(1, WINDOW_HORIZON):
            if t >= d + 1:
                yr_in = min(len(PICK_RAMP) - 1, t - (d + 1))
                raw_pick_net[t] += peak_net * PICK_RAMP[yr_in]

    nets = []
    eqs = []
    active_eq = 0.0
    for t in range(WINDOW_HORIZON):
        # Concave rotation congestion for picks ramping inside Years 0..4
        pick_boost = raw_pick_net[t] / (1.0 + raw_pick_net[t] / 6.5) if raw_pick_net[t] > 0.0 else 0.0
        net_t = roster_nets[t] + pick_boost
        eq_t = title_equity(net_t, t)
        nets.append(round(net_t, 2))
        eqs.append(round(eq_t, 4))
        active_eq += (WINDOW_DISCOUNT ** t) * eq_t

    # Time-agnostic Future Window Capital (Years 5-9+): picks + smoothly age-weighted young core - toxic dead money
    young_core_cap = 0.0
    bad_money_drag = 0.0
    for p in players:
        v = float(p["val"])
        if v > 0.0:
            young_core_cap += 0.72 * v * young_core_weight(float(p["age"]))
        elif v < 0.0 and float(p["guaranteed28"]) > 0.0:
            bad_money_drag += 0.45 * (-v)

    k_future = max(0.0, pick_capital + young_core_cap - bad_money_drag)
    future_eq = CONTINUATION_DISCOUNT * future_window_equity(k_future)
    total_window_eq = active_eq + future_eq

    peak_t = max(range(WINDOW_HORIZON), key=lambda i: eqs[i])
    return {
        "nets": nets,
        "eqs": eqs,
        "active_eq": active_eq,
        "future_eq": future_eq,
        "k_future": round(k_future, 1),
        "window_eq": total_window_eq,
        "peak_year": 2027 + peak_t if active_eq >= future_eq * 0.45 else 2032,
        "near_eq": eqs[0] + WINDOW_DISCOUNT * eqs[1],
        "far_eq": sum((WINDOW_DISCOUNT ** t) * eqs[t] for t in range(2, WINDOW_HORIZON)) + future_eq,
    }


def build_team_profiles(inp):
    thresholds = inp["thresholds"]
    team_proj = inp["team_proj"]
    teams = sorted(inp["v21_teams"].keys())

    skill_means = {}
    skill_stds = {}
    for sk in SKILLS:
        vals = [float(team_proj[t].get(sk) or 0.0) for t in teams]
        m = sum(vals) / len(vals)
        v = sum((x - m) ** 2 for x in vals) / len(vals)
        skill_means[sk] = m
        skill_stds[sk] = math.sqrt(v) if v > 1e-9 else 1.0

    rot_imp = [r for r in inp["impact_by_id"].values() if float(r.get("p_mpg") or 0) >= 12.0]
    p_sk_mean = {}
    p_sk_std = {}
    for sk in SKILLS:
        vals = [float(r.get(sk) or 0.0) for r in rot_imp]
        m = sum(vals) / max(1, len(vals))
        v = sum((x - m) ** 2 for x in vals) / max(1, len(vals))
        p_sk_mean[sk] = m
        p_sk_std[sk] = math.sqrt(v) if v > 1e-9 else 1.0

    profiles = {}
    for t in teams:
        snap = inp["v21_teams"][t]
        tp = team_proj[t]
        tc = inp["team_cap"][t]

        players = []
        for a in snap["assets"]:
            if a.get("kind") != "player":
                continue
            aid = a["id"]
            nba_id = int(aid.split(":")[-1]) if aid.startswith("player:nba:") else None
            imp = inp["impact_by_id"].get(nba_id) or inp["impact_by_name"].get(norm_name(a["name"])) or {}
            con = (
                inp["contracts_by_id"].get((t, nba_id))
                or inp["contracts_by_name"].get((t, norm_name(a["name"])))
                or {}
            )
            sal27 = float(con.get("sal27") or imp.get("contract_cap_salary") or 0.0)
            if sal27 <= 0.1e6 or con.get("is_two_way"):
                continue

            age = float(imp.get("age") or 25.0)
            mpg = float(imp.get("p_mpg") or 10.0)
            off = float(imp.get("offense") or 0.0)
            defn = float(imp.get("defense") or 0.0)
            net = float(imp.get("total") or (off + defn))
            val_m = float(a["value"]) / 1e6
            det = a.get("details") or {}
            prod_m = float(det.get("peak_production") or 0.0) / 1e6
            con_adj_m = float(det.get("contract_adjustment") or 0.0) / 1e6

            raw_pos = {p: float(imp.get(POS_KEYS[p]) or 0.0) for p in POSITIONS}
            if sum(raw_pos.values()) <= 0.01:
                raw_pos["SF"] = 1.0
            primary_pos = max(POSITIONS, key=lambda p: raw_pos[p])
            # Adjacent-position flex bleed (guards/wings slide 1 spot; pure C bleeds only 12% to PF; PG never bleeds to C)
            bleed_pairs = (("PG", "SG", 0.22), ("SG", "SF", 0.25), ("SF", "PF", 0.25), ("PF", "C", 0.12))
            flex = dict(raw_pos)
            for p1, p2, w in bleed_pairs:
                flex[p1] += raw_pos[p2] * w
                flex[p2] += raw_pos[p1] * w
            f_tot = sum(flex.values()) or 1.0
            pos_shares = {p: flex[p] / f_tot for p in POSITIONS}

            skill_z = {
                sk: max(-2.5, min(2.5, (float(imp.get(sk) or 0.0) - p_sk_mean[sk]) / p_sk_std[sk]))
                for sk in SKILLS
            }

            p_obj = {
                "id": aid,
                "nba_id": nba_id,
                "name": a["name"],
                "team": t,
                "val": round(val_m, 2),
                "prod": round(prod_m, 2),
                "con_adj": round(con_adj_m, 2),
                "sal27": round(sal27 / 1e6, 2),
                "sal28": round(float(con.get("sal28") or 0.0) / 1e6, 2),
                "sal29": round(float(con.get("sal29") or 0.0) / 1e6, 2),
                "guaranteed28": round(float(con.get("guaranteed28") or 0.0) / 1e6, 2),
                "kind28": con.get("kind28") or "unknown",
                "expiring": bool(con.get("expiring", False)),
                "age": round(age, 1),
                "yoe": int(imp.get("yoe") if imp.get("yoe") is not None else 3),
                "mpg": round(mpg, 1),
                "off": round(off, 2),
                "def": round(defn, 2),
                "net": round(net, 2),
                "pos": primary_pos,
                "pos_shares": pos_shares,
                "skill_z": skill_z,
                "prior_teams_12m": inp.get("seen_teams_12m", {}).get(aid, set()) - {t},
            }
            p_obj["traj"] = build_player_trajectory(p_obj)
            players.append(p_obj)

        players.sort(key=lambda x: -x["val"])

        # Objective team-specific roster-slot shadow price S_slot = mean of #11..#13 players (0 floor for thin teams)
        marginal_slice = [max(0.0, p["val"]) for p in players[10:13]]
        s_slot = round(max(0.0, min(16.0, sum(marginal_slice) / len(marginal_slice))) if marginal_slice else 0.0, 2)

        # Build tradeable picks with clean human-readable labels
        picks = []
        own_2027_first_prob = 0.0
        first_count = 0
        for a in snap["assets"]:
            if a.get("kind") != "pick":
                continue
            det = a.get("details") or {}
            if det.get("accrual_weight") is not None:
                continue
            val_m = float(a["value"]) / 1e6
            rnd = int(a.get("round") or 2)
            yr = int(a.get("draft_year") or 2027)
            origin = a.get("physical_origin") or t
            prob = float(a.get("holding_probability") or 1.0)
            if rnd == 1 and prob >= 0.45:
                first_count += 1
            if rnd == 1 and yr == 2027 and origin == t:
                own_2027_first_prob = max(own_2027_first_prob, prob)
            if val_m < 4.0:
                continue
            pm = inp["pick_meta"].get((t, yr, rnd, origin)) or inp["pick_meta"].get((t, yr, rnd)) or {}
            clean_name = format_pick_label(
                yr, origin, rnd, prob,
                raw_label=pm.get("label", ""),
                asset_type=pm.get("asset_type", ""),
                protection=pm.get("protection", ""),
            )
            picks.append({
                "id": a["id"],
                "name": clean_name,
                "team": t,
                "origin": origin,
                "year": yr,
                "round": rnd,
                "val": round(val_m, 2),
                "prob": round(prob, 3),
                "slot": round(float(a.get("expected_selection_if_held") or 30.0), 1),
            })

        proj_wins = float(tp.get("projected_wins") or 41.0)
        act_wins = int(tp.get("actual_wins") or 0)
        act_losses = int(tp.get("actual_losses") or 0)
        top5 = sorted(players, key=lambda x: max(x["val"], x["prod"]), reverse=True)[:5]
        core_weights = [max(10.0, p["val"]) + 0.35 * max(0.0, p["prod"]) for p in top5]
        core_age = sum(p["age"] * w for p, w in zip(top5, core_weights)) / max(1.0, sum(core_weights))
        win_now = round(1.0 / (1.0 + math.exp(-(proj_wins - 41.0) / 7.5)), 3)

        deficits = {
            sk: round(-(float(tp.get(sk) or 0.0) - skill_means[sk]) / skill_stds[sk], 2)
            for sk in SKILLS
        }
        top_needs = [sk for sk, d in sorted(deficits.items(), key=lambda x: -x[1]) if d > 0.25][:3]

        base_mpg = allocate_roster_minutes(players)
        base_skills = roster_skill_profile(players, base_mpg)
        base_deficit_cost = deficit_cost(base_skills)

        pos_mins = {pos: 0.0 for pos in POSITIONS}
        for p in players:
            for pos in POSITIONS:
                pos_mins[pos] += p["mpg"] * p["pos_shares"][pos]
        avg_pos = sum(pos_mins.values()) / 5.0 if sum(pos_mins.values()) > 0 else 48.0
        pos_need = {pos: round((avg_pos - pos_mins[pos]) / 18.0, 2) for pos in POSITIONS}

        active_sal = tc["active_salary"] / 1e6
        tax_line = thresholds["tax"] / 1e6
        apron1_line = thresholds["apron1"] / 1e6
        apron2_line = thresholds["apron2"] / 1e6
        tax_over = round(active_sal - tax_line, 2)
        apron1_room = round(apron1_line - active_sal, 2)
        hard_cap_m = round(tc["hard_cap"] / 1e6, 2) if tc["hard_cap"] else None
        if hard_cap_m is None and 0.0 <= apron1_room <= 1.0 and tax_over > 5.0:
            hard_cap_m = round(apron1_line, 2)
        committed28 = round(sum(p["guaranteed28"] for p in players), 2)

        # Anchor 6-year championship window trajectory to team's calibrated 2026-27 Net Rating
        team_net_rating = round(float(tp.get("total") or 0.0), 2)
        raw_win = project_window_curve(
            players, picks, 0.0, active_sal, committed28, thresholds, own_2027_first_prob, base_mpg
        )
        base_offset = round(team_net_rating - raw_win["nets"][0], 3)
        base_window = project_window_curve(
            players, picks, base_offset, active_sal, committed28, thresholds, own_2027_first_prob, base_mpg
        )
        # Marginal TitleEquity leverage per +1.0 Team Net in each year t=0..5
        marg_slopes = [
            (WINDOW_DISCOUNT ** t) * (title_equity(base_window["nets"][t] + 0.5, t) - title_equity(base_window["nets"][t] - 0.5, t))
            for t in range(WINDOW_HORIZON)
        ]

        for p in players:
            if p["val"] >= 70.0 or (p["prod"] >= 80.0 and p["net"] >= 1.2):
                p["role"] = "core"
            elif p["val"] >= 20.0 or p["mpg"] >= 19.0:
                p["role"] = "tradable"
            elif p["sal27"] <= 3.6:
                p["role"] = "min_filler"
            else:
                p["role"] = "filler"

            age_mismatch = (1.0 - win_now) * max(0.0, p["age"] - core_age - 2.0)
            p["surplus"] = (
                (pos_need[p["pos"]] < -0.35)
                or (age_mismatch >= 2.0 and p["sal27"] >= 15.0)
                or (tax_over > 5.0 and p["sal27"] >= 20.0)
            )

        profiles[t] = {
            "team": t,
            "team_name": tp.get("team_name", t),
            "projected_wins": round(proj_wins, 1),
            "win_now": win_now,
            "core_age": round(core_age, 1),
            "record": f"{act_wins}-{act_losses}",
            "net_rating": team_net_rating,
            "active_salary": round(active_sal, 2),
            "tax_over": tax_over,
            "apron1_room": apron1_room,
            "apron2_room": round(apron2_line - active_sal, 2),
            "hard_cap": hard_cap_m,
            "exceptions": tc["exceptions"],
            "committed28": committed28,
            "s_slot": s_slot,
            "first_count": first_count,
            "own_2027_first_prob": round(own_2027_first_prob, 2),
            "deficits": deficits,
            "top_needs": top_needs,
            "top_need_labels": [SKILL_LABELS[s] for s in top_needs],
            "base_skills": base_skills,
            "base_deficit_cost": base_deficit_cost,
            "base_offset": base_offset,
            "base_window": base_window,
            "marg_slopes": marg_slopes,
            "pos_need": pos_need,
            "players": players,
            "picks": sorted(picks, key=lambda x: -x["val"]),
        }
    return profiles


def check_cba_legal(prof, out_players, in_players, thresholds):
    """Exact 2023 CBA salary matching, hard-cap, 1-yr re-acquisition, and exception/TPE check (in $M)."""
    for p in in_players:
        if prof["team"] in p.get("prior_teams_12m", ()):
            return False, "cba_reacquisition_1yr"
    cap = thresholds["cap"] / 1e6
    apron1 = thresholds["apron1"] / 1e6
    apron2 = thresholds["apron2"] / 1e6

    out_sal = sum(p["sal27"] for p in out_players)
    in_sal = sum(p["sal27"] for p in in_players)
    active = prof["active_salary"]
    new_sal = active - out_sal + in_sal

    if abs(len(in_players) - len(out_players)) > 2:
        return False, "roster_delta"

    if prof["hard_cap"] is not None and new_sal > prof["hard_cap"] + 0.05:
        return False, "hard_cap"

    if new_sal <= cap + 0.05:
        return True, "Cap Space"

    if active > apron2 + 0.05:
        if len(out_players) > 1:
            return False, "apron2_no_aggregation"
        if in_sal > out_sal + 0.05:
            return False, "apron2_100pct"
        return True, "2nd Apron Match"

    if active > apron1 + 0.05:
        if in_sal > out_sal + 0.05:
            return False, "apron1_100pct"
        return True, "1st Apron Match"

    # Non-apron over-cap: check if single incoming player fits into an unused MLE/Room/BAE/TPE
    if not out_players and len(in_players) == 1 and new_sal <= apron1 + 0.05:
        p_sal = in_players[0]["sal27"]
        for ex_name, ex_amt in prof["exceptions"]:
            if p_sal <= ex_amt + 0.1:
                return True, f"Absorbs into {ex_name}"
        return False, "no_matching_exception"

    if not out_players and len(in_players) > 1:
        return False, "cannot_aggregate_exception"

    # Standard 2023 CBA non-apron matching
    if out_sal <= 7.5:
        max_in = 2.0 * out_sal + 0.25
    elif out_sal <= 29.0:
        max_in = out_sal + 7.5
    else:
        max_in = 1.25 * out_sal + 0.25

    if in_sal <= max_in + 0.05:
        if in_sal > out_sal + 0.05 and new_sal > apron1 + 0.05:
            return False, "triggers_apron1"
        return True, "Standard Match"

    # Also allow absorbing one incoming player into an exception while matching the rest
    if len(in_players) >= 2 and new_sal <= apron1 + 0.05 and prof["exceptions"]:
        best_ex_name, best_ex_amt = prof["exceptions"][0]
        for idx, p in enumerate(in_players):
            if p["sal27"] <= best_ex_amt + 0.1:
                rem_in = in_sal - p["sal27"]
                if rem_in <= max_in + 0.05:
                    return True, f"Match + {best_ex_name}"

    return False, "matching_exceeded"


def player_fit_for_team(prof, p):
    """Fast heuristic fit for building the sparse desire graph using smooth 2-term Bellman gradients."""
    sk_dot = sum(max(0.0, prof["deficits"][sk]) * p["skill_z"][sk] for sk in SKILLS) / 3.0
    pos_fit = prof["pos_need"][p["pos"]] * 4.0
    mpg_scale = min(1.15, max(0.35, p["mpg"] / 28.0))
    synergy = (sk_dot * 4.5 + pos_fit) * mpg_scale

    # 1. Active Window (t=0..4) marginal TitleEquity gradient
    slopes = prof["marg_slopes"]
    win_fit = 0.0
    for t in range(WINDOW_HORIZON):
        net_t, mpg_t, ret_t = p["traj"][t]
        contrib = (net_t + 0.65) * (mpg_t * ret_t / 48.0)
        win_fit += slopes[t] * contrib * 180.0

    # 2. Future Window (Years 5-9+) smooth continuation-value gradient: d(delta^5 * V_future)/dK
    k_cur = prof["base_window"]["k_future"]
    dk_slope = CONTINUATION_DISCOUNT * (0.85 / 550.0) * math.exp(-k_cur / 550.0)
    k_contrib = 0.72 * max(0.0, p["val"]) * young_core_weight(p["age"])
    win_fit += dk_slope * k_contrib * 140.0

    return synergy + win_fit


def score_team_utility(prof, out_players, in_players, out_picks, in_picks, thresholds, cba_method=""):
    """Compute non-zero-sum GM utility: Fit (skill & role) + Cap + Pick/Player Window Timing + Value."""
    tax_line = thresholds["tax"] / 1e6
    apron1_line = thresholds["apron1"] / 1e6

    raw_val = (
        sum(p["val"] for p in in_players)
        + sum(k["val"] for k in in_picks)
        - sum(p["val"] for p in out_players)
        - sum(k["val"] for k in out_picks)
    )

    # 1. Objective Roster-Slot Opportunity Cost (S_slot):
    # Extra players (1.0) and 2nd-round picks (0.65) consume scarce rotation/roster slots;
    # 1st-round picks are high-leverage future currency (0.0 current slot penalty).
    def slot_weight_assets(ps, ks):
        return len(ps) + sum(0.65 for k in ks if k["round"] == 2)

    slot_delta = slot_weight_assets(out_players, out_picks) - slot_weight_assets(in_players, in_picks)
    slot_utility = max(-18.0, min(18.0, slot_delta * prof["s_slot"] * 0.55))

    # 2. Post-Trade Minutes / Role Reallocation & Deficit-Only Skill Synergy
    out_ids = {p["id"] for p in out_players}
    post_roster = [p for p in prof["players"] if p["id"] not in out_ids] + list(in_players)
    post_mpg = allocate_roster_minutes(post_roster)
    post_skills = roster_skill_profile(post_roster, post_mpg)
    post_deficit_cost = deficit_cost(post_skills)

    # Positive = reduced team skill deficits; Negative = worsened a weakness, scaled smoothly by near-term contention
    # so contenders protect playoff holes 100% while pick-sellers aren't blocked by losing 2026-27 skills
    raw_skill_syn = (prof["base_deficit_cost"] - post_deficit_cost) * 18.0
    if raw_skill_syn < 0.0:
        contend_syn_w = 0.25 + 0.75 * min(1.0, prof["base_window"]["near_eq"] / 0.14)
        skill_synergy = raw_skill_syn * contend_syn_w
    else:
        skill_synergy = raw_skill_syn

    # Role-upgrade bonus/penalty for incoming players gaining or losing minutes on the new team
    role_mpg_delta = 0.0
    in_role_notes = {}
    for p in in_players:
        new_m = post_mpg.get(p["id"], p["mpg"])
        diff = new_m - p["mpg"]
        in_role_notes[p["id"]] = new_m
        if p["val"] > 0 and abs(diff) >= 2.5:
            if diff < 0:
                # Compressing a starter into a backup behind an existing star wastes real asset value
                role_mpg_delta += max(-24.0, (diff / max(12.0, p["mpg"])) * min(p["prod"], 95.0) * 0.55)
            elif not p["expiring"] or prof["base_window"]["near_eq"] >= 0.12:
                # Only count role-unlock upside for multi-year players or immediate contenders
                role_mpg_delta += min(14.0, (diff / max(12.0, p["mpg"])) * min(p["prod"], 70.0) * 0.35)

    # Smooth positional crowding relief for moving players from over-stocked positions
    surplus_relief = sum(min(5.0, max(0.0, -prof["pos_need"][p["pos"]]) * 4.5) for p in out_players)
    synergy_total = skill_synergy + role_mpg_delta + surplus_relief

    # 3. Multi-Year Cap & Tax State (needed for both cap utility and future window backfill)
    out_sal = sum(p["sal27"] for p in out_players)
    in_sal = sum(p["sal27"] for p in in_players)
    sal_delta = in_sal - out_sal
    old_sal = prof["active_salary"]
    new_sal = old_sal + sal_delta
    g28_delta = sum(p["guaranteed28"] for p in in_players) - sum(p["guaranteed28"] for p in out_players)
    new_committed28 = prof["committed28"] + g28_delta

    cap_delta = 0.0
    ducks_tax = old_sal > tax_line and new_sal <= tax_line + 0.05
    unlocks_apron = (apron1_line - old_sal) < 3.0 and (apron1_line - new_sal) >= 7.5

    if ducks_tax:
        cap_delta += 18.0
    elif old_sal > tax_line and sal_delta < -3.0:
        cap_delta += min(12.0, -sal_delta * 1.1)
    if unlocks_apron:
        cap_delta += 11.0

    # Only award extra 2027-28 cap relief if team actually faces 2027-28 tax/apron pressure
    # (regular contract cost is already baked into v22 con_adj — don't double-count it!)
    if prof["committed28"] >= tax_line - 5.0 and g28_delta < -4.0:
        cap_delta += min(14.0, -g28_delta * 0.45)
    elif prof["committed28"] <= 135.0 and g28_delta > 12.0:
        bad_g28 = sum(p["guaranteed28"] for p in in_players if p["val"] < 5.0)
        if bad_g28 > 10.0:
            cap_delta -= min(10.0, (bad_g28 - 10.0) * 0.35)

    # 4. Unified 6-Year Championship Window Optimization (zero team boxes!)
    out_pick_ids = {k["id"] for k in out_picks}
    post_picks = [k for k in prof["picks"] if k["id"] not in out_pick_ids] + list(in_picks)
    post_own_27 = prof["own_2027_first_prob"]
    for k in out_picks:
        if k["year"] == 2027 and k["round"] == 1 and k["origin"] == prof["team"]:
            post_own_27 = max(0.0, post_own_27 - k["prob"])
    for k in in_picks:
        if k["year"] == 2027 and k["round"] == 1 and k["origin"] == prof["team"]:
            post_own_27 = min(1.0, post_own_27 + k["prob"])

    post_window = project_window_curve(
        post_roster,
        post_picks,
        prof["base_offset"],
        new_sal,
        new_committed28,
        thresholds,
        post_own_27,
        post_mpg,
    )
    window_eq_delta = post_window["window_eq"] - prof["base_window"]["window_eq"]
    # +1.0% discounted franchise title equity (~0.01) = +$1.7M GM utility (balanced with fit/cap/value)
    window_utility = max(-24.0, min(26.0, window_eq_delta * 170.0))

    # Smooth expiring-rental guard: paying 1st-round picks for an expiring rental only makes sense
    # in proportion to your near-term title equity (otherwise you just wait for July FA!)
    out_firsts = sum(1 for k in out_picks if k["round"] == 1)
    if out_firsts > 0 and in_players and all(p["expiring"] for p in in_players):
        contend_frac = min(1.0, prof["base_window"]["near_eq"] / 0.16)
        window_utility -= (1.0 - contend_frac) * 14.0 * out_firsts

    # 5. Own-Pick Return Premium (Stepien unlock + pivot insurance, capped so it can't create $25M+ raw discounts)
    own_pick_bonus = 0.0
    returned_own = []
    for k in in_picks:
        if k["origin"] == prof["team"]:
            own_pick_bonus += k["val"] * (0.15 if k["round"] == 1 else 0.08)
            returned_own.append(f"{k['year']} own {'1st' if k['round'] == 1 else '2nd'}")
    own_pick_bonus = min(14.0, own_pick_bonus)

    # Effective tradeable value includes objective roster-slot displacement
    slot_adjusted_val = raw_val + slot_utility
    total_u = 0.72 * slot_adjusted_val + synergy_total + window_utility + own_pick_bonus + cap_delta

    # Crisp GM reasons
    reasons = []
    if ducks_tax:
        reasons.append(f"Ducks luxury tax (${new_sal:.1f}M vs ${tax_line:.1f}M)")
    if unlocks_apron:
        reasons.append(f"Unlocks ${apron1_line - new_sal:.1f}M under 1st apron")
    if "Absorbs into" in cba_method or "Match +" in cba_method:
        reasons.append(cba_method)
    if returned_own:
        reasons.append(f"Regains {', '.join(returned_own)}")
    if window_eq_delta >= 0.012:
        reasons.append(f"+{window_eq_delta * 100:.1f}% title equity (peak {post_window['peak_year']})")
    if slot_utility >= 8.0 and in_players:
        top_in = max(in_players, key=lambda x: x["val"])
        reasons.append(f"Consolidates into {top_in['name']} (frees roster slots)")
    for p in in_players:
        nm_mpg = in_role_notes.get(p["id"], p["mpg"])
        if nm_mpg >= p["mpg"] + 3.5 and p["val"] >= 20.0:
            reasons.append(f"Expanded role for {p['name']} ({p['mpg']:.0f}→{nm_mpg:.0f} mpg)")
            break
    if skill_synergy >= 3.5:
        best_sk = max(SKILLS, key=lambda sk: (max(0.0, -prof["base_skills"][sk]) - max(0.0, -post_skills[sk])))
        if prof["base_skills"][best_sk] < -0.1:
            reasons.append(f"Fixes {SKILL_LABELS[best_sk]} deficit")
    if g28_delta <= -8.0 and not ducks_tax:
        reasons.append(f"Clears ${-g28_delta:.1f}M in 2027-28 salary")
    if raw_val >= 10.0 and len(reasons) < 3:
        reasons.append(f"+${raw_val:.1f}M net asset value")
    if not reasons:
        reasons.append("Balanced fit and asset return")

    return {
        "utility": round(total_u, 1),
        "val_net": round(raw_val, 1),
        "slot_adj_net": round(slot_adjusted_val, 1),
        "slot_utility": round(slot_utility, 1),
        "synergy": round(synergy_total, 1),
        "window_utility": round(window_utility, 1),
        "window_eq_delta": round(window_eq_delta * 100.0, 2),
        "peak_year": post_window["peak_year"],
        "cap_utility": round(cap_delta, 1),
        "sal_delta": round(sal_delta, 2),
        "new_salary": round(new_sal, 2),
        "ducks_tax": ducks_tax,
        "cba_method": cba_method,
        "in_role_mpg": in_role_notes,
        "reasons": reasons[:3],
    }


def select_picks_to_balance(sender_prof, receiver_prof, target_val, max_picks=6, used_ids=()):
    """Choose 0..max_picks from sender to approximate target_val (supports 4-6 pick superstar hauls)."""
    if target_val <= 8.0:
        return []
    receiver_team = receiver_prof["team"]
    rec_slot = receiver_prof["s_slot"]
    avail = [k for k in sender_prof["picks"] if k["id"] not in used_ids]
    if not avail:
        return []

    def eff_val(k):
        slot_cost = 0.85 * rec_slot if k["round"] == 2 else 0.5 * rec_slot
        own_mult = 1.12 if k["origin"] == receiver_team else 1.0
        return max(2.0, (k["val"] - slot_cost * 0.5) * own_mult)

    best_combo = []
    best_err = abs(target_val)

    # 1. Exact single-pick check
    for k in avail:
        ev = eff_val(k)
        err = abs(target_val - ev) - (6.0 if k["origin"] == receiver_team else 0.0)
        if err < best_err and k["val"] <= target_val + 22.0:
            best_err = err
            best_combo = [k]

    # 2. Exact 2-pick check
    if max_picks >= 2 and target_val >= 24.0:
        top_avail = sorted(
            avail,
            key=lambda k: (k["origin"] != receiver_team, k["round"] == 2, abs(eff_val(k) - target_val * 0.55)),
        )[:12]
        for i in range(len(top_avail)):
            for j in range(i + 1, len(top_avail)):
                a, b = top_avail[i], top_avail[j]
                if a["year"] == b["year"] and a["round"] == 1 and b["round"] == 1:
                    continue
                ev = eff_val(a) + eff_val(b)
                own_boost = 7.0 if (a["origin"] == receiver_team or b["origin"] == receiver_team) else 0.0
                err = abs(target_val - ev) - own_boost
                if err < best_err and (a["val"] + b["val"]) <= target_val + 26.0:
                    best_err = err
                    best_combo = [a, b]

    # 3. Multi-pick haul builder (3..max_picks) for big star trades (e.g. 4-6 picks!)
    if max_picks >= 3 and target_val >= 65.0:
        # Sort prioritizing receiver's own picks, then 1st-rounders by value descending
        pool = sorted(
            avail,
            key=lambda k: (k["origin"] != receiver_team, k["round"] == 2, -eff_val(k)),
        )
        chosen = []
        used_own_1st_yrs = set()
        ev_sum = 0.0
        raw_sum = 0.0
        for k in pool:
            if len(chosen) >= max_picks:
                break
            # Basic Stepien guard: don't trade two own 1sts in consecutive years
            if k["round"] == 1 and k["origin"] == sender_prof["team"]:
                if (k["year"] - 1) in used_own_1st_yrs or (k["year"] + 1) in used_own_1st_yrs or k["year"] in used_own_1st_yrs:
                    continue
            ev = eff_val(k)
            if raw_sum + k["val"] > target_val + 26.0:
                continue
            new_err = abs(target_val - (ev_sum + ev))
            if new_err < abs(target_val - ev_sum) - 3.0:
                chosen.append(k)
                ev_sum += ev
                raw_sum += k["val"]
                if k["round"] == 1 and k["origin"] == sender_prof["team"]:
                    used_own_1st_yrs.add(k["year"])
                if abs(target_val - ev_sum) <= 8.0:
                    break
        if len(chosen) >= 2:
            own_boost = 7.0 if any(x["origin"] == receiver_team for x in chosen) else 0.0
            err = abs(target_val - ev_sum) - own_boost
            if err < best_err:
                best_err = err
                best_combo = chosen

    return best_combo


def find_salary_matchers(prof, target_sal, exclude_ids=(), max_players=2, allow_core=False, prefer_expiring=False):
    allowed_roles = {"tradable", "filler", "min_filler"} | ({"core"} if allow_core else set())
    pool = [p for p in prof["players"] if p["id"] not in exclude_ids and p["role"] in allowed_roles]
    must_match_100 = prof["apron1_room"] < -0.05
    is_apron2 = prof["apron2_room"] < -0.05
    if is_apron2:
        max_players = 1  # 2nd apron teams cannot aggregate outgoing salaries
    candidates = []

    def sal_ok(s: float, tol: float) -> bool:
        if must_match_100:
            return (target_sal - 0.05) <= s <= target_sal + max(10.0, tol)
        return abs(s - target_sal) <= tol

    for p in pool:
        if sal_ok(p["sal27"], max(7.5, target_sal * 0.45)):
            pen = (12.0 if p["role"] == "core" else 0.0) + (-4.0 if prefer_expiring and p["expiring"] else 0.0)
            candidates.append(([p], abs(p["sal27"] - target_sal) + pen))

    if max_players >= 2:
        small_pool = sorted(
            pool,
            key=lambda p: (p["role"] == "core", not (prefer_expiring and p["expiring"]), abs(p["sal27"] - target_sal * 0.5)),
        )[:12]
        for i in range(len(small_pool)):
            for j in range(i + 1, len(small_pool)):
                a, b = small_pool[i], small_pool[j]
                s = a["sal27"] + b["sal27"]
                if sal_ok(s, max(7.0, target_sal * 0.35)):
                    pen = 3.0 + (12.0 if a["role"] == "core" or b["role"] == "core" else 0.0)
                    if prefer_expiring and a["expiring"] and b["expiring"]:
                        pen -= 4.0
                    candidates.append(([a, b], abs(s - target_sal) + pen))

    if (max_players >= 3 or target_sal >= 32.0) and not is_apron2:
        tri_pool = sorted(
            pool,
            key=lambda p: (p["role"] == "core", not (prefer_expiring and p["expiring"]), abs(p["sal27"] - target_sal / 3.0)),
        )[:9]
        for i in range(len(tri_pool)):
            for j in range(i + 1, len(tri_pool)):
                for k in range(j + 1, len(tri_pool)):
                    a, b, c = tri_pool[i], tri_pool[j], tri_pool[k]
                    s = a["sal27"] + b["sal27"] + c["sal27"]
                    if sal_ok(s, max(7.0, target_sal * 0.25)):
                        pen = 6.0 + (12.0 if "core" in (a["role"], b["role"], c["role"]) else 0.0)
                        if prefer_expiring and sum(1 for x in (a, b, c) if x["expiring"]) >= 2:
                            pen -= 4.0
                        candidates.append(([a, b, c], abs(s - target_sal) + pen))

    candidates.sort(key=lambda x: x[1])
    return [c[0] for c in candidates[:6]]


def classify_archetype(kind, legs, t_scores):
    if kind == "3-team":
        return "3-Team"
    teams = list(legs.keys())
    if any(t_scores[t]["ducks_tax"] or (t_scores[t]["sal_delta"] <= -4.5 and not legs[t]["in_players"]) for t in teams):
        return "Cap / Tax Relief"
    for t in teams:
        out_p_val = sum(max(0.0, p["val"]) for p in legs[t]["out_players"])
        out_k_val = sum(k["val"] for k in legs[t]["out_picks"])
        if out_k_val >= 18.0 and (out_k_val >= out_p_val * 0.80 or not legs[t]["out_players"]):
            return "Buyer / Seller"
    return "Challenge Swap"


def generate_trades(profiles, thresholds):
    teams = sorted(profiles.keys())

    desires = defaultdict(list)
    for a in teams:
        pa = profiles[a]
        win_now = pa["win_now"]
        # Compute team's realistic max reachable incoming salary (tradable + core matchers or exception)
        trad_sals = sorted([x["sal27"] for x in pa["players"] if x["role"] in ("tradable", "filler", "min_filler")], reverse=True)
        core_sals = sorted([x["sal27"] for x in pa["players"] if x["role"] == "core"], reverse=True)
        max_ex = pa["exceptions"][0][1] if pa["exceptions"] else 0.0
        if pa["apron2_room"] < -0.05:
            max_reach = max(trad_sals[:1] + core_sals[:1] + [0.0])
        elif pa["apron1_room"] < -0.05:
            max_reach = max(sum(trad_sals[:3]), (core_sals[0] if core_sals else 0.0))
        else:
            base_match = max(sum(trad_sals[:2]), (core_sals[0] if core_sals else 0.0))
            max_reach = max(max_ex, base_match * 1.25 + 7.5)

        all_cands = []
        for b in teams:
            if a == b:
                continue
            pb = profiles[b]
            for p in pb["players"]:
                if p["role"] == "untouchable":
                    continue
                if p["sal27"] > max_reach + 0.5:
                    continue
                # Allow blocked high-value young players (e.g. 12-15 mpg surplus) and high-impact vets for win-now teams
                if p["mpg"] < 12.0 and not (p["val"] >= 35.0 and p["surplus"]):
                    continue
                if p["val"] < 18.0 and not (win_now >= 0.45 and p["net"] >= 0.50 and p["mpg"] >= 22.0):
                    continue

                fit = player_fit_for_team(pa, p)
                # Continuous market availability: boost gettable players, damp non-surplus young cores
                avail_boost = 0.0
                if p["surplus"]:
                    avail_boost += 5.0
                if p["age"] >= pb["core_age"] + 2.5:
                    avail_boost += (1.0 - pb["win_now"]) * 5.0
                if p["expiring"]:
                    avail_boost += (1.0 - pb["win_now"]) * 4.0
                if pb["tax_over"] > 5.0 and p["sal27"] >= 15.0:
                    avail_boost += 3.0

                score = fit + avail_boost
                if score >= 6.0:
                    all_cands.append((score, b, p))
        all_cands.sort(key=lambda x: -x[0])
        desires[a] = all_cands[:50]

    raw_deals = []

    def package_deal(kind, legs, shakeup=False):
        # Smooth minimum utility floor by deal size: $25M role-player trades naturally have smaller
        # absolute $M utility swings than $200M superstar trades (2.0 for role deals -> 3.5 for star deals)
        headliner_val = max(
            (max(0.0, p["val"]) for leg in legs.values() for p in leg["in_players"]),
            default=0.0,
        )
        size_frac = min(1.0, max(0.0, (headliner_val - 35.0) / 85.0))
        min_req = (2.0 + 1.5 * size_frac) if kind == "2-team" else (3.0 + 1.5 * size_frac)
        t_scores = {}
        for t, leg in legs.items():
            legal, cba_method = check_cba_legal(profiles[t], leg["out_players"], leg["in_players"], thresholds)
            if not legal:
                return None
            sc = score_team_utility(
                profiles[t], leg["out_players"], leg["in_players"], leg["out_picks"], leg["in_picks"], thresholds, cba_method
            )
            # Fairness guardrail on slot-adjusted asset value
            if sc["slot_adj_net"] < -28.0 or sc["val_net"] < -35.0:
                return None
            if sc["utility"] < min_req:
                return None
            t_scores[t] = sc

        archetype = classify_archetype(kind, legs, t_scores)
        min_u = min(sc["utility"] for sc in t_scores.values())
        avg_u = sum(sc["utility"] for sc in t_scores.values()) / len(t_scores)
        team_list = sorted(legs.keys())

        headliners = []
        for t in team_list:
            if legs[t]["in_players"]:
                top_p = max(legs[t]["in_players"], key=lambda x: x["val"])
                headliners.append(f"{t}:{top_p['name']}")
            elif legs[t]["in_picks"]:
                top_k = max(legs[t]["in_picks"], key=lambda x: x["val"])
                headliners.append(f"{t}:{top_k['name']}")
        if not headliners:
            return None
        core_sig = (kind, tuple(team_list), tuple(sorted(headliners)))

        sides = {}
        for t in team_list:
            leg = legs[t]
            sc = t_scores[t]
            sides[t] = {
                "team": t,
                "projected_wins": profiles[t]["projected_wins"],
                "core_age": profiles[t]["core_age"],
                "in_players": [
                    {
                        "id": p["id"],
                        "nba_id": p["nba_id"],
                        "name": p["name"],
                        "from": p["team"],
                        "val": p["val"],
                        "sal27": p["sal27"],
                        "age": p["age"],
                        "net": p["net"],
                        "mpg": p["mpg"],
                        "proj_mpg": sc["in_role_mpg"].get(p["id"], p["mpg"]),
                    }
                    for p in leg["in_players"]
                ],
                "out_players": [
                    {"id": p["id"], "nba_id": p["nba_id"], "name": p["name"], "val": p["val"], "sal27": p["sal27"]}
                    for p in leg["out_players"]
                ],
                "in_picks": [
                    {"id": k["id"], "name": k["name"], "from": k["team"], "origin": k["origin"], "year": k["year"], "round": k["round"], "val": k["val"]}
                    for k in leg["in_picks"]
                ],
                "out_picks": [
                    {"id": k["id"], "name": k["name"], "origin": k["origin"], "year": k["year"], "round": k["round"], "val": k["val"]}
                    for k in leg["out_picks"]
                ],
                "val_net": sc["val_net"],
                "slot_adj_net": sc["slot_adj_net"],
                "utility": sc["utility"],
                "window_eq_delta": sc["window_eq_delta"],
                "peak_year": sc["peak_year"],
                "sal_delta": sc["sal_delta"],
                "new_salary": sc["new_salary"],
                "ducks_tax": sc["ducks_tax"],
                "cba_method": sc["cba_method"],
                "reasons": sc["reasons"],
            }

        headline_parts = []
        for t in team_list:
            top_in = sorted(legs[t]["in_players"], key=lambda x: -x["val"])
            if top_in:
                headline_parts.append(f"{top_in[0]['name']} → {t}")
            elif legs[t]["in_picks"]:
                headline_parts.append(f"{legs[t]['in_picks'][0]['name']} → {t}")
        headline = " · ".join(headline_parts[:3])

        return {
            "id": f"{kind}_{'_'.join(team_list)}_{abs(hash(core_sig)) % 1000000}",
            "kind": kind,
            "archetype": archetype,
            "shakeup": shakeup,
            "teams": team_list,
            "headline": headline,
            "min_utility": round(min_u, 1),
            "avg_utility": round(avg_u, 1),
            "core_sig": core_sig,
            "sides": sides,
        }

    # --- Archetype 1 & 4: 2-Team Buyer/Seller (Picks + Expiring/Exception) AND Challenge Swaps ---
    seen_2 = set()
    for a in teams:
        pa = profiles[a]
        for _, b, p_b in desires[a]:
            pair_key = (a, b, p_b["id"])
            if pair_key in seen_2:
                continue
            seen_2.add(pair_key)

            # 1A. Pure Exception / Cap-Space Absorption (Buyer sends picks only, no players out!)
            if p_b["sal27"] <= 16.8:
                for bid_prem in (0.0, 14.0):
                    a_picks = select_picks_to_balance(pa, profiles[b], p_b["val"] + bid_prem, max_picks=6)
                    if a_picks:
                        legs = {
                            a: {"out_players": [], "in_players": [p_b], "out_picks": a_picks, "in_picks": []},
                            b: {"out_players": [p_b], "in_players": [], "out_picks": [], "in_picks": a_picks},
                        }
                        deal = package_deal("2-team", legs, shakeup=(p_b["role"] == "core"))
                        if deal:
                            raw_deals.append(deal)

            # 1B. Buyer (Expiring/Filler Matching Salary + Picks) -> Seller
            prems = (0.0, 14.0, 26.0) if p_b["val"] >= 110.0 else (0.0, 14.0)
            exp_matchers = find_salary_matchers(pa, p_b["sal27"], max_players=2, allow_core=False, prefer_expiring=True)
            for a_out in exp_matchers[:3]:
                gap = p_b["val"] - sum(p["val"] for p in a_out)
                for bid_prem in prems:
                    adj_gap = gap + bid_prem
                    a_picks = select_picks_to_balance(pa, profiles[b], adj_gap, max_picks=6) if adj_gap > 10.0 else []
                    b_picks = select_picks_to_balance(profiles[b], pa, -adj_gap, max_picks=6) if adj_gap < -10.0 else []
                    legs = {
                        a: {"out_players": a_out, "in_players": [p_b], "out_picks": a_picks, "in_picks": b_picks},
                        b: {"out_players": [p_b], "in_players": a_out, "out_picks": b_picks, "in_picks": a_picks},
                    }
                    deal = package_deal("2-team", legs, shakeup=(p_b["role"] == "core"))
                    if deal:
                        raw_deals.append(deal)

            # 1B-Prospect. Buyer (Promising Young Prospect as Value Currency + Matching Salary + Picks) -> Seller
            if p_b["val"] >= 60.0:
                young_prospects = sorted(
                    [
                        yp for yp in pa["players"]
                        if yp["age"] <= 24.5 and 28.0 <= yp["val"] < p_b["val"] - 10.0 and yp["sal27"] <= 18.0
                    ],
                    key=lambda x: -x["val"],
                )[:3]
                for yp in young_prospects:
                    rem_sal = max(0.0, p_b["sal27"] - yp["sal27"])
                    if rem_sal <= 3.5:
                        rem_opts = [[]]
                    else:
                        rem_opts = find_salary_matchers(
                            pa, rem_sal, exclude_ids={yp["id"]}, max_players=2, allow_core=False, prefer_expiring=True
                        )[:2]
                    for rem in rem_opts:
                        a_out = [yp] + rem
                        gap = p_b["val"] - sum(p["val"] for p in a_out)
                        for bid_prem in prems:
                            adj_gap = gap + bid_prem
                            a_picks = select_picks_to_balance(pa, profiles[b], adj_gap, max_picks=6) if adj_gap > 10.0 else []
                            b_picks = select_picks_to_balance(profiles[b], pa, -adj_gap, max_picks=6) if adj_gap < -10.0 else []
                            legs = {
                                a: {"out_players": a_out, "in_players": [p_b], "out_picks": a_picks, "in_picks": b_picks},
                                b: {"out_players": [p_b], "in_players": a_out, "out_picks": b_picks, "in_picks": a_picks},
                            }
                            deal = package_deal("2-team", legs, shakeup=(p_b["role"] == "core"))
                            if deal:
                                raw_deals.append(deal)

            # 1C. Challenge Swap & 2-for-1 Depth Retool (1 or 2 quality rotation/core players + optional balancing pick)
            core_matchers = find_salary_matchers(pa, p_b["sal27"], max_players=2, allow_core=True, prefer_expiring=False)
            # Prioritize quality multi-player depth packages alongside 1-for-1 core swaps
            quality_matchers = [
                m for m in core_matchers
                if (len(m) == 1 and m[0]["role"] == "core")
                or (len(m) == 2 and all(x["val"] >= 18.0 for x in m))
            ]
            # Also explicitly check top 2-player positive-value combos matching salary for depth retools
            if p_b["val"] >= 30.0 and pa["apron2_room"] >= -0.05:
                pos_rot = sorted(
                    [x for x in pa["players"] if x["val"] >= 18.0 and x["sal27"] < p_b["sal27"] + 5.0],
                    key=lambda x: -x["val"],
                )[:10]
                must_100 = pa["apron1_room"] < -0.05
                for i in range(len(pos_rot)):
                    for j in range(i + 1, len(pos_rot)):
                        x, y = pos_rot[i], pos_rot[j]
                        s = x["sal27"] + y["sal27"]
                        if must_100:
                            ok_s = (p_b["sal27"] - 0.05) <= s <= p_b["sal27"] + 12.0
                        else:
                            ok_s = abs(s - p_b["sal27"]) <= max(7.5, p_b["sal27"] * 0.35)
                        if ok_s:
                            quality_matchers.append([x, y])
            seen_m = set()
            dedup_m = []
            for m in quality_matchers:
                k = tuple(sorted(x["id"] for x in m))
                if k not in seen_m:
                    seen_m.add(k)
                    dedup_m.append(m)
            for a_out in dedup_m[:4]:
                gap = p_b["val"] - sum(x["val"] for x in a_out)
                a_picks = select_picks_to_balance(pa, profiles[b], gap, max_picks=6) if gap > 12.0 else []
                b_picks = select_picks_to_balance(profiles[b], pa, -gap, max_picks=6) if gap < -12.0 else []
                legs = {
                    a: {"out_players": a_out, "in_players": [p_b], "out_picks": a_picks, "in_picks": b_picks},
                    b: {"out_players": [p_b], "in_players": a_out, "out_picks": b_picks, "in_picks": a_picks},
                }
                deal = package_deal("2-team", legs, shakeup=(p_b["role"] == "core" or any(x["role"] == "core" for x in a_out)))
                if deal:
                    raw_deals.append(deal)

    # --- Archetype 2: Explicit Cap / Tax Relief Deals ---
    tax_teams = [t for t in teams if profiles[t]["tax_over"] > 1.5 or profiles[t]["apron1_room"] < 4.0]
    absorbers = [t for t in teams if profiles[t]["tax_over"] < -10.0]
    for seller in tax_teams:
        ps = profiles[seller]
        candidates = [
            p for p in ps["players"]
            if p["role"] in ("tradable", "filler", "core") and 4.5 <= p["sal27"] <= 22.0 and p["val"] <= 45.0
        ]
        for p in sorted(candidates, key=lambda x: x["val"])[:5]:
            for buyer in absorbers:
                if buyer == seller:
                    continue
                pb = profiles[buyer]
                # Try absorbing p into cap space or MLE/Room/BAE/TPE
                if p["sal27"] <= 16.8:
                    allow_first_sweetener = p["guaranteed28"] >= 15.0 or p["sal27"] >= 18.0 or ps["apron2_room"] < 2.0
                    if p["val"] < 8.0:
                        target_sweetener = min(24.0, max(10.0, -p["val"] + 10.0))
                        cand_picks = select_picks_to_balance(ps, pb, target_sweetener, max_picks=1)
                        s_picks = [
                            k for k in cand_picks
                            if k["val"] <= 26.0 and (allow_first_sweetener or k["round"] == 2)
                        ]
                        b_picks = []
                        if not s_picks and p["val"] < -2.0:
                            continue
                    else:
                        s_picks = []
                        b_picks = select_picks_to_balance(pb, ps, p["val"], max_picks=1)
                    legs = {
                        seller: {"out_players": [p], "in_players": [], "out_picks": s_picks, "in_picks": b_picks},
                        buyer: {"out_players": [], "in_players": [p], "out_picks": b_picks, "in_picks": s_picks},
                    }
                    deal = package_deal("2-team", legs, shakeup=(p["role"] == "core"))
                    if deal:
                        raw_deals.append(deal)

    # --- Archetype 3: 3-Team Coincidence-of-Wants Cycles ---
    top_edges = {t: desires[t][:6] for t in teams}
    seen_3 = set()
    for a in teams:
        for _, b, p_b in top_edges[a]:
            if b == a:
                continue
            for _, c, p_c in top_edges[b]:
                if c in (a, b):
                    continue
                sig3 = (a, b, c, p_b["id"], p_c["id"])
                if sig3 in seen_3:
                    continue
                seen_3.add(sig3)

                b_sal_gap = p_c["sal27"] - p_b["sal27"]
                b_to_c_opts = [[]]
                if b_sal_gap > 5.0:
                    b_to_c_opts = find_salary_matchers(
                        profiles[b], max(4.0, b_sal_gap - 5.0), exclude_ids={p_b["id"]}, max_players=1, allow_core=False
                    )[:2] or [[]]

                for b_extra in b_to_c_opts:
                    b_out_sal = p_b["sal27"] + sum(x["sal27"] for x in b_extra)
                    b_to_a_extra = []
                    if p_c["sal27"] > b_out_sal + 7.5 and profiles[b]["active_salary"] - b_out_sal + p_c["sal27"] > thresholds["cap"] / 1e6:
                        need_b = p_c["sal27"] - b_out_sal - 7.0
                        fill_b = [
                            p for p in profiles[b]["players"]
                            if p["id"] not in {p_b["id"]} | {x["id"] for x in b_extra}
                            and p["role"] in ("min_filler", "filler")
                            and need_b <= p["sal27"] <= need_b + 5.0
                        ]
                        if fill_b:
                            b_to_a_extra = [min(fill_b, key=lambda x: x["val"])]

                    c_sal_room = p_c["sal27"] - sum(x["sal27"] for x in b_extra)
                    target_a_sal = min(p_b["sal27"] + 2.0, max(4.0, c_sal_room - max(0.0, profiles[c]["tax_over"])))
                    a_to_c_opts = find_salary_matchers(
                        profiles[a], target_a_sal, max_players=2, allow_core=False, prefer_expiring=True
                    )[:2]

                    for a_out in a_to_c_opts:
                        c_in_sal = sum(x["sal27"] for x in b_extra) + sum(x["sal27"] for x in a_out)
                        c_new_sal = profiles[c]["active_salary"] - p_c["sal27"] + c_in_sal
                        c_to_a_extra = []
                        tax_line = thresholds["tax"] / 1e6
                        if tax_line < c_new_sal <= tax_line + 3.2:
                            mins_c = [
                                p for p in profiles[c]["players"]
                                if p["id"] != p_c["id"] and p["role"] == "min_filler" and p["sal27"] >= (c_new_sal - tax_line)
                            ]
                            if mins_c:
                                c_to_a_extra = [min(mins_c, key=lambda x: x["val"])]

                        a_gap = (p_b["val"] + sum(x["val"] for x in b_to_a_extra) + sum(x["val"] for x in c_to_a_extra)) - sum(x["val"] for x in a_out)
                        b_gap = p_c["val"] - (p_b["val"] + sum(x["val"] for x in b_extra) + sum(x["val"] for x in b_to_a_extra))

                        a_picks_to_c = select_picks_to_balance(profiles[a], profiles[c], a_gap, max_picks=6) if a_gap > 10.0 else []
                        b_picks_to_c = select_picks_to_balance(profiles[b], profiles[c], b_gap, max_picks=6) if b_gap > 12.0 else []

                        legs = {
                            a: {"out_players": a_out, "in_players": [p_b] + b_to_a_extra + c_to_a_extra, "out_picks": a_picks_to_c, "in_picks": []},
                            b: {"out_players": [p_b] + b_extra + b_to_a_extra, "in_players": [p_c], "out_picks": b_picks_to_c, "in_picks": []},
                            c: {"out_players": [p_c] + c_to_a_extra, "in_players": b_extra + a_out, "out_picks": [], "in_picks": a_picks_to_c + b_picks_to_c},
                        }
                        deal = package_deal("3-team", legs, shakeup=(p_b["role"] == "core" or p_c["role"] == "core"))
                        if deal:
                            raw_deals.append(deal)

    # Multi-bidder star auction clearing: a seller won't accept >$12M less raw value for a >=$80M star
    # when a competing CBA-legal bid from another team is already offering more on the table.
    best_seller_val = {}
    for d in raw_deals:
        for t, s in d["sides"].items():
            for op in s["out_players"]:
                if op["val"] >= 80.0:
                    pid = op["id"]
                    if pid not in best_seller_val or s["val_net"] > best_seller_val[pid]:
                        best_seller_val[pid] = s["val_net"]

    auction_deals = []
    for d in raw_deals:
        outbid = False
        for t, s in d["sides"].items():
            for op in s["out_players"]:
                if op["val"] >= 80.0 and s["val_net"] < best_seller_val.get(op["id"], -999.0) - 12.0:
                    outbid = True
                    break
            if outbid:
                break
        if not outbid:
            auction_deals.append(d)

    # Deduplicate by core_sig keeping highest (min_utility, avg_utility)
    best_by_sig = {}
    for d in auction_deals:
        sig = d["core_sig"]
        prev = best_by_sig.get(sig)
        if prev is None or (d["min_utility"], d["avg_utility"]) > (prev["min_utility"], prev["avg_utility"]):
            best_by_sig[sig] = d

    # Balanced archetype selection per team (avoid all-challenge-trade feeds!)
    all_unique = sorted(best_by_sig.values(), key=lambda x: (-x["min_utility"], -x["avg_utility"]))
    by_team_ids = defaultdict(list)
    selected_deals = {}
    archetype_caps = {"Buyer / Seller": 5, "Cap / Tax Relief": 4, "3-Team": 6, "Challenge Swap": 3}

    for t in teams:
        t_deals = [d for d in all_unique if t in d["teams"]]
        kept = []
        used_headliners = defaultdict(int)
        count_by_arch = defaultdict(int)
        for d in t_deals:
            arch = d["archetype"]
            if count_by_arch[arch] >= archetype_caps.get(arch, 4):
                continue
            in_names = tuple(sorted(p["name"] for p in d["sides"][t]["in_players"][:1]))
            if used_headliners[(arch, in_names)] >= 2:
                continue
            used_headliners[(arch, in_names)] += 1
            count_by_arch[arch] += 1
            kept.append(d)
        kept.sort(key=lambda x: (-x["min_utility"], -x["avg_utility"]))
        for d in kept:
            by_team_ids[t].append(d["id"])
            if d["id"] not in selected_deals:
                row = dict(d)
                row.pop("core_sig", None)
                selected_deals[d["id"]] = row

    return selected_deals, dict(by_team_ids)


def main():
    t0 = time.time()
    inp = load_inputs()
    profiles = build_team_profiles(inp)
    deals, by_team = generate_trades(profiles, inp["thresholds"])

    compact_profiles = {}
    for t, p in profiles.items():
        compact_profiles[t] = {
            "team": t,
            "team_name": p["team_name"],
            "projected_wins": p["projected_wins"],
            "core_age": p["core_age"],
            "win_now": p["win_now"],
            "record": p["record"],
            "net_rating": p["net_rating"],
            "active_salary": p["active_salary"],
            "tax_over": p["tax_over"],
            "apron1_room": p["apron1_room"],
            "hard_cap": p["hard_cap"],
            "s_slot": p["s_slot"],
            "first_count": p["first_count"],
            "window_eq": round(p["base_window"]["window_eq"] * 100.0, 1),
            "peak_year": p["base_window"]["peak_year"],
            "window_nets": p["base_window"]["nets"],
            "top_needs": p["top_need_labels"],
            "surplus_players": [x["name"] for x in p["players"] if x["surplus"]][:4],
        }

    payload = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "as_of": inp["as_of"],
        "season": 2027,
        "thresholds": {k: round(v / 1e6, 2) for k, v in inp["thresholds"].items()},
        "team_profiles": compact_profiles,
        "deals": list(deals.values()),
        "by_team": by_team,
    }
    OUTPUT_PATH.write_text(json.dumps(payload, separators=(",", ":")))
    elapsed = time.time() - t0
    by_arch = defaultdict(int)
    for d in deals.values():
        by_arch[d["archetype"]] += 1
    print(f"Built {len(deals)} trades {dict(by_arch)} in {elapsed:.2f}s -> {OUTPUT_PATH}")


if __name__ == "__main__":
    main()
