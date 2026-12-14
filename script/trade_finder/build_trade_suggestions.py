#!/usr/bin/env python3
"""Fast Coincidence-of-Wants 2-team and 3-team NBA trade suggestion engine.

Reads already-published v21 asset valuations, cap_tracker.json, impact_players,
and team_projections, and generates CBA-legal, non-zero-sum utility trade
suggestions in ~2-5 seconds into frontend/public/data/trade_suggestions.json.
"""
from __future__ import annotations

import gzip
import json
import math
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


def norm_name(s: str) -> str:
    return "".join(ch for ch in (s or "").lower() if ch.isalnum())


def load_inputs():
    cap_data = json.loads((DATA_DIR / "cap_tracker.json").read_text())
    season_row = next(s for s in cap_data["seasons"] if s.get("year") == 2027)
    thresholds = {
        "cap": float(season_row["salary_cap"]),
        "tax": float(season_row["tax_level"]),
        "apron1": float(season_row["first_apron"]),
        "apron2": float(season_row["second_apron"]),
    }

    # Hard-capped teams
    hard_caps = {}
    for hc in cap_data.get("hard_caps", []):
        if hc.get("year") == 2027 and hc.get("team") and hc.get("hard_cap_amount"):
            hard_caps[hc["team"]] = float(hc["hard_cap_amount"])

    # Team cap summary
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
            }

    # Contracts indexed by (team, nba_id) and (team, norm_name)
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

    # Impact players (2027)
    impact_rows = json.loads((DATA_DIR / "v2" / "impact_players" / "2027.json").read_text())
    impact_by_id = {}
    impact_by_name = {}
    for r in impact_rows:
        if r.get("nba_id") is not None:
            impact_by_id[int(r["nba_id"])] = r
        impact_by_name[norm_name(r.get("player_name", ""))] = r

    # Team projections (2027 base)
    tp_rows = json.loads((DATA_DIR / "v2" / "team_projections" / "2027.json").read_text())
    team_proj = {r["team"]: r for r in tp_rows if r.get("scenario_id") == "base"}

    # v21 latest team snapshots
    v21_teams = {}
    as_of_date = ""
    for path in sorted((DATA_DIR / "asset_history" / "v21" / "teams").glob("*.json.gz")):
        with gzip.open(path, "rt") as f:
            d = json.load(f)
        snap = d["snapshots"][-1]
        v21_teams[d["team"]] = snap
        as_of_date = max(as_of_date, snap.get("date", ""))

    return {
        "as_of": as_of_date,
        "thresholds": thresholds,
        "team_cap": team_cap,
        "contracts_by_id": contracts_by_id,
        "contracts_by_name": contracts_by_name,
        "impact_by_id": impact_by_id,
        "impact_by_name": impact_by_name,
        "team_proj": team_proj,
        "v21_teams": v21_teams,
    }


def build_team_profiles(inp):
    thresholds = inp["thresholds"]
    team_proj = inp["team_proj"]
    teams = sorted(inp["v21_teams"].keys())

    # Z-score the 9 team skills across all 30 teams
    skill_means = {}
    skill_stds = {}
    for sk in SKILLS:
        vals = [float(team_proj[t].get(sk) or 0.0) for t in teams]
        m = sum(vals) / len(vals)
        v = sum((x - m) ** 2 for x in vals) / len(vals)
        skill_means[sk] = m
        skill_stds[sk] = math.sqrt(v) if v > 1e-9 else 1.0

    # Also z-score player skills across rotation players (p_mpg >= 12)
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
    all_players = {}
    all_picks = {}

    for t in teams:
        snap = inp["v21_teams"][t]
        tp = team_proj[t]
        tc = inp["team_cap"][t]

        # Build player objects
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
                continue  # skip two-ways / zero-cap-hit rights from trade engine

            age = float(imp.get("age") or 25.0)
            mpg = float(imp.get("p_mpg") or 10.0)
            off = float(imp.get("offense") or 0.0)
            defn = float(imp.get("defense") or 0.0)
            net = float(imp.get("total") or (off + defn))
            val_m = float(a["value"]) / 1e6
            det = a.get("details") or {}
            prod_m = float(det.get("peak_production") or 0.0) / 1e6
            con_adj_m = float(det.get("contract_adjustment") or 0.0) / 1e6

            pos_shares = {p: float(imp.get(POS_KEYS[p]) or 0.0) for p in POSITIONS}
            if sum(pos_shares.values()) <= 0.01:
                pos_shares["SF"] = 1.0
            primary_pos = max(POSITIONS, key=lambda p: pos_shares[p])

            skill_z = {
                sk: max(-2.5, min(2.5, (float(imp.get(sk) or 0.0) - p_sk_mean[sk]) / p_sk_std[sk]))
                for sk in SKILLS
            }

            players.append({
                "id": aid,
                "nba_id": nba_id,
                "name": a["name"],
                "team": t,
                "v21": round(val_m, 2),
                "prod": round(prod_m, 2),
                "con_adj": round(con_adj_m, 2),
                "sal27": round(sal27 / 1e6, 2),
                "sal28": round(float(con.get("sal28") or 0.0) / 1e6, 2),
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
            })

        # Build tradeable picks (exclude season-accrual 8th-year picks & tiny <$4M conditional slivers)
        picks = []
        own_2027_first_prob = 0.0
        first_count = 0
        for a in snap["assets"]:
            if a.get("kind") != "pick":
                continue
            det = a.get("details") or {}
            if det.get("accrual_weight") is not None:
                continue  # 8th-year accruing pick is not CBA-tradeable (7-year rule)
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
            picks.append({
                "id": a["id"],
                "name": a["name"],
                "team": t,
                "origin": origin,
                "year": yr,
                "round": rnd,
                "v21": round(val_m, 2),
                "prob": round(prob, 3),
                "slot": round(float(a.get("expected_selection_if_held") or 30.0), 1),
            })

        # Team posture / window classification
        proj_wins = float(tp.get("projected_wins") or 41.0)
        act_wins = int(tp.get("actual_wins") or 0)
        act_losses = int(tp.get("actual_losses") or 0)
        top3 = sorted(players, key=lambda x: x["prod"], reverse=True)[:3]
        star_age = sum(p["age"] for p in top3) / max(1, len(top3))
        young_val = sum(p["v21"] for p in players if p["age"] <= 23.5 and p["v21"] > 0)

        if proj_wins >= 49:
            window = "Contender"
        elif proj_wins >= 42:
            window = "Playoff Push"
        elif proj_wins < 34 and young_val >= 160 and star_age < 26.5:
            window = "Rebuild"
        elif young_val >= 180 and own_2027_first_prob >= 0.25:
            window = "Ascending Core"
        else:
            window = "Retool"

        # Skill deficits (positive = team is below league average -> needs this skill)
        deficits = {
            sk: round(-(float(tp.get(sk) or 0.0) - skill_means[sk]) / skill_stds[sk], 2)
            for sk in SKILLS
        }
        top_needs = [sk for sk, d in sorted(deficits.items(), key=lambda x: -x[1]) if d > 0.25][:3]

        # Positional minutes budget (to identify thin & crowded positions)
        pos_mins = {pos: 0.0 for pos in POSITIONS}
        for p in players:
            for pos in POSITIONS:
                pos_mins[pos] += p["mpg"] * p["pos_shares"][pos]
        avg_pos = sum(pos_mins.values()) / 5.0 if sum(pos_mins.values()) > 0 else 48.0
        pos_need = {pos: round((avg_pos - pos_mins[pos]) / 18.0, 2) for pos in POSITIONS}

        # Cap stress
        active_sal = tc["active_salary"] / 1e6
        tax_line = thresholds["tax"] / 1e6
        apron1_line = thresholds["apron1"] / 1e6
        apron2_line = thresholds["apron2"] / 1e6
        tax_over = round(active_sal - tax_line, 2)
        apron1_room = round(apron1_line - active_sal, 2)
        hard_cap_m = round(tc["hard_cap"] / 1e6, 2) if tc["hard_cap"] else None
        # Heuristic: CLE-like hard cap if within $1M of apron1 and over tax
        if hard_cap_m is None and 0.0 <= apron1_room <= 1.0 and tax_over > 5.0:
            hard_cap_m = round(apron1_line, 2)
        committed28 = round(sum(p["guaranteed28"] for p in players), 2)

        # Tag each player's availability role
        for p in players:
            is_rookie_gem = p["yoe"] == 0 and p["v21"] >= 45.0
            is_young_star = (p["age"] <= 21.8 and p["v21"] >= 62.0) or (p["age"] <= 23.8 and p["v21"] >= 90.0)
            is_young_allstar = p["age"] <= 26.0 and p["prod"] >= 120.0
            is_contender_mvp = window in ("Contender", "Playoff Push") and p["net"] >= 3.0 and p["v21"] >= 90.0
            is_franchise = p["v21"] >= 150.0 or (p["age"] <= 25.5 and p["v21"] >= 115.0)
            if is_rookie_gem or is_young_star or is_young_allstar or is_contender_mvp or is_franchise:
                p["role"] = "untouchable"
            elif p["v21"] >= 70.0 or (p["prod"] >= 80.0 and p["net"] >= 1.2):
                p["role"] = "core"
            elif p["v21"] >= 20.0 or p["mpg"] >= 19.0:
                p["role"] = "tradable"
            elif p["sal27"] <= 3.6:
                p["role"] = "min_filler"
            else:
                p["role"] = "filler"

            # Mark positional/window surplus (makes them easier to move)
            p["surplus"] = (
                (pos_need[p["pos"]] < -0.35 and p["role"] != "untouchable")
                or (window in ("Rebuild", "Retool") and p["age"] >= 27.5 and p["sal27"] >= 15.0)
                or (tax_over > 5.0 and p["sal27"] >= 20.0 and p["role"] != "untouchable")
            )

        profiles[t] = {
            "team": t,
            "team_name": tp.get("team_name", t),
            "window": window,
            "projected_wins": round(proj_wins, 1),
            "record": f"{act_wins}-{act_losses}",
            "net_rating": round(float(tp.get("total") or 0.0), 2),
            "star_age": round(star_age, 1),
            "active_salary": round(active_sal, 2),
            "tax_over": tax_over,
            "apron1_room": apron1_room,
            "apron2_room": round(apron2_line - active_sal, 2),
            "hard_cap": hard_cap_m,
            "committed28": committed28,
            "first_count": first_count,
            "own_2027_first_prob": round(own_2027_first_prob, 2),
            "deficits": deficits,
            "top_needs": top_needs,
            "top_need_labels": [SKILL_LABELS[s] for s in top_needs],
            "pos_need": pos_need,
            "players": sorted(players, key=lambda x: -x["v21"]),
            "picks": sorted(picks, key=lambda x: -x["v21"]),
        }
        all_players[t] = profiles[t]["players"]
        all_picks[t] = profiles[t]["picks"]

    return profiles


def check_cba_legal(prof, out_players, in_players, thresholds):
    """Exact 2023 CBA salary matching & hard-cap legality check (in $M)."""
    cap = thresholds["cap"] / 1e6
    apron1 = thresholds["apron1"] / 1e6
    apron2 = thresholds["apron2"] / 1e6

    out_sal = sum(p["sal27"] for p in out_players)
    in_sal = sum(p["sal27"] for p in in_players)
    active = prof["active_salary"]
    new_sal = active - out_sal + in_sal

    # Roster spot sanity
    if abs(len(in_players) - len(out_players)) > 2:
        return False, "roster_delta"

    # Hard cap check
    if prof["hard_cap"] is not None and new_sal > prof["hard_cap"] + 0.05:
        return False, "hard_cap"

    # Under salary cap after trade
    if new_sal <= cap + 0.05:
        return True, "cap_space"

    # 2nd apron team
    if active > apron2 + 0.05:
        if len(out_players) > 1:
            return False, "apron2_no_aggregation"
        if in_sal > out_sal + 0.05:
            return False, "apron2_100pct"
        return True, "apron2_legal"

    # 1st apron team
    if active > apron1 + 0.05:
        if in_sal > out_sal + 0.05:
            return False, "apron1_100pct"
        return True, "apron1_legal"

    # Non-apron over-cap team: 2023 CBA expanded matching
    if out_sal <= 7.5:
        max_in = 2.0 * out_sal + 0.25
    elif out_sal <= 29.0:
        max_in = out_sal + 7.5
    else:
        max_in = 1.25 * out_sal + 0.25

    if in_sal > max_in + 0.05:
        return False, "matching_exceeded"
    # Using expanded (>100%) matching cannot push team over 1st apron
    if in_sal > out_sal + 0.05 and new_sal > apron1 + 0.05:
        return False, "triggers_apron1"
    return True, "standard_matching"


def player_fit_for_team(prof, p):
    """Score how well player p addresses team prof's on-court & window needs (in $M-equivalent utility)."""
    # 9-skill alignment against team deficits
    sk_dot = sum(prof["deficits"][sk] * p["skill_z"][sk] for sk in SKILLS) / 3.0
    pos_fit = prof["pos_need"][p["pos"]] * 4.0
    mpg_scale = min(1.15, max(0.35, p["mpg"] / 28.0))
    synergy = (sk_dot * 4.5 + pos_fit) * mpg_scale

    # Window alignment
    win = prof["window"]
    win_bonus = 0.0
    if win in ("Contender", "Playoff Push"):
        win_bonus += p["net"] * 5.0
        if p["age"] <= 21.5 and p["net"] < -0.5:
            win_bonus -= 6.0
    elif win in ("Rebuild", "Ascending Core"):
        if p["age"] <= 25.5 and p["v21"] >= 30.0:
            win_bonus += 8.0 + max(0.0, (25.5 - p["age"]) * 1.8)
        elif p["age"] >= 29.0:
            win_bonus -= 9.0
    else:  # Retool
        win_bonus += p["net"] * 3.0
        if p["age"] <= 26.5:
            win_bonus += 3.0

    return synergy + win_bonus


def score_team_utility(prof, out_players, in_players, out_picks, in_picks, thresholds):
    """Compute non-zero-sum GM utility (in $M equivalents) + human-readable GM reasons."""
    tax_line = thresholds["tax"] / 1e6
    apron1_line = thresholds["apron1"] / 1e6

    raw_v21 = (
        sum(p["v21"] for p in in_players)
        + sum(k["v21"] for k in in_picks)
        - sum(p["v21"] for p in out_players)
        - sum(k["v21"] for k in out_picks)
    )

    # 1. On-court synergy & positional fit delta
    synergy_in = sum(player_fit_for_team(prof, p) for p in in_players)
    synergy_out = sum(player_fit_for_team(prof, p) for p in out_players)
    # Discount losing a surplus/crowded player
    surplus_relief = sum(5.0 for p in out_players if p["surplus"])
    synergy_delta = (synergy_in - synergy_out) * 0.65 + surplus_relief

    # 2. Pick vs. Player window alignment
    win = prof["window"]
    pick_in_val = sum(k["v21"] for k in in_picks)
    pick_out_val = sum(k["v21"] for k in out_picks)
    window_delta = 0.0
    if win in ("Contender", "Playoff Push"):
        # Contenders gladly trade picks for immediate +Net impact
        net_delta = sum(p["net"] * min(1.0, p["mpg"] / 28.0) for p in in_players) - sum(
            p["net"] * min(1.0, p["mpg"] / 28.0) for p in out_players
        )
        window_delta += net_delta * 4.5 + (pick_out_val - pick_in_val) * 0.12
    elif win in ("Rebuild", "Ascending Core"):
        window_delta += (pick_in_val - pick_out_val) * 0.12
        # Shedding expensive veteran contracts (>27yo, >$25M)
        for p in out_players:
            if p["age"] >= 27.0 and p["sal27"] >= 25.0 and p["con_adj"] < -35.0:
                window_delta += 10.0
    else:  # Retool
        # Retooling teams with zero picks love getting picks + younger rotation pieces
        if prof["first_count"] <= 4:
            window_delta += (pick_in_val - pick_out_val) * 0.14

    # 3. Own-pick return bonus (Stepien unlock + tank/pivot insurance)
    own_pick_bonus = 0.0
    returned_own = []
    for k in in_picks:
        if k["origin"] == prof["team"]:
            own_pick_bonus += k["v21"] * (0.35 if k["round"] == 1 else 0.18)
            returned_own.append(f"{k['year']} own Rd {k['round']}")

    # 4. Multi-year Cap & Tax utility
    out_sal = sum(p["sal27"] for p in out_players)
    in_sal = sum(p["sal27"] for p in in_players)
    sal_delta = in_sal - out_sal
    old_sal = prof["active_salary"]
    new_sal = old_sal + sal_delta
    cap_delta = 0.0
    ducks_tax = old_sal > tax_line and new_sal <= tax_line + 0.05
    unlocks_apron = (apron1_line - old_sal) < 3.0 and (apron1_line - new_sal) >= 7.5

    if ducks_tax:
        cap_delta += 18.0
    elif old_sal > tax_line and sal_delta < -3.0:
        cap_delta += min(12.0, -sal_delta * 1.1)
    if unlocks_apron:
        cap_delta += 11.0

    # Multi-year 2027-28 guaranteed salary relief for tight teams or cap-space preservation
    g28_delta = sum(p["guaranteed28"] for p in in_players) - sum(p["guaranteed28"] for p in out_players)
    if prof["committed28"] >= 165.0 and g28_delta < -4.0:
        cap_delta += min(14.0, -g28_delta * 0.45)
    elif prof["committed28"] <= 135.0 and g28_delta > 12.0:
        # Cap-space teams (like BKN) pay a mild opportunity cost for eating 2027 cap space
        cap_delta -= min(10.0, (g28_delta - 10.0) * 0.35)

    # 5. Consolidation bonus (turning 2+ players/picks into a single stronger starter)
    consolidation = 0.0
    best_in = max((p["net"] for p in in_players), default=-5.0)
    best_out = max((p["net"] for p in out_players), default=-5.0)
    out_count = len(out_players) + len(out_picks)
    if best_in >= best_out + 0.6 and best_in >= 1.2 and out_count >= 2 and len(in_players) == 1:
        consolidation += 10.0 if prof["first_count"] >= 7 else 6.0

    # Total non-zero-sum GM utility
    total_u = 0.72 * raw_v21 + synergy_delta + window_delta + own_pick_bonus + cap_delta + consolidation

    # Build crisp GM pitch reasons
    reasons = []
    if ducks_tax:
        reasons.append(f"Ducks luxury tax (${new_sal:.1f}M vs ${tax_line:.1f}M)")
    if unlocks_apron:
        reasons.append(f"Unlocks ${apron1_line - new_sal:.1f}M under 1st apron")
    if returned_own:
        reasons.append(f"Regains {', '.join(returned_own)}")
    if consolidation >= 6.0 and in_players:
        top_in = max(in_players, key=lambda x: x["net"])
        reasons.append(f"Consolidates into {top_in['name']} ({top_in['net']:+.1f} Net) without losing core")
    if synergy_delta >= 4.0 and in_players:
        # Find top addressed team skill
        best_sk = max(
            SKILLS,
            key=lambda sk: prof["deficits"][sk]
            * (sum(p["skill_z"][sk] for p in in_players) - sum(p["skill_z"][sk] for p in out_players)),
        )
        if prof["deficits"][best_sk] > 0.15:
            reasons.append(f"Upgrades {SKILL_LABELS[best_sk]}")
    if g28_delta <= -8.0 and not ducks_tax:
        reasons.append(f"Clears ${-g28_delta:.1f}M in 2027-28 salary")
    if raw_v21 >= 10.0:
        reasons.append(f"+${raw_v21:.1f}M net v21 asset gain")
    if not reasons:
        reasons.append("Balanced fit and asset return")

    return {
        "utility": round(total_u, 1),
        "v21_net": round(raw_v21, 1),
        "synergy": round(synergy_delta, 1),
        "cap_utility": round(cap_delta, 1),
        "own_pick_bonus": round(own_pick_bonus, 1),
        "sal_delta": round(sal_delta, 2),
        "new_salary": round(new_sal, 2),
        "ducks_tax": ducks_tax,
        "reasons": reasons[:3],
    }


def select_picks_to_balance(sender_prof, receiver_team, target_val, max_picks=2, used_ids=()):
    """Choose 0..max_picks from sender_prof to approximate target_val ($M), preferring receiver's own picks."""
    if target_val <= 8.0:
        return []
    avail = [k for k in sender_prof["picks"] if k["id"] not in used_ids]
    # Prefer returning receiver's own origin picks first, then closest single/pair
    best_combo = []
    best_err = abs(target_val)

    # Single pick candidates
    for k in avail:
        eff = k["v21"] * (1.25 if k["origin"] == receiver_team else 1.0)
        err = abs(target_val - eff) - (6.0 if k["origin"] == receiver_team else 0.0)
        if err < best_err and k["v21"] <= target_val + 22.0:
            best_err = err
            best_combo = [k]

    # Pair of picks if needed
    if max_picks >= 2 and target_val >= 28.0:
        top_avail = sorted(
            avail,
            key=lambda k: (k["origin"] != receiver_team, abs(k["v21"] - target_val * 0.55)),
        )[:12]
        for i in range(len(top_avail)):
            for j in range(i + 1, len(top_avail)):
                a, b = top_avail[i], top_avail[j]
                if a["year"] == b["year"] and a["round"] == 1 and b["round"] == 1:
                    continue
                eff = a["v21"] * (1.25 if a["origin"] == receiver_team else 1.0) + b["v21"] * (
                    1.25 if b["origin"] == receiver_team else 1.0
                )
                own_boost = 7.0 if (a["origin"] == receiver_team or b["origin"] == receiver_team) else 0.0
                err = abs(target_val - eff) - own_boost
                if err < best_err and (a["v21"] + b["v21"]) <= target_val + 24.0:
                    best_err = err
                    best_combo = [a, b]

    return best_combo


def find_salary_matchers(prof, target_sal, exclude_ids=(), max_players=2, allow_core=False):
    """Find 1-2 tradable/filler players from prof whose combined salary is close to target_sal."""
    allowed_roles = {"tradable", "filler", "min_filler"} | ({"core"} if allow_core else set())
    pool = [p for p in prof["players"] if p["id"] not in exclude_ids and p["role"] in allowed_roles]
    candidates = []

    # 1-player matches
    for p in pool:
        if abs(p["sal27"] - target_sal) <= max(7.5, target_sal * 0.45):
            candidates.append(([p], abs(p["sal27"] - target_sal) + (12.0 if p["role"] == "core" else 0.0)))

    # 2-player matches
    if max_players >= 2:
        small_pool = sorted(pool, key=lambda p: (p["role"] == "core", abs(p["sal27"] - target_sal * 0.5)))[:10]
        for i in range(len(small_pool)):
            for j in range(i + 1, len(small_pool)):
                a, b = small_pool[i], small_pool[j]
                s = a["sal27"] + b["sal27"]
                if abs(s - target_sal) <= max(7.0, target_sal * 0.35):
                    pen = 3.0 + (12.0 if a["role"] == "core" or b["role"] == "core" else 0.0)
                    candidates.append(([a, b], abs(s - target_sal) + pen))

    candidates.sort(key=lambda x: x[1])
    return [c[0] for c in candidates[:6]]


def generate_trades(profiles, thresholds):
    teams = sorted(profiles.keys())

    # Step 1: Build directed desire graph (A wants player p from B)
    desires = defaultdict(list)  # team A -> list of (fit_score, team B, player p)
    for a in teams:
        pa = profiles[a]
        for b in teams:
            if a == b:
                continue
            for p in profiles[b]["players"]:
                if p["role"] == "untouchable" or p["v21"] < 18.0 or p["mpg"] < 16.0:
                    continue
                fit = player_fit_for_team(pa, p)
                # Slight bonus if B has positional/cap/window motivation to move p
                avail_boost = 5.0 if p["surplus"] else 0.0
                score = fit + avail_boost + min(12.0, p["v21"] * 0.08)
                if score >= 8.0:
                    desires[a].append((score, b, p))
        desires[a].sort(key=lambda x: -x[0])
        desires[a] = desires[a][:14]

    raw_deals = []

    def package_deal(kind, legs, shakeup=False):
        """Validate CBA legality and non-zero-sum utility across all participating teams.

        legs: dict[team] -> dict(out_players, in_players, out_picks, in_picks)
        """
        t_scores = {}
        for t, leg in legs.items():
            legal, reason = check_cba_legal(profiles[t], leg["out_players"], leg["in_players"], thresholds)
            if not legal:
                return None
            sc = score_team_utility(
                profiles[t], leg["out_players"], leg["in_players"], leg["out_picks"], leg["in_picks"], thresholds
            )
            # Fairness guardrail: no team takes a massive raw v21 bath
            if sc["v21_net"] < -28.0:
                return None
            if sc["utility"] < (6.5 if kind == "2-team" else 7.5):
                return None
            t_scores[t] = sc

        min_u = min(sc["utility"] for sc in t_scores.values())
        avg_u = sum(sc["utility"] for sc in t_scores.values()) / len(t_scores)
        team_list = sorted(legs.keys())
        core_sig = (
            kind,
            tuple(team_list),
            tuple(
                sorted(
                    f"{t}:{max(leg['in_players'], key=lambda x: x['v21'])['name']}"
                    for t, leg in legs.items()
                    if leg["in_players"]
                )
            ),
        )
        if not core_sig[2]:
            return None

        # Format transfers cleanly for UI + Trade Machine preload
        sides = {}
        for t in team_list:
            leg = legs[t]
            sc = t_scores[t]
            sides[t] = {
                "team": t,
                "window": profiles[t]["window"],
                "in_players": [
                    {"id": p["id"], "nba_id": p["nba_id"], "name": p["name"], "from": p["team"], "v21": p["v21"], "sal27": p["sal27"], "age": p["age"], "net": p["net"]}
                    for p in leg["in_players"]
                ],
                "out_players": [
                    {"id": p["id"], "nba_id": p["nba_id"], "name": p["name"], "v21": p["v21"], "sal27": p["sal27"]}
                    for p in leg["out_players"]
                ],
                "in_picks": [
                    {"id": k["id"], "name": k["name"], "from": k["team"], "origin": k["origin"], "year": k["year"], "round": k["round"], "v21": k["v21"]}
                    for k in leg["in_picks"]
                ],
                "out_picks": [
                    {"id": k["id"], "name": k["name"], "origin": k["origin"], "year": k["year"], "round": k["round"], "v21": k["v21"]}
                    for k in leg["out_picks"]
                ],
                "v21_net": sc["v21_net"],
                "utility": sc["utility"],
                "sal_delta": sc["sal_delta"],
                "new_salary": sc["new_salary"],
                "ducks_tax": sc["ducks_tax"],
                "reasons": sc["reasons"],
            }

        # Headline
        headline_parts = []
        for t in team_list:
            top_in = sorted(legs[t]["in_players"], key=lambda x: -x["v21"])
            if top_in:
                headline_parts.append(f"{top_in[0]['name']} → {t}")
        headline = " · ".join(headline_parts[:3])

        return {
            "id": f"{kind}_{'_'.join(team_list)}_{abs(hash(core_sig)) % 1000000}",
            "kind": kind,
            "shakeup": shakeup,
            "teams": team_list,
            "headline": headline,
            "min_utility": round(min_u, 1),
            "avg_utility": round(avg_u, 1),
            "core_sig": core_sig,
            "sides": sides,
        }

    # Step 2: Generate 2-Team Deals
    seen_2 = set()
    for a in teams:
        for _, b, p_b in desires[a][:10]:
            pair_key = (a, b, p_b["id"])
            if pair_key in seen_2:
                continue
            seen_2.add(pair_key)

            # Try matching p_b with 1-2 players from A + picks
            for allow_core in (False, True):
                matchers = find_salary_matchers(profiles[a], p_b["sal27"], max_players=2, allow_core=allow_core)
                for a_out in matchers[:3]:
                    gap = p_b["v21"] - sum(p["v21"] for p in a_out)
                    a_picks, b_picks = [], []
                    if gap > 10.0:
                        a_picks = select_picks_to_balance(profiles[a], b, gap, max_picks=2)
                    elif gap < -10.0:
                        b_picks = select_picks_to_balance(profiles[b], a, -gap, max_picks=2)

                    legs = {
                        a: {"out_players": a_out, "in_players": [p_b], "out_picks": a_picks, "in_picks": b_picks},
                        b: {"out_players": [p_b], "in_players": a_out, "out_picks": b_picks, "in_picks": a_picks},
                    }
                    is_shakeup = (p_b["role"] == "core") or any(p["role"] == "core" for p in a_out)
                    deal = package_deal("2-team", legs, shakeup=is_shakeup)
                    if deal:
                        raw_deals.append(deal)

    # Step 3: Generate 3-Team Coincidence-of-Wants Cycles (A gets p_B from B, B gets p_C from C, C gets matchers+picks from A and/or B)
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

                # Does B also need to send a secondary player to C (for salary matching & C's fit)?
                b_sal_gap = p_c["sal27"] - p_b["sal27"]
                b_to_c_opts = [[]]
                if b_sal_gap > 5.0:
                    b_to_c_opts = find_salary_matchers(
                        profiles[b], max(4.0, b_sal_gap - 5.0), exclude_ids={p_b["id"]}, max_players=1, allow_core=False
                    )[:2] or [[]]

                for b_extra in b_to_c_opts:
                    # Optional small B->A filler if B is still $1-5M short of matching p_c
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
                            b_to_a_extra = [min(fill_b, key=lambda x: x["v21"])]

                    # A sends salary matchers to C (aiming near p_b's salary, and keeping C under tax if C is over tax!)
                    c_sal_room = p_c["sal27"] - sum(x["sal27"] for x in b_extra)
                    target_a_sal = min(p_b["sal27"] + 2.0, max(4.0, c_sal_room - max(0.0, profiles[c]["tax_over"])))
                    a_to_c_opts = find_salary_matchers(
                        profiles[a], target_a_sal, max_players=2, allow_core=False
                    )[:2]

                    for a_out in a_to_c_opts:
                        # Optional tax-duck minimum from C to A if C is just slightly over tax (<$3.5M)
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
                                c_to_a_extra = [min(mins_c, key=lambda x: x["v21"])]

                        # Balance picks: A -> C and B -> C
                        a_gap = (p_b["v21"] + sum(x["v21"] for x in b_to_a_extra) + sum(x["v21"] for x in c_to_a_extra)) - sum(x["v21"] for x in a_out)
                        b_gap = p_c["v21"] - (p_b["v21"] + sum(x["v21"] for x in b_extra) + sum(x["v21"] for x in b_to_a_extra))

                        a_picks_to_c = select_picks_to_balance(profiles[a], c, a_gap, max_picks=2) if a_gap > 10.0 else []
                        b_picks_to_c = select_picks_to_balance(profiles[b], c, b_gap, max_picks=2) if b_gap > 12.0 else []

                        legs = {
                            a: {
                                "out_players": a_out,
                                "in_players": [p_b] + b_to_a_extra + c_to_a_extra,
                                "out_picks": a_picks_to_c,
                                "in_picks": [],
                            },
                            b: {
                                "out_players": [p_b] + b_extra + b_to_a_extra,
                                "in_players": [p_c],
                                "out_picks": b_picks_to_c,
                                "in_picks": [],
                            },
                            c: {
                                "out_players": [p_c] + c_to_a_extra,
                                "in_players": b_extra + a_out,
                                "out_picks": [],
                                "in_picks": a_picks_to_c + b_picks_to_c,
                            },
                        }
                        is_shakeup = (p_b["role"] == "core") or (p_c["role"] == "core")
                        deal = package_deal("3-team", legs, shakeup=is_shakeup)
                        if deal:
                            raw_deals.append(deal)

    # Deduplicate by core_sig keeping highest (min_utility, avg_utility)
    best_by_sig = {}
    for d in raw_deals:
        sig = d["core_sig"]
        prev = best_by_sig.get(sig)
        if prev is None or (d["min_utility"], d["avg_utility"]) > (prev["min_utility"], prev["avg_utility"]):
            best_by_sig[sig] = d

    # Select top diverse deals per team (up to 10 2-team + 8 3-team per team)
    all_unique = sorted(best_by_sig.values(), key=lambda x: (-x["min_utility"], -x["avg_utility"]))
    by_team_ids = defaultdict(list)
    selected_deals = {}

    for t in teams:
        t_deals = [d for d in all_unique if t in d["teams"]]
        kept = []
        used_headliners = defaultdict(int)
        count_by_kind = {"2-team": 0, "3-team": 0}
        for d in t_deals:
            lim = 8 if d["kind"] == "2-team" else 8
            if count_by_kind[d["kind"]] >= lim:
                continue
            in_names = tuple(sorted(p["name"] for p in d["sides"][t]["in_players"][:1]))
            if used_headliners[(d["kind"], in_names)] >= 2:
                continue
            used_headliners[(d["kind"], in_names)] += 1
            count_by_kind[d["kind"]] += 1
            kept.append(d)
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

    # Trim team profiles for compact frontend payload
    compact_profiles = {}
    for t, p in profiles.items():
        compact_profiles[t] = {
            "team": t,
            "team_name": p["team_name"],
            "window": p["window"],
            "projected_wins": p["projected_wins"],
            "record": p["record"],
            "net_rating": p["net_rating"],
            "active_salary": p["active_salary"],
            "tax_over": p["tax_over"],
            "apron1_room": p["apron1_room"],
            "hard_cap": p["hard_cap"],
            "first_count": p["first_count"],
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
    n2 = sum(1 for d in deals.values() if d["kind"] == "2-team")
    n3 = sum(1 for d in deals.values() if d["kind"] == "3-team")
    print(f"Built {len(deals)} coincidence-of-wants trades ({n2} 2-team, {n3} 3-team) in {elapsed:.2f}s -> {OUTPUT_PATH}")


if __name__ == "__main__":
    main()
