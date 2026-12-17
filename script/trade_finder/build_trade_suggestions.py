#!/usr/bin/env python3
"""Build bounded two- and three-team championship opportunity search."""

from __future__ import annotations

import gzip
import subprocess
import hashlib
from itertools import combinations, permutations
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

if __package__:
    from .title_model import (
        League,
        YEARS,
        forecast_errors,
        retention_fit,
        player_path,
        roster,
        PER_NET,
        DISCOUNT_RATE,
    )
else:
    from title_model import (
        League,
        YEARS,
        forecast_errors,
        retention_fit,
        player_path,
        roster,
        PER_NET,
        DISCOUNT_RATE,
    )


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

    hard_caps = {}
    for hc in cap_data.get("hard_caps", []):
        if hc.get("year") == 2027 and hc.get("team") and hc.get("hard_cap_amount"):
            hard_caps[hc["team"]] = float(hc["hard_cap_amount"])

    # Unused 2026-27 exceptions that can absorb trades under the 2023 CBA
    team_exceptions = defaultdict(list)
    for ex in cap_data.get("exceptions", []):
        if ex.get("year") != 2027 or not ex.get("team") or not ex.get("amount"):
            continue
        if ex.get("source_quality") == "projected":
            continue
        nm = str(ex.get("name") or "")
        if any(k in nm for k in ("Non-Taxpayer MLE", "Room Exception", "Bi-Annual", "Trade")):
            team_exceptions[ex["team"]].append((nm, round(float(ex["amount"]) / 1e6, 2)))
    frozen = {
        (r["team"], r["year"], r["round"])
        for r in cap_data.get("picks", [])
        if r.get("second_apron_frozen")
    }
    team_cap = {}
    for ts in cap_data.get("team_seasons", []):
        if ts.get("year") == 2027 and ts.get("team"):
            t = ts["team"]
            team_cap[t] = {
                "active_salary": float(ts.get("active_salary") or ts.get("salary_on_books") or 0.0),
                "tax_room": float(ts.get("tax_room_renounced") or ts.get("tax_room") or 0.0),
                "apron1_room": float(
                    ts.get("first_apron_room_renounced") or ts.get("first_apron_room") or 0.0
                ),
                "apron2_room": float(
                    ts.get("second_apron_room_renounced") or ts.get("second_apron_room") or 0.0
                ),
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
            "control": next(
                (
                    h
                    for h in range(1, 5)
                    if (cells.get(2027 + h) or {}).get("kind")
                    not in ("guaranteed", "player_option", "team_option", "non_guaranteed")
                ),
                5,
            ),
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

    for r in cap_data["contracts"]:
        key = (r["team"], norm_name(r.get("player_name") or ""))
        if key in contracts_by_name and r.get("row_type") == "player":
            cells = {c["year"]: c for c in r["cells"]}
            contracts_by_name[key]["obligations"] = [
                (
                    (c.get("cap_amount") or c.get("amount") or 0) / 1e6
                    if c.get("kind") in ("guaranteed", "player_option")
                    else 0.0
                )
                for c in (cells.get(y, {}) for y in range(2027, 2032))
            ]
    books = {(r["team"], r["year"]): r for r in cap_data["team_seasons"]}
    limits = {r["year"]: r["second_apron"] / 1e6 for r in cap_data["seasons"] if r.get("second_apron")}
    for t, tc in team_cap.items():
        tc["limits"] = [limits[y] for y in range(2027, 2032)]
        tc["books"] = [(books[t, 2027].get("apron_salary") or tc["active_salary"]) / 1e6] + [
            (books.get((t, y), {}).get("guaranteed_salary") or 0) / 1e6 for y in range(2028, 2032)
        ]
        tc["count"] = books[t, 2027]["roster_count"]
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

    asset_snapshots = {}
    release_path = DATA_DIR / "asset_history_release.json"
    ah_ver = (
        json.loads(release_path.read_text()).get("asset_history_version", "v22")
        if release_path.exists()
        else "v22"
    )
    as_of_date = ""
    raw_snaps_by_team = {}
    for path in sorted((DATA_DIR / "asset_history" / ah_ver / "teams").glob("*.json.gz")):
        with gzip.open(path, "rt") as f:
            d = json.load(f)
        raw_snaps_by_team[d["team"]] = d["snapshots"]
        snap = d["snapshots"][-1]
        asset_snapshots[d["team"]] = snap
        as_of_date = max(as_of_date, snap.get("date", ""))

    # Real NBA CBA 1-year re-acquisition restriction: track teams each player was on within 12 months
    reacq_cutoff = (
        f"{int(as_of_date[:4]) - 1}{as_of_date[4:]}" if len(as_of_date) >= 10 else "2025-12-15"
    )
    seen_teams_12m = defaultdict(set)
    for tm, snaps in raw_snaps_by_team.items():
        for sn in snaps:
            if sn.get("date", "") < reacq_cutoff:
                continue
            for a in sn.get("assets", []):
                if a.get("kind") == "player":
                    seen_teams_12m[a["id"]].add(tm)

    return {
        "frozen": frozen,
        "history": raw_snaps_by_team,
        "errors": forecast_errors(raw_snaps_by_team),
        "retention": retention_fit(raw_snaps_by_team),
        "as_of": as_of_date,
        "thresholds": thresholds,
        "team_cap": team_cap,
        "contracts_by_id": contracts_by_id,
        "contracts_by_name": contracts_by_name,
        "impact_by_id": impact_by_id,
        "impact_by_name": impact_by_name,
        "team_proj": team_proj,
        "pick_meta": pick_meta,
        "asset_snapshots": asset_snapshots,
        "seen_teams_12m": dict(seen_teams_12m),
    }


def build_team_profiles(inp):
    thresholds = inp["thresholds"]
    team_proj = inp["team_proj"]
    teams = sorted(inp["asset_snapshots"].keys())

    skill_means = {}
    skill_stds = {}
    for sk in SKILLS:
        vals = [float(team_proj[t].get(sk) or 0.0) for t in teams]
        m = sum(vals) / len(vals)
        v = sum((x - m) ** 2 for x in vals) / len(vals)
        skill_means[sk] = m
        skill_stds[sk] = math.sqrt(v) if v > 1e-9 else 1.0

    profiles = {}
    for t in teams:
        snap = inp["asset_snapshots"][t]
        tp = team_proj[t]
        tc = inp["team_cap"][t]

        players = []
        for a in snap["assets"]:
            if a.get("kind") != "player":
                continue
            aid = a["id"]
            nba_id = int(aid.split(":")[-1]) if aid.startswith("player:nba:") else None
            imp = (
                inp["impact_by_id"].get(nba_id) or inp["impact_by_name"].get(norm_name(a["name"])) or {}
            )
            con = (
                inp["contracts_by_id"].get((t, nba_id))
                or inp["contracts_by_name"].get((t, norm_name(a["name"])))
                or {}
            )
            sal27 = float(con.get("sal27") or imp.get("contract_cap_salary") or 0.0)
            if sal27 <= 0.1e6 or con.get("is_two_way"):
                continue

            age = float(imp.get("age") or 25.0)
            mpg = float(imp["p_mpg"] if imp.get("p_mpg") is not None else 0.0)
            off = float(imp.get("offense") or 0.0)
            defn = float(imp.get("defense") or 0.0)
            net = float(imp["total"] if imp.get("total") is not None else off + defn)
            val_m = float(a["value"]) / 1e6
            det = a.get("details") or {}
            prod_m = float(det.get("peak_production") or 0.0) / 1e6
            con_adj_m = float(det.get("contract_adjustment") or 0.0) / 1e6

            raw_pos = {p: float(imp.get(POS_KEYS[p]) or 0.0) for p in POSITIONS}
            if sum(raw_pos.values()) <= 0.01:
                raw_pos["SF"] = 1.0
            primary_pos = max(POSITIONS, key=lambda p: raw_pos[p])
            total = sum(raw_pos.values())
            pos_shares = {k: v / total for k, v in raw_pos.items()}

            p_obj = {
                "id": aid,
                "nba_id": nba_id,
                "name": a["name"],
                "team": t,
                "val": round(val_m, 2),
                "prod": round(prod_m, 2),
                "con_adj": round(con_adj_m, 2),
                "sal27": sal27 / 1e6,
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
                "net": net,
                "pos": primary_pos,
                "obligations": con.get("obligations", [0.0] * 5),
                "shares": tuple(pos_shares.values()),
                "control": con.get("control", 1),
                "prior_teams_12m": inp.get("seen_teams_12m", {}).get(aid, set()) - {t},
            }

            player_path(p_obj, imp, det, inp["errors"], inp["retention"])
            players.append(p_obj)

        players.sort(key=lambda x: -x["val"])

        inventory = []
        # Build tradeable picks with clean human-readable labels
        picks = []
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

            prob = float(a.get("holding_probability", 1.0))
            if not 2027 <= yr <= 2033 or prob <= 0:
                continue
            pm = inp["pick_meta"].get((t, yr, rnd, origin)) or {}
            # Only transfer unequivocal whole rights. A fractional claim on a
            # physical pick is not an independently assignable asset.
            desc = (pm.get("description") or "").split(" (via")[0].strip()
            clear = (
                prob == 1
                and (t, yr, rnd) not in inp["frozen"]
                and pm.get("asset_type") == "team_pick"
                and not pm.get("protection")
                and desc in (origin, "Own" if origin == t else origin)
            )
            k = dict(
                id=a["id"],
                name=a["name"],
                team=t,
                origin=origin,
                year=yr,
                round=rnd,
                val=val_m,
                prob=prob,
                asset_id=pm.get("asset_id"),
                clear=clear,
                slot=float(a.get("expected_selection_if_held") or 30),
            )
            inventory.append(k)
            if clear:
                picks.append(k)
                first_count += int(rnd == 1)
        proj_wins = float(tp.get("projected_wins") or 41.0)
        act_wins = int(tp.get("actual_wins") or 0)
        act_losses = int(tp.get("actual_losses") or 0)
        top5 = sorted(players, key=lambda x: max(x["val"], x["prod"]), reverse=True)[:5]
        core_weights = [max(10.0, p["val"]) + 0.35 * max(0.0, p["prod"]) for p in top5]
        core_age = sum(p["age"] * w for p, w in zip(top5, core_weights)) / max(1.0, sum(core_weights))
        deficits = {
            sk: round(-(float(tp.get(sk) or 0.0) - skill_means[sk]) / skill_stds[sk], 2) for sk in SKILLS
        }
        top_needs = [sk for sk, d in sorted(deficits.items(), key=lambda x: -x[1]) if d > 0.25][:3]

        active_sal = tc["active_salary"] / 1e6
        tax_line = thresholds["tax"] / 1e6
        apron1_line = thresholds["apron1"] / 1e6
        apron2_line = thresholds["apron2"] / 1e6
        tax_over = round(active_sal - tax_line, 2)
        apron1_room = round(apron1_line - active_sal, 2)
        hard_cap_m = round(tc["hard_cap"] / 1e6, 2) if tc["hard_cap"] else None
        team_net_rating = float(tp.get("total") or 0.0)
        profiles[t] = {
            "team": t,
            "team_name": tp.get("team_name", t),
            "projected_wins": round(proj_wins, 1),
            "core_age": round(core_age, 1),
            "record": f"{act_wins}-{act_losses}",
            "net_rating": team_net_rating,
            "remaining": max(0.0, 1 - (act_wins + act_losses) / 82),
            "active_salary": round(active_sal, 2),
            "tax_over": tax_over,
            "apron1_room": apron1_room,
            "apron2_room": round(apron2_line - active_sal, 2),
            "inventory": inventory,
            "books": tc["books"],
            "limits": tc["limits"],
            "count": tc["count"],
            "hard_cap": hard_cap_m,
            "exceptions": tc["exceptions"],
            "first_count": first_count,
            "deficits": deficits,
            "top_needs": top_needs,
            "top_need_labels": [SKILL_LABELS[s] for s in top_needs],
            "players": players,
            "picks": sorted(picks, key=lambda x: -x["val"]),
        }
    return profiles


def check_cba_legal(prof, out_players, in_players, thresholds):
    """Preliminary 2023 CBA salary matching, hard-cap, 1-yr re-acquisition, and exception/TPE check (in $M)."""
    for p in in_players:
        if prof["team"] in p.get("prior_teams_12m", ()):
            return False, "cba_reacquisition_1yr"
    cap = thresholds["cap"] / 1e6
    apron1 = thresholds["apron1"] / 1e6
    apron2 = thresholds["apron2"] / 1e6

    out_sal = sum(p["sal27"] for p in out_players)
    in_sal = sum(p["sal27"] for p in in_players)
    active = prof["books"][0]
    new_sal = active - out_sal + in_sal

    if abs(len(in_players) - len(out_players)) > 2:
        return False, "roster_delta"

    if prof["hard_cap"] is not None and new_sal > prof["hard_cap"] + 1e-6:
        return False, "hard_cap"

    if new_sal <= cap + 1e-6 and prof["active_salary"] + in_sal - out_sal <= cap:
        return True, "Cap Space"

    if active > apron2 + 1e-6:
        if len(out_players) > 1:
            return False, "apron2_no_aggregation"
        if in_sal > out_sal + 1e-6:
            return False, "apron2_100pct"
        return True, "2nd Apron Match"

    if active > apron1 + 1e-6:
        if in_sal > out_sal + 1e-6:
            return False, "apron1_100pct"
        return True, "1st Apron Match"

    # Non-apron over-cap: check if single incoming player fits into an unused MLE/Room/BAE/TPE
    if not out_players and len(in_players) == 1 and new_sal <= apron1 + 1e-6:
        p_sal = in_players[0]["sal27"]
        for ex_name, ex_amt in prof["exceptions"]:
            if p_sal <= ex_amt + 1e-6:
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

    if in_sal <= max_in + 1e-6:
        if in_sal > out_sal + 1e-6 and new_sal > apron1 + 1e-6:
            return False, "triggers_apron1"
        return True, "Standard Match"

    # Also allow absorbing one incoming player into an exception while matching the rest
    if len(in_players) >= 2 and new_sal <= apron1 + 1e-6 and prof["exceptions"]:
        best_ex_name, best_ex_amt = prof["exceptions"][0]
        for idx, p in enumerate(in_players):
            if p["sal27"] <= best_ex_amt + 1e-6:
                rem_in = in_sal - p["sal27"]
                if rem_in <= max_in + 1e-6:
                    return True, f"Match + {best_ex_name}"

    return False, "matching_exceeded"


def pick_legal(prof, sent, received):
    """Only credit independently confirmed, retained firsts for affected pairs."""
    if any(not k["clear"] for k in sent):
        return False
    gone = {k["id"] for k in sent}
    retained = {k["year"] for k in prof["picks"] + received if k["round"] == 1 and k["id"] not in gone}
    for k in sent:
        if k["round"] == 1 and k["year"] not in retained:
            for y in (k["year"] - 1, k["year"] + 1):
                if 2027 <= y <= 2033 and y not in retained:
                    return False
    return True


def pick_menu(p):
    # Enumerate once per team. Include pure picks, young-player deals and
    # full no-sweetener offers without assuming which team has to pay.
    first = [k for k in p["picks"] if k["round"] == 1]
    second = [k for k in p["picks"] if k["round"] == 2]
    packages = [[]] + [[k] for k in second]
    packages.extend([a, b] for a, b in combinations(second, 2))
    for size in range(1, min(6, len(first)) + 1):
        for ks in combinations(first, size):
            if pick_legal(p, list(ks), []):
                packages.append(list(ks))
                if size == 1:
                    packages.extend([ks[0], k] for k in second)
    return sorted([(sum(k["val"] for k in ks), ks) for ks in packages], key=lambda x: x[0])


def apron_ok(books, limits, favorite):
    streak = 0
    for h, (book, limit) in enumerate(zip(books, limits)):
        streak = streak + 1 if book > limit else 0
        if streak and (streak > 2 or not favorite(h)):
            return False
    return True


def amount(xs):
    return sum(x["val"] for x in xs)


def leg(outgoing, incoming, sent, received):
    return dict(out_players=outgoing, in_players=incoming, out_picks=sent, in_picks=received)


def ids(xs):
    return tuple(sorted(x["id"] for x in xs))


def player_terms(league, legs, thresholds, cache):
    """Compute the basketball effect once. Cash-equivalent pick rights
    transfer residual value and never enter the rotation a second time."""
    legs = dict(sorted(legs.items()))
    changed, books, result = {}, {}, {}
    for t, l in legs.items():
        p = league.teams[t]
        op, ip = l["out_players"], l["in_players"]
        if not 14 <= p["count"] - len(op) + len(ip) <= 15:
            return
        legal, method = check_cba_legal(p, op, ip, thresholds)
        if not legal:
            return
        result[t] = dict(cba_method=method)
    for t, l in legs.items():
        p = league.teams[t]
        op, ip = l["out_players"], l["in_players"]
        key = t, ids(op), ids(ip)
        if key not in cache:
            team = [q for q in p["players"] if q["id"] not in key[1]] + ip
            m, _, minutes = roster(team)
            m[0] += p["offset"]
            # Use the same uncertainty for both sides of the comparison.
            # A change in projection error alone must not create value.
            weight = league.weight(m, league.base[t][1])
            pay = p["books"].copy()
            delta = sum(x["sal27"] for x in ip) - sum(x["sal27"] for x in op)
            pay[0] += delta
            for h in range(1, 5):
                pay[h] += sum(x["obligations"][h] for x in ip) - sum(x["obligations"][h] for x in op)
            cache[key] = weight, pay, {x["id"]: minutes[x["id"]] for x in ip}, delta
        changed[t], books[t], mins, delta = cache[key]
        result[t].update(
            in_role_mpg=mins,
            sal_delta=delta,
            new_salary=p["active_salary"] + delta,
            ducks_tax=p["tax_over"] > 0 >= p["tax_over"] + delta,
        )
    after = league.odds(changed, legs)
    for t, l in legs.items():
        if not apron_ok(books[t], league.teams[t]["limits"], lambda h: league.favorite(t, changed, h)):
            return

        def flow(k):
            return sum(x[k] for x in l["in_players"]) - sum(x[k] for x in l["out_players"])

        court = sum(
            (after[t][h] - league.before[t][h])
            / league.rate[t][h]
            * PER_NET
            * (league.teams[t]["remaining"] if h == 0 else 1)
            / (1 + DISCOUNT_RATE) ** h
            for h in YEARS
        )
        result[t].update(
            after=after[t],
            title_delta=sum(after[t]) - sum(league.before[t]),
            court=court,
            residual=flow("residual"),
            controlled=flow("controlled"),
            val_net=flow("val"),
            gain=court + flow("residual"),
        )
    return result


def supports_price(sc, change):
    # A seller giving up title odds needs a better asset position even
    # if our estimates of post-contract control prove too conservative.
    return sc["title_delta"] > 0 or min(sc["controlled"], sc["val_net"]) + change > 0


def apply_rights(legs, terms):
    outgoing = [x for l in legs.values() for x in l["out_players"] + l["out_picks"]]
    if len(outgoing) != len(set(ids(outgoing))) or ids(outgoing) != ids(
        [x for l in legs.values() for x in l["in_players"] + l["in_picks"]]
    ):
        return
    scores = {}
    for t, l in legs.items():
        if not (l["out_players"] or l["out_picks"]) or not (l["in_players"] or l["in_picks"]):
            return
        if any(x["team"] != t for x in l["out_players"] + l["out_picks"]):
            return
        change = amount(l["in_picks"]) - amount(l["out_picks"])
        sc = terms[t].copy()
        for k in ("gain", "residual", "controlled", "val_net"):
            sc[k] += change
        # A team sacrificing economic capital needs a positive title case.
        if not supports_price(sc, 0):
            return
        scores[t] = sc
    return scores


def classify_archetype(kind, legs, t_scores):
    if kind == "3-team":
        return "3-Team"
    teams = list(legs.keys())
    if any(
        t_scores[t]["ducks_tax"] or (t_scores[t]["sal_delta"] < 0 and not legs[t]["in_players"])
        for t in teams
    ):
        return "Cap / Tax Relief"
    for t in teams:
        out_p_val = sum(max(0.0, p["val"]) for p in legs[t]["out_players"])
        out_k_val = sum(k["val"] for k in legs[t]["out_picks"])
        if out_k_val > out_p_val:
            return "Buyer / Seller"
    return "Challenge Swap"


def package(kind, legs, scores, profiles):
    teams = sorted(legs)
    sides, headline = {}, []
    shakeup = False
    signature = []
    for t in teams:
        l = legs[t]
        sc = scores[t]
        p = profiles[t]
        signature.append((t, ids(l["in_players"] + l["in_picks"])))
        incoming = sorted(l["in_players"], key=lambda x: -x["val"])
        if incoming:
            headline.append(f"{incoming[0]['name']} → {t}")
        elif l["in_picks"]:
            headline.append(f"{l['in_picks'][0]['name']} → {t}")
        shakeup |= any(x in profiles[x["team"]]["players"][:5] for x in incoming)
        side = {
            k: sc[k]
            for k in (
                "gain",
                "court",
                "residual",
                "controlled",
                "title_delta",
                "val_net",
                "ducks_tax",
                "cba_method",
                "new_salary",
                "sal_delta",
            )
        }
        side.update(
            team=t,
            projected_wins=p["projected_wins"],
            core_age=p["core_age"],
            after=[round(x, 9) for x in sc["after"]],
            reasons=[sc["cba_method"]],
        )
        for key, items in l.items():
            fields = (
                ("id", "name", "nba_id", "val", "sal27", "mpg", "net", "age", "control", "keep")
                if "players" in key
                else ("id", "name", "origin", "year", "round", "val", "asset_id")
            )
            side[key] = []
            for x in sorted(items, key=lambda y: -y["val"]):
                row = {field: x[field] for field in fields}
                row["from"] = x["team"]
                if key == "in_players":
                    row["proj_mpg"] = round(sc["in_role_mpg"].get(x["id"], 0), 1)
                side[key].append(row)
        sides[t] = side
    return dict(
        id=hashlib.sha256(repr(signature).encode()).hexdigest()[:16],
        kind=kind,
        archetype=classify_archetype(kind, legs, scores),
        shakeup=shakeup,
        teams=teams,
        headline=" · ".join(headline),
        sides=sides,
        score=math.prod(sc["gain"] for sc in scores.values()) ** (1 / len(legs)),
    )


def generate_trades(profiles, thresholds, league, as_of):
    teams = sorted(profiles)
    raw_deals, cache, seen = [], {}, set()

    for t, p in profiles.items():
        p["menu"] = pick_menu(p)
        p["market"] = {
            x["id"]: dict(name=x["name"], dcf=x["val"], bids={}, ask=None) for x in p["players"]
        }

    def package_deal(kind, legs, terms=None):
        sig = tuple((t, ids(l["in_players"] + l["in_picks"])) for t, l in sorted(legs.items()))
        if sig in seen:
            return
        seen.add(sig)
        if any(not pick_legal(profiles[t], l["out_picks"], l["in_picks"]) for t, l in legs.items()):
            return
        terms = terms or player_terms(league, legs, thresholds, cache)
        if not terms:
            return
        scores = apply_rights(legs, terms)
        if scores and all(sc["gain"] > 0 for sc in scores.values()):
            return package(kind, legs, scores, profiles)

    def negotiate(a, b, out, incoming):
        legs = {a: leg(out, incoming, [], []), b: leg(incoming, out, [], [])}
        terms = player_terms(league, legs, thresholds, cache)
        if not terms or terms[a]["gain"] + terms[b]["gain"] <= 0:
            return
        # For a fixed player route, picks shift the gains dollar for dollar.
        # The Nash product is maximal at the feasible price nearest equal gains.
        ideal = (terms[a]["gain"] - terms[b]["gain"]) / 2
        best = None
        for sender, receiver, sign in ((a, b, 1), (b, a, -1)):
            p = profiles[sender]
            for price, ks in p["menu"]:
                if price >= terms[sender]["gain"]:
                    break
                if terms[receiver]["gain"] + price <= 0:
                    continue
                gap = abs(ideal - sign * price)
                if best is not None and gap >= best[0]:
                    continue
                if not ks and (not out or not incoming):
                    continue
                if not supports_price(terms[sender], -price):
                    continue
                if not supports_price(terms[receiver], price):
                    continue
                best = gap, sender, receiver, ks
        if best:
            _, sender, receiver, ks = best
            legs[sender]["out_picks"] = legs[receiver]["in_picks"] = ks
            d = package_deal("2-team", legs, terms)
            if d:
                raw_deals.append(d)

    # A bounded 2-for-2 pass includes salary ballast on full rosters.
    # For each pair find the nearest controlled value on the other roster
    # among packages passing the inexpensive salary checks in both directions.
    pairs_by_team = {
        t: sorted(combinations(p["players"], 2), key=lambda pair: sum(q["controlled"] for q in pair))
        for t, p in profiles.items()
    }
    for a, b in permutations(teams, 2):
        if profiles[a]["count"] > 15 or profiles[b]["count"] > 15:
            continue
        for pair in pairs_by_team[a]:
            value = sum(q["controlled"] for q in pair)
            candidates = sorted(
                pairs_by_team[b],
                key=lambda other: abs(other[0]["controlled"] + other[1]["controlled"] - value),
            )
            for other in candidates:
                if (
                    check_cba_legal(profiles[a], pair, other, thresholds)[0]
                    and check_cba_legal(profiles[b], other, pair, thresholds)[0]
                ):
                    negotiate(a, b, list(pair), list(other))
                    break

    for a, pa in profiles.items():
        for b, pb in profiles.items():
            if a == b:
                continue
            for x in pb["players"]:
                sal = x["sal27"]
                if pa["count"] == 14 and pb["count"] >= 15:
                    negotiate(a, b, [], [x])
                if a < b:
                    for y in pa["players"]:
                        negotiate(a, b, [y], [x])
                if pa["count"] > 14 and pb["count"] < 15:
                    # Search salary and DCF neighbors independently.
                    pairs = sorted(
                        combinations(pa["players"], 2),
                        key=lambda pair: abs(sum(y["sal27"] for y in pair) - sal),
                    )
                    close = (
                        pairs
                        if pa["count"] > 15
                        else pairs[:6] + sorted(pairs, key=lambda pair: abs(amount(pair) - x["val"]))[:6]
                    )
                    for pair in dict.fromkeys(ids(row) for row in close):
                        negotiate(a, b, [y for y in pa["players"] if y["id"] in pair], [x])
    # Search circular swaps where the seller prefers a third roster.
    # Same-sized swaps also work when every roster is full.
    for a, pa in profiles.items():
        for b, pb in profiles.items():
            if b <= a:
                continue
            for c, pc in profiles.items():
                if c <= b:
                    continue
                for x in pa["players"]:
                    if not pb["players"] or not pc["players"]:
                        continue
                    y = min(pb["players"], key=lambda p: abs(x["sal27"] - p["sal27"]))
                    z = min(pc["players"], key=lambda p: abs(x["sal27"] - p["sal27"]))
                    for u, v in ((y, z), (z, y)):
                        loop = [(x, u), (u, v), (v, x)]
                        if any(abs(o["sal27"] - i["sal27"]) > 7.5 for o, i in loop):
                            continue
                        legs = {o["team"]: leg([o], [i], [], []) for o, i in loop}
                        deal = package_deal("3-team", legs)
                        if deal:
                            raw_deals.append(deal)
    # Run the app's own contract, routing and salary checks before any offer
    # can affect the market. Its separate DCF acceptance verdict is irrelevant.
    routed = []
    for d in raw_deals:
        sides = {
            t: {
                key: [
                    dict(nba_id=x.get("nba_id"), asset_id=x.get("asset_id"), **{"from": x["from"]})
                    for x in s[key]
                ]
                for key in ("in_players", "in_picks")
            }
            for t, s in d["sides"].items()
        }
        routed.append(dict(id=d["id"], teams=d["teams"], sides=sides))
    check = subprocess.run(
        ["node", str(Path(__file__).with_name("check_packages.mjs"))],
        input=json.dumps(dict(as_of=as_of, deals=routed)),
        stdout=subprocess.PIPE,
        text=True,
        check=True,
    )
    statuses = json.loads(check.stdout)
    valid = []
    for d in raw_deals:
        status, warnings = statuses[d["id"]]
        if status not in ("legal", "warning"):
            continue
        d["review"] = status
        d["warnings"] = warnings
        if d["kind"] == "2-team":
            for t, l in d["sides"].items():
                if len(l["out_players"]) != 1:
                    continue
                x = l["out_players"][0]
                buyer = next(u for u in d["teams"] if u != t)
                book = profiles[t]["market"][x["id"]]
                price = round(x["val"] + l["val_net"], 2)
                if d["sides"][buyer]["gain"] > 0:
                    book["bids"][buyer] = max(book["bids"].get(buyer, -math.inf), price)
                if l["gain"] > 0:
                    book["ask"] = min(book["ask"] if book["ask"] is not None else math.inf, price)
        if all(x["gain"] > 0 for x in d["sides"].values()):
            valid.append(d)
    raw_deals = valid
    # First eliminate strictly dominated terms between the same parties.
    frontier = defaultdict(list)
    for d in sorted(raw_deals, key=lambda x: (-x["score"], x["id"])):
        rivals = frontier[tuple(d["teams"])]
        if not any(
            all(r["sides"][t]["gain"] >= d["sides"][t]["gain"] for t in d["teams"]) for r in rivals
        ):
            rivals.append(d)
    # A competing destination counts only if its own best mutually improving
    # offer is available. Don't compare two offers that spend the same player
    # twice or count hypothetical bids that were rejected by the seller.
    ranked = sorted([d for ds in frontier.values() for d in ds], key=lambda d: (-d["score"], d["id"]))
    alternatives = defaultdict(list)
    for d in ranked:
        for t, s in d["sides"].items():
            for x in s["out_players"] + s["out_picks"]:
                alternatives[t, x["id"]].append(d)

    # An alternative must also be preferred by the other parties over
    # competing destinations for the same outgoing package.
    def willing(r, t):
        return all(
            not any(
                o["teams"] != r["teams"] and o["sides"][u]["gain"] > s["gain"]
                for x in s["out_players"] + s["out_picks"]
                for o in alternatives[u, x["id"]]
            )
            for u, s in r["sides"].items()
            if u != t
        )

    credible = {(r["id"], t) for r in ranked for t in r["teams"] if willing(r, t)}
    selected, by_team = {}, defaultdict(list)
    shown = set()
    featured = defaultdict(set)
    for d in ranked:
        blocked = False
        for t, s in d["sides"].items():
            options = {
                r["id"]: r
                for x in s["out_players"] + s["out_picks"]
                for r in alternatives[t, x["id"]]
                if r["teams"] != d["teams"] and (r["id"], t) in credible
            }
            best = max(options.values(), key=lambda r: r["sides"][t]["gain"], default=None)
            if best:
                s["alternative"] = dict(headline=best["headline"], gain=best["sides"][t]["gain"])
                if best["sides"][t]["gain"] > s["gain"]:
                    blocked = True
        players = tuple((t, ids(s["in_players"])) for t, s in d["sides"].items())
        if blocked or players in shown:
            continue
        shown.add(players)
        for t in d["teams"]:
            # Keep a team's page from filling up with variants of the same sale.
            side = d["sides"][t]
            anchor = max(side["out_players"] + side["out_picks"], key=lambda q: abs(q["val"]))["id"]
            if len(by_team[t]) < 12 and anchor not in featured[t]:
                featured[t].add(anchor)
                by_team[t].append(d["id"])
                selected[d["id"]] = d
    print(
        f"{len(seen)} candidates, {len(cache)} rotations, {len(raw_deals)} mutual gains, {len(ranked)} frontier"
    )
    return selected, dict(by_team)


def main():
    t0 = time.time()
    inp = load_inputs()
    profiles = build_team_profiles(inp)
    if len(profiles) != 30 or len({s["date"] for s in inp["asset_snapshots"].values()}) != 1:
        raise ValueError("Require 30 synchronized asset snapshots")
    league = League(profiles, DATA_DIR, inp.pop("history"))
    league.calibration["retention"] = inp["retention"]
    deals, by_team = generate_trades(profiles, inp["thresholds"], league, inp["as_of"])
    compact_profiles = {}
    for t, p in profiles.items():
        row = {
            k: p[k]
            for k in (
                "team",
                "team_name",
                "projected_wins",
                "core_age",
                "record",
                "net_rating",
                "active_salary",
                "tax_over",
                "apron1_room",
                "hard_cap",
                "first_count",
                "market",
            )
        }
        # Make the pick hold vs spend decision inspectable. Gains are for the
        # full transaction, never added as a separate source of pick utility.
        uses = {}
        for deal in deals.values():
            if t in deal["sides"]:
                side = deal["sides"][t]
                for k in side["out_picks"]:
                    if k["id"] not in uses or uses[k["id"]]["gain"] < side["gain"]:
                        uses[k["id"]] = dict(
                            name=k["name"], gain=side["gain"], headline=deal["headline"]
                        )
        row.update(
            before=league.before[t], top_needs=p["top_need_labels"], pick_uses=list(uses.values())
        )
        compact_profiles[t] = row
    payload = dict(
        model="title-dcf-v2",
        calibration=league.calibration,
        generated_at=datetime.now(timezone.utc).isoformat(),
        as_of=inp["as_of"],
        season=2027,
        thresholds={k: v / 1e6 for k, v in inp["thresholds"].items()},
        team_profiles=compact_profiles,
        deals=list(deals.values()),
        by_team=by_team,
    )
    tmp = OUTPUT_PATH.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, separators=(",", ":"), allow_nan=False))
    tmp.replace(OUTPUT_PATH)
    print(f"Built {len(deals)} trades in {time.time()-t0:.2f}s")


if __name__ == "__main__":
    main()
