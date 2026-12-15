"""Full-career 8% DCF valuation engine for NBA players, rookies, and draft picks (v22).

Replaces the legacy 4-year undiscounted peak4 cliff with a smooth, cliff-free
present-value sum running until career termination (~age 40) with:
- 8%/yr time discounting (applied identically to future player seasons and future picks)
- Empirical NBA aging curve beyond Year 4
- Compounding retention probability across free-agency cycles
- Seamless rookie draft-prior blending (zero draft-night discontinuity)
- Clean human-readable pick protection/swap labels
"""
from __future__ import annotations

import copy
import csv
import json
import math
import re
import unicodedata
from datetime import date
from pathlib import Path

DISCOUNT_RATE = 0.08
REPORTING_CAP = 164_961_000.0
METHOD_V22 = "dcf8-career-payroll-0.8-v22"

# Empirical replacement-floor shift (-2.61 -> -1.65 Net, matching #11-#13 bench median)
# with cap-conserving production rescale (M=1.44 keeps league total production == NBA cap).
REPLACEMENT_DELTA = 0.96
PROD_RESCALE = 1.44

# Exact infinite-regress fixed point for payroll opportunity cost:
# k = (f * alpha) / (1 + f * (1 - alpha))
# where f = 0.612 (empirical 2026-27 discretionary fill above salary floor)
# and alpha = 0.858 (empirical paid-veteran production / salary).
FILL_RATE_F = 0.612
MARKET_ALPHA = 0.858
K_PAYROLL = (FILL_RATE_F * MARKET_ALPHA) / (1.0 + FILL_RATE_F * (1.0 - MARKET_ALPHA))  # ~0.4833


def _norm_name(name: str) -> str:
    s = unicodedata.normalize("NFKD", str(name or "")).encode("ascii", "ignore").decode().lower()
    s = re.sub(r"[.,]", " ", s).strip()
    s = re.sub(r"\s+(jr|sr|ii|iii|iv|v)$", "", s).strip()
    return re.sub(r"[^a-z0-9]", "", s)


def aging_multiplier(age: float) -> float:
    """Smooth empirical NBA annual production ratio from age -> age + 1."""
    if age < 22.0:
        return 1.07
    if age < 24.0:
        return 1.035
    if age < 26.5:
        return 1.005
    if age < 29.0:
        return 0.975
    if age < 31.5:
        return 0.935
    if age < 34.0:
        return 0.875
    if age < 36.5:
        return 0.78
    if age < 39.0:
        return 0.65
    return 0.45


def retention_decay(age: float, is_star: bool) -> float:
    """Annual compounding team-control / incumbent retention survival beyond Year 4."""
    if age <= 25.0:
        return 0.94
    return 0.89 if is_star else 0.83


def load_age_lookup(repo: Path) -> dict:
    """Build exact (season, player_key) -> age and player_key -> birth_year lookup from repo data."""
    birth_year_by_name: dict[str, float] = {}
    birth_year_by_id: dict[str, float] = {}

    # 1. Historical Basketball-Reference player seasons (authoritative age by season)
    bref_path = repo / "raw" / "bref_player_seasons.csv"
    if bref_path.exists():
        with bref_path.open() as f:
            for row in csv.DictReader(f):
                age_raw = row.get("age")
                yr_raw = row.get("year")
                if not age_raw or not yr_raw:
                    continue
                try:
                    by = float(yr_raw) - float(age_raw)
                except ValueError:
                    continue
                nk = _norm_name(row.get("player_name", ""))
                if nk:
                    birth_year_by_name[nk] = by

    # 2. Live player pool / impact projections (current 2027 rookies & active roster)
    for rel in (
        "raw/live/player_pool.json",
        "processed/livedata/impactrefresh/player_impact.json",
        "frontend/public/data/player_impact.json",
    ):
        p = repo / rel
        if not p.exists():
            continue
        try:
            data = json.loads(p.read_text())
        except Exception:
            continue
        rows = data.get("players") if isinstance(data, dict) else data
        if not isinstance(rows, list):
            rows = data.get("rows", []) if isinstance(data, dict) else []
        for r in rows:
            if not isinstance(r, dict):
                continue
            age = r.get("age")
            yr = r.get("year") or r.get("season") or 2027
            if age is None:
                continue
            try:
                by = float(yr) - float(age)
            except (TypeError, ValueError):
                continue
            nk = _norm_name(r.get("player_name") or r.get("name") or "")
            if nk:
                birth_year_by_name[nk] = by
            pid = r.get("nba_id") or r.get("id")
            if pid is not None:
                birth_year_by_id[str(pid)] = by

    return {"by_name": birth_year_by_name, "by_id": birth_year_by_id}


def estimate_player_age(asset: dict, asof: str, age_lookup: dict) -> float:
    """Resolve a player's age on `asof` (YYYY-MM-DD) using live/bref records or draft-year fallback."""
    d = date.fromisoformat(asof)
    season_year = d.year + (1 if d.month >= 7 else 0)
    aid = str(asset.get("id") or "")
    if aid.startswith("player:nba:"):
        pid = aid.split(":")[-1]
        if pid in age_lookup["by_id"]:
            return max(18.5, min(44.0, season_year - age_lookup["by_id"][pid]))
    nk = _norm_name(asset.get("name", ""))
    if nk in age_lookup["by_name"]:
        return max(18.5, min(44.0, season_year - age_lookup["by_name"][nk]))
    det = asset.get("details") or {}
    dy = det.get("draft_year")
    if dy is not None:
        try:
            return max(19.0, min(42.0, season_year - float(dy) + 19.5))
        except (TypeError, ValueError):
            pass
    return 25.0


def build_pick_dcf_table(pick_model: dict, r: float = DISCOUNT_RATE) -> dict[int, dict]:
    """Compute draft-night full-career 8% DCF value & ratio for draft slots 1..60.

    Matches the exact same aging, compounding retention, and 8% discounting
    applied to active players so a pick converts to a rookie with zero cliff.
    """
    curve = {int(row["pick"]): row for row in pick_model.get("pick_curve", [])}
    table: dict[int, dict] = {}
    for slot in range(1, 61):
        row = curve.get(slot)
        if not row:
            continue
        v21_quote = float(row.get("quote") or 0.0)
        peak_prod = float(row.get("peak_production_quote") or 0.0)
        # Estimate Year 0..3 annual asset curve from trained pick curve
        # Top picks ramp smoothly across rookie scale (4 yrs); 2nds are flatter/smaller
        cum_prod = float(row.get("cumulative_production_quote") or peak_prod * 0.72)
        annual_cost = row.get("annual_full_rookie_scale_reporting_dollars") or []
        paid_frac = row.get("annual_paid_cost_fraction") or []
        if len(annual_cost) == 4 and len(paid_frac) == 4:
            costs = [float(c) * float(w) for c, w in zip(annual_cost, paid_frac)]
        else:
            exp_sal = float(row.get("expected_salary") or 0.0)
            costs = [exp_sal / 4.0] * 4

        # Typical rookie production ramp across Years 1..4 summing to cum_prod,
        # re-baselined to the exact same empirical -1.65 Net replacement floor & 1.44x cap rescale
        # (using Jensen-corrected expected active minutes so bust outcomes don't over-deduct hits).
        ramp = [0.16, 0.24, 0.29, 0.31]
        min_ramp = [0.80, 0.95, 1.08, 1.17]
        exp_mins = 2050.0 * math.exp(-0.042 * (slot - 1))
        prods = []
        for p_old, mr in zip([cum_prod * w for w in ramp], min_ramp):
            dpt = 7_350_000.0 * (exp_mins * mr / 2000.0)
            deduct = min(p_old * 0.55, REPLACEMENT_DELTA * dpt)
            prods.append(max(0.0, p_old - deduct) * PROD_RESCALE)
        assets_03 = [max(0.0, (1.0 + K_PAYROLL) * p - K_PAYROLL * c) for p, c in zip(prods, costs)]

        # Years 0..3 discounted at 8%
        dcf_03 = sum(a / ((1.0 + r) ** i) for i, a in enumerate(assets_03))

        # Years 4..career_end (starting at age ~23.5 after 4 rookie years)
        last_prod = prods[-1]
        # Bird-rights market ratio in Year 4+ (~0.62 for lottery/star upside, ~0.50 for late picks)
        bird_ratio = 0.65 if slot <= 14 else (0.58 if slot <= 30 else 0.50)
        is_star = last_prod >= 22_000_000.0
        cur_prod = last_prod
        cur_surv = 1.0
        cur_age = 23.5
        t = 4
        tail_pv = 0.0
        while cur_age <= 40.0 and t <= 18:
            cur_prod *= aging_multiplier(cur_age)
            cur_surv *= retention_decay(cur_age, is_star)
            pv_t = max(0.0, cur_prod * bird_ratio * cur_surv) / ((1.0 + r) ** t)
            if pv_t < 150_000.0:
                break
            tail_pv += pv_t
            cur_age += 1.0
            t += 1

        dcf_night = max(0.0, dcf_03 + tail_pv)
        ratio = (dcf_night / v21_quote) if v21_quote > 100_000.0 else 1.0
        table[slot] = {
            "slot": slot,
            "v21_quote": v21_quote,
            "dcf_night": dcf_night,
            "ratio": ratio,
        }
    return table


def pick_time_discount(draft_year: int, asof: str, r: float = DISCOUNT_RATE) -> float:
    """Discount factor (1 + r)^(-years_to_draft) relative to June 25 of draft_year."""
    d = date.fromisoformat(asof)
    draft_night = date(int(draft_year), 6, 25)
    years_to_draft = max(0.0, (draft_night - d).days / 365.25)
    return 1.0 / ((1.0 + r) ** years_to_draft)


def format_clean_pick_name(asset: dict, pick_meta_lookup: dict | None = None) -> str:
    """Replace awkward 'round1 · conditional entitlement' labels with clean human-readable pick names."""
    yr = asset.get("draft_year")
    origin = asset.get("physical_origin")
    rnd = asset.get("round")
    if not (yr and origin and rnd):
        return asset.get("name", "")
    rnd_s = "1st" if int(rnd) == 1 else "2nd"
    chance = float(asset.get("holding_probability") or 1.0)
    det = asset.get("details") or {}
    accrual = det.get("accrual_weight")
    base = f"{int(yr)} {origin} {rnd_s}"

    qualifier = ""
    if pick_meta_lookup:
        owner = asset.get("_owner")
        pm = (
            pick_meta_lookup.get((owner, int(yr), int(rnd), origin))
            or pick_meta_lookup.get((owner, int(yr), int(rnd)))
        )
        if pm:
            prot = str(pm.get("protection") or "").strip()
            atype = str(pm.get("asset_type") or "").lower()
            raw = str(pm.get("label") or "").lower()
            if prot and prot.lower() not in ("unprotected", "none", ""):
                qualifier = prot
            elif "most" in raw or "most_favorable" in atype:
                qualifier = "most fav. swap"
            elif "least" in raw or "least_favorable" in atype:
                qualifier = "least fav. pool"
            elif "swap" in atype or "swap" in raw:
                qualifier = "swap rights"

    if not qualifier and chance < 0.999999:
        qualifier = f"swap/prot. · {chance * 100:.0f}%"

    parts = [base]
    if qualifier:
        parts.append(f"({qualifier})")
    name = " ".join(parts)
    if accrual is not None and float(accrual) < 0.999999:
        name += " · season accrual"
    return name


def load_pick_meta_lookup(repo: Path) -> dict:
    """Load pick_assets.json protection/swap metadata keyed by (team, year, round[, origin])."""
    path = repo / "frontend" / "public" / "data" / "pick_assets.json"
    if not path.exists():
        return {}
    raw = json.loads(path.read_text())
    rows = raw.get("rows", raw) if isinstance(raw, dict) else raw
    lookup = {}
    for r in rows:
        if not isinstance(r, dict):
            continue
        tm = r.get("team")
        yr = r.get("draft_year")
        rnd = r.get("round")
        if not (tm and yr and rnd):
            continue
        lookup[(tm, int(yr), int(rnd))] = r
        for orig in (r.get("origin_team"), r.get("physical_origin")):
            if orig:
                lookup[(tm, int(yr), int(rnd), orig)] = r
    return lookup


def price_pick_dcf(
    asset: dict,
    asof: str,
    pick_table: dict[int, dict],
    pick_meta_lookup: dict | None = None,
    owner: str | None = None,
    r: float = DISCOUNT_RATE,
) -> dict:
    """Reprice a single pick asset to full-career 8% DCF + 8%/yr time discounting + clean label."""
    out = copy.deepcopy(asset)
    if owner:
        out["_owner"] = owner
    yr = out.get("draft_year")
    if yr is not None:
        slot = int(round(float(out.get("expected_selection_if_held") or (15 if out.get("round") == 1 else 45))))
        slot = max(1, min(60, slot))
        slot_ratio = pick_table.get(slot, {}).get("ratio", 1.0)
        df = pick_time_discount(int(yr), asof, r)
        mult = slot_ratio * df
        old_val = float(out["value"])
        new_val = old_val * mult
        out["value"] = new_val
        det = out.setdefault("details", {})
        if "endpoint_production" in det:
            det["endpoint_production"] = float(det["endpoint_production"]) * mult
        if "contract_adjustment" in det:
            det["contract_adjustment"] = float(det["contract_adjustment"]) * mult
        det["dcf"] = {
            "rate": r,
            "time_discount": round(df, 5),
            "slot_dcf_ratio": round(slot_ratio, 4),
            "v21_value": old_val,
        }
        out["name"] = format_clean_pick_name(out, pick_meta_lookup)
    out.pop("_owner", None)
    return out


def price_player_dcf(
    asset: dict,
    asof: str,
    age: float,
    pick_table: dict[int, dict],
    reporting_cap: float = REPORTING_CAP,
    r: float = DISCOUNT_RATE,
) -> dict:
    """Reprice a player asset from v21 peak4 to full-career 8% DCF with seamless rookie prior blending."""
    out = copy.deepcopy(asset)
    det = out.setdefault("details", {})
    annual = det.get("annual_values") or []
    old_val = float(out["value"])

    # Dormant unsigned draft rights (no annual path): scale by slot DCF ratio on draft night
    if not annual:
        slot = det.get("draft_slot")
        if slot is not None:
            s_int = max(1, min(60, int(round(float(slot)))))
            ratio = pick_table.get(s_int, {}).get("ratio", 1.0)
            out["value"] = old_val * ratio
            if "peak_production" in det and det["peak_production"] is not None:
                det["peak_production"] = float(det["peak_production"]) * ratio
            if "contract_adjustment" in det and det["contract_adjustment"] is not None:
                det["contract_adjustment"] = float(det["contract_adjustment"]) * ratio
            det["dcf"] = {"rate": r, "mode": "unsigned_draft_right", "ratio": round(ratio, 4), "v21_value": old_val}
        return out

    # 1. Re-baseline annual production to empirical #11-#13 replacement floor (-1.65 Net, cap-conserved)
    # and apply exact fixed-point payroll opportunity cost K_PAYROLL (~0.483), discounted at 8%/yr.
    ab_map = {int(r["season"]): r for r in ((det.get("aging_basis") or {}).get("annual") or [])}
    yrs04_pv = 0.0
    yrs04_prod_pv = 0.0
    rebased_annual = []
    for i, row in enumerate(annual):
        yr = int(row["season"])
        exp = float(row.get("exposure", 1.0)) if i == 0 else 1.0
        p_old = float(row.get("production", 0.0))
        a_old = float(row.get("asset", 0.0))
        # Recover exact implied salary/cost from v21: a_old = 1.8*p_old - 0.8*c_old
        c_old = (1.8 * p_old - a_old) / 0.8
        ab_r = ab_map.get(yr)
        dpt = float(ab_r["dollars_per_total"]) if ab_r else (p_old / 3.0 if p_old > 0 else 0.0)
        p_new = max(0.0, p_old - REPLACEMENT_DELTA * dpt) * PROD_RESCALE if p_old > 0 else p_old
        if p_old == 0.0 and a_old == 0.0:
            cf = 0.0
        else:
            cf = (1.0 + K_PAYROLL) * p_new - K_PAYROLL * c_old
        rebased_annual.append({"season": yr, "production": p_new, "asset": cf, "exposure": row.get("exposure", 1.0)})
        df = 1.0 / ((1.0 + r) ** i)
        yrs04_pv += cf * exp * df
        yrs04_prod_pv += p_new * exp * df

    det["annual_values"] = rebased_annual

    # 2. Years 5..career_end (smooth aging + compounding retention until age 40 or PV < $150K)
    last_prod = float(rebased_annual[-1].get("production", 0.0))
    last_asset = max(0.0, float(rebased_annual[-1].get("asset", 0.0)))
    bird_ratio = min(1.05, max(0.45, last_asset / max(1_000_000.0, last_prod))) if last_prod > 1_000_000.0 else 0.55
    is_star = last_prod >= 30_000_000.0

    cur_prod = last_prod
    cur_surv = 1.0
    cur_age = age + float(len(rebased_annual) - 1)
    t = len(rebased_annual)
    tail_pv = 0.0
    tail_prod_pv = 0.0
    while cur_age <= 40.0 and t <= 18:
        cur_prod *= aging_multiplier(cur_age)
        cur_surv *= retention_decay(cur_age, is_star)
        df = 1.0 / ((1.0 + r) ** t)
        pv_t = max(0.0, cur_prod * bird_ratio * cur_surv) * df
        if pv_t < 150_000.0:
            break
        tail_pv += pv_t
        tail_prod_pv += max(0.0, cur_prod * cur_surv) * df
        cur_age += 1.0
        t += 1

    raw_nba_dcf = yrs04_pv + tail_pv
    raw_prod_dcf = yrs04_prod_pv + tail_prod_pv

    # 3. Seamless rookie draft-prior blend (uses exact same draft-night DCF value as pick_table!)
    cal = det.get("path_calibration") or {}
    nba_weight = 1.0
    prior_dcf = None
    if cal.get("status") == "priced" and cal.get("nba_weight") not in (None, "") and det.get("draft_slot") not in (None, ""):
        w = float(cal["nba_weight"])
        if 0.0 <= w < 0.999:
            nba_weight = w
            s_int = max(1, min(60, int(round(float(det["draft_slot"])))))
            cap_scale = reporting_cap / REPORTING_CAP
            prior_dcf = pick_table.get(s_int, {}).get("dcf_night", old_val) * cap_scale
            dcf_val = nba_weight * raw_nba_dcf + (1.0 - nba_weight) * prior_dcf
            dcf_prod = nba_weight * raw_prod_dcf + (1.0 - nba_weight) * (prior_dcf * 0.72)
        else:
            dcf_val = raw_nba_dcf
            dcf_prod = raw_prod_dcf
    else:
        dcf_val = raw_nba_dcf
        dcf_prod = raw_prod_dcf

    out["value"] = dcf_val
    det["peak_production"] = dcf_prod
    det["contract_adjustment"] = dcf_val - dcf_prod
    det["dcf"] = {
        "rate": r,
        "age": round(age, 1),
        "yrs04_pv": round(yrs04_pv, 2),
        "tail_pv": round(tail_pv, 2),
        "nba_weight": round(nba_weight, 4),
        "prior_dcf": round(prior_dcf, 2) if prior_dcf is not None else None,
        "v21_value": round(old_val, 2),
    }
    return out


def reprice_snapshot_to_v22(
    snapshot: dict,
    age_lookup: dict,
    pick_table: dict[int, dict],
    pick_meta_lookup: dict | None = None,
    r: float = DISCOUNT_RATE,
) -> dict:
    """Reprice an entire team snapshot from v21 peak4 to v22 full-career 8% DCF."""
    snap = copy.deepcopy(snapshot)
    asof = snap["date"]
    team = snap["team"]
    cap = float(snap.get("reporting_cap") or REPORTING_CAP)

    new_assets = []
    for a in snap.get("assets", []):
        if a.get("kind") == "player":
            age = estimate_player_age(a, asof, age_lookup)
            new_assets.append(price_player_dcf(a, asof, age, pick_table, reporting_cap=cap, r=r))
        elif a.get("kind") == "pick":
            new_assets.append(price_pick_dcf(a, asof, pick_table, pick_meta_lookup, owner=team, r=r))
        else:
            new_assets.append(a)

    snap["assets"] = new_assets
    snap["total"] = sum(float(a["value"]) for a in new_assets)
    snap["method"] = METHOD_V22
    return snap
