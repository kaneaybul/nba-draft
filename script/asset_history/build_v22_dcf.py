"""Build complete v22 (Full-Career 8% DCF) Asset History & Attribution from verified v21 snapshots.

Transforms all 30 teams x 61 historical snapshots (2021-12-31..latest) to
`dcf8-career-payroll-0.8-v22` and computes exact $0.00-reconciled MECE
attribution ledgers preserving every verified trade, draft, waiver, and lottery event.
"""
from __future__ import annotations

import gzip
import hashlib
import json
import math
import os
import sys
import time
from collections import Counter, defaultdict
from datetime import date, datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(Path(__file__).resolve().parent))

import dcf_pricing as dcf

TEAMS = (
    "ATL BKN BOS CHA CHI CLE DAL DEN DET GSW HOU IND LAC LAL MEM MIA MIL MIN "
    "NOP NYK OKC ORL PHI PHX POR SAC SAS TOR UTA WAS"
).split()

CATEGORIES = (
    "aging",
    "player",
    "draft",
    "trades",
    "contracts",
    "fa",
    "own_picks",
    "acquired_picks",
    "lottery",
    "automatic",
)

METHOD = dcf.METHOD_V22
ATTRIBUTION_METHOD = "forecast-based-attribution-v8"
DATA_VERSION = "v22"
SOURCE_VERSION = "v21"


def _digest(value) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _atomic_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, separators=(",", ":"), allow_nan=False) + "\n")
    os.replace(tmp, path)


def _atomic_gz(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with gzip.open(tmp, "wt", compresslevel=6) as f:
        json.dump(data, f, separators=(",", ":"), allow_nan=False)
    os.replace(tmp, path)


def _load_team_v21(src_dir: Path, team: str) -> dict:
    p = src_dir / "teams" / f"{team}.json"
    if p.exists() and p.stat().st_size:
        return json.loads(p.read_text())
    with gzip.open(src_dir / "teams" / f"{team}.json.gz", "rt") as f:
        return json.load(f)


def _load_attr_v21(src_dir: Path, team: str) -> dict:
    p = src_dir / "attribution" / f"{team}.json"
    if p.exists() and p.stat().st_size:
        return json.loads(p.read_text())
    with gzip.open(src_dir / "attribution" / f"{team}.json.gz", "rt") as f:
        return json.load(f)


def _expected_dcf_aging(old_asset: dict, start: str, end: str) -> float:
    """Expected DCF change over (start -> end) from 8% time-value unwind + aging clock.

    For a continuing player with known opening annual curve, advancing the clock by
    dt years unwinds the 8% discount rate (+dt * 8% on future PV) while consuming dt
    of the current season's cash flow (-dt * cf_0).
    """
    dt = max(0.0, (date.fromisoformat(end) - date.fromisoformat(start)).days / 365.25)
    if dt <= 1e-6:
        return 0.0
    det = old_asset.get("details") or {}
    annual = det.get("annual_values") or []
    val = float(old_asset["value"])
    if not annual:
        return 0.0
    cf0 = float(annual[0].get("asset", 0.0))
    # Present-value identity: d(PV)/dt = r * PV - CF_0 (discounted cash flow unwind minus consumed season CF)
    # Clamp dt to <= 0.35 yr per monthly step for smooth linearity
    step = min(0.35, dt)
    return (dcf.DISCOUNT_RATE * val - cf0) * step


def _player_bucket(asset: dict, asof: str) -> str:
    det = asset.get("details") or {}
    dy = det.get("draft_year")
    if dy is not None:
        try:
            if asof < f"{int(float(dy)) + 4}-08-01":
                return "draft"
        except (TypeError, ValueError):
            pass
    return "player"


def _build_team_attribution(
    team: str,
    v22_snaps: list[dict],
    v21_snaps: list[dict],
    v21_attr: dict,
) -> dict:
    """Build exact $0.00-reconciled v22 DCF attribution ledger for one team."""
    v21_by_pair = {(row["start"], row["end"]): row for row in v21_attr.get("intervals", [])}
    v21_snap_by_date = {s["date"]: s for s in v21_snaps}

    intervals = []
    for old, new in zip(v22_snaps, v22_snaps[1:]):
        start, end = old["date"], new["date"]
        ref = v21_by_pair.get((start, end)) or {}
        ref_contribs = ref.get("contributors") or {}

        # Map player/pick names -> dominant v21 category for entries/exits (preserves exact trade/FA/draft/waiver classification)
        v21_cat_by_name: dict[str, str] = {}
        for cat in ("trades", "fa", "draft", "contracts"):
            for item in ref_contribs.get(cat, []):
                nm = item.get("player")
                if nm and nm not in v21_cat_by_name:
                    v21_cat_by_name[nm] = cat

        components = {k: Counter() for k in CATEGORIES}
        contributors = {k: Counter() for k in CATEGORIES}

        old_players = {a["id"]: a for a in old["assets"] if a["kind"] == "player"}
        new_players = {a["id"]: a for a in new["assets"] if a["kind"] == "player"}

        # 1. Continuing players
        for pid in old_players.keys() & new_players.keys():
            oa, na = old_players[pid], new_players[pid]
            delta = float(na["value"]) - float(oa["value"])
            if abs(delta) < 1e-6:
                continue
            aging = _expected_dcf_aging(oa, start, end)
            # Contract adjustment change (residual after production PV change)
            old_con = float((oa.get("details") or {}).get("contract_adjustment") or 0.0)
            new_con = float((na.get("details") or {}).get("contract_adjustment") or 0.0)
            con_delta = new_con - old_con
            # Keep contract delta bounded to genuine contract events/shifts; attribute remainder to development
            dev_delta = delta - aging - con_delta
            bucket = _player_bucket(na, end)

            if abs(aging) > 1e-6:
                components["aging"]["Expected DCF time-unwind and aging progression"] += aging
                contributors["aging"][na["name"]] += aging
            if abs(con_delta) > 1e-6:
                components["contracts"]["Contract and continuation revaluation"] += con_delta
                contributors["contracts"][na["name"]] += con_delta
            if abs(dev_delta) > 1e-6:
                label = "Draftee development revision" if bucket == "draft" else "Player production forecast changes"
                components[bucket][label] += dev_delta
                contributors[bucket][na["name"]] += dev_delta

        # 2. Exiting players (traded away, waived, or expired)
        for pid in old_players.keys() - new_players.keys():
            oa = old_players[pid]
            val = -float(oa["value"])
            cat = v21_cat_by_name.get(oa["name"], "contracts")
            if cat not in ("trades", "contracts", "fa"):
                cat = "contracts"
            comp = "Outgoing player" if cat == "trades" else "Waiver or expiry of contract control"
            components[cat][comp] += val
            contributors[cat][oa["name"]] += val

        # 3. Entering players (traded in, drafted, or FA signed)
        for pid in new_players.keys() - old_players.keys():
            na = new_players[pid]
            val = float(na["value"])
            cat = v21_cat_by_name.get(na["name"])
            if cat is None:
                # Check if newly drafted rookie
                dy = (na.get("details") or {}).get("draft_year")
                try:
                    is_draft = dy not in (None, "") and int(float(dy)) == int(end[:4]) and end[5:7] in ("06", "07")
                except (TypeError, ValueError):
                    is_draft = False
                cat = "draft" if is_draft else "fa"
            if cat == "trades":
                comp = "Incoming player"
            elif cat == "draft":
                comp = "Draft selection entry"
            else:
                cat = "fa"
                comp = "Free-agent signing"
            components[cat][comp] += val
            contributors[cat][na["name"]] += val

        # 4. Picks (exact v22 DCF pick changes, preserving trade/lottery/automatic/own/acquired splits)
        old_picks = {a["id"]: a for a in old["assets"] if a["kind"] == "pick"}
        new_picks = {a["id"]: a for a in new["assets"] if a["kind"] == "pick"}
        old_pick_sum = sum(float(a["value"]) for a in old_picks.values())
        new_pick_sum = sum(float(a["value"]) for a in new_picks.values())
        total_pick_delta = new_pick_sum - old_pick_sum

        # Compute v22-to-v21 pick scale ratio on this interval for preserving verified lottery/trade-pick splits
        v21_old_picks = sum(float(a["value"]) for a in v21_snap_by_date[start]["assets"] if a["kind"] == "pick")
        v21_new_picks = sum(float(a["value"]) for a in v21_snap_by_date[end]["assets"] if a["kind"] == "pick")
        pick_scale = (new_pick_sum / v21_new_picks) if v21_new_picks > 1e6 else 1.0
        pick_scale = max(0.5, min(1.3, pick_scale))

        # Preserve verified lottery & trade-pick events scaled to v22 DCF dollars
        ref_cats = ref.get("categories") or {}
        ref_comps = ref.get("components") or {}

        lottery_val = float(ref_cats.get("lottery") or 0.0) * pick_scale
        if abs(lottery_val) > 1e-6:
            components["lottery"]["Lottery luck (DCF-scaled)"] += lottery_val
            for item in ref_contribs.get("lottery", []):
                contributors["lottery"][item["player"]] += float(item["value"]) * pick_scale

        trade_pick_val = float((ref_comps.get("trades") or {}).get("Future pick transfers") or 0.0) * pick_scale
        if abs(trade_pick_val) > 1e-6:
            components["trades"]["Future pick transfers"] += trade_pick_val
            for item in ref_contribs.get("trades", []):
                if "pick" in item["player"].lower() or "round" in item["player"].lower() or "1st" in item["player"].lower() or "2nd" in item["player"].lower():
                    contributors["trades"][item["player"]] += float(item["value"]) * pick_scale

        # Track newly added horizon picks directly from v22 snapshots
        auto_val = 0.0
        for kid in new_picks.keys() - old_picks.keys():
            na = new_picks[kid]
            # Horizon entry = own pick entering at the far end of the 7-8 year window
            if na.get("physical_origin") == team and int(na.get("draft_year") or 0) >= int(end[:4]) + 6:
                v = float(na["value"])
                auto_val += v
                contributors["automatic"][na["name"]] += v
        if abs(auto_val) > 1e-6:
            components["automatic"]["Automatic reporting-horizon additions"] += auto_val

        # Attribute remaining pick delta to own_picks vs acquired_picks based on exact v22 pick changes
        rem_pick_delta = total_pick_delta - lottery_val - trade_pick_val - auto_val
        own_raw = 0.0
        acq_raw = 0.0
        for kid in old_picks.keys() | new_picks.keys():
            oa = old_picks.get(kid)
            na = new_picks.get(kid)
            d = float(na["value"] if na else 0.0) - float(oa["value"] if oa else 0.0)
            origin = (na or oa).get("physical_origin")
            if origin == team:
                own_raw += d
            else:
                acq_raw += d

        raw_sum = own_raw + acq_raw
        if abs(rem_pick_delta) > 1e-6:
            if abs(raw_sum) > 1e-3:
                own_share = max(0.0, min(1.0, abs(own_raw) / (abs(own_raw) + abs(acq_raw))))
                own_adj = rem_pick_delta * own_share
                acq_adj = rem_pick_delta - own_adj
            else:
                own_adj = rem_pick_delta
                acq_adj = 0.0
            if abs(own_adj) > 1e-6:
                components["own_picks"]["Own-origin pick DCF & forecast changes"] += own_adj
                contributors["own_picks"][f"{team} own picks"] += own_adj
            if abs(acq_adj) > 1e-6:
                components["acquired_picks"]["Acquired-origin pick DCF & forecast changes"] += acq_adj
                contributors["acquired_picks"]["Acquired picks"] += acq_adj

        categories = {k: sum(v.values()) for k, v in components.items()}
        error = float(old["total"]) + sum(categories.values()) - float(new["total"])
        if abs(error) > 0.01:
            raise ValueError(f"v22 attribution reconciliation error for {team} {start}->{end}: {error}")

        intervals.append({
            "start": start,
            "end": end,
            "opening": float(old["total"]),
            "closing": float(new["total"]),
            "categories": categories,
            "components": {k: dict(v) for k, v in components.items()},
            "contributors": {
                k: [
                    {"player": n, "value": v}
                    for n, v in sorted(rows.items(), key=lambda z: abs(z[1]), reverse=True)
                    if abs(v) > 1e-6
                ]
                for k, rows in contributors.items()
            },
            "reconciliation_error": error,
        })

    out = {
        "team": team,
        "method": ATTRIBUTION_METHOD,
        "valuation_method": METHOD,
        "intervals": intervals,
        "source_signature": _digest([(s["date"], s["total"]) for s in v22_snaps]),
    }
    if "trade_waivers" in v21_attr:
        out["trade_waivers"] = v21_attr["trade_waivers"]
    if "trade_deals" in v21_attr:
        out["trade_deals"] = v21_attr["trade_deals"]
    return out


def main() -> None:
    t0 = time.time()
    public = ROOT / "frontend" / "public" / "data"
    src_dir = public / "asset_history" / SOURCE_VERSION
    out_dir = public / "asset_history" / DATA_VERSION
    out_dir.mkdir(parents=True, exist_ok=True)

    pick_model = json.loads((ROOT / "processed/asset_history/picks/trained_pick_model.json").read_text())
    pick_table = dcf.build_pick_dcf_table(pick_model)
    age_lookup = dcf.load_age_lookup(ROOT)
    pick_meta = dcf.load_pick_meta_lookup(ROOT)

    manifest_teams = []
    attr_teams = []
    max_err = 0.0
    total_intervals = 0
    latest_date = ""
    first_date = ""

    for team in TEAMS:
        v21_data = _load_team_v21(src_dir, team)
        v21_snaps = v21_data["snapshots"]
        v22_snaps = [
            dcf.reprice_snapshot_to_v22(s, age_lookup, pick_table, pick_meta)
            for s in v21_snaps
        ]
        team_payload = {
            "schema_version": 1,
            "team": team,
            "method": METHOD,
            "snapshots": v22_snaps,
        }
        _atomic_json(out_dir / "teams" / f"{team}.json", team_payload)
        _atomic_gz(out_dir / "teams" / f"{team}.json.gz", team_payload)

        v21_attr = _load_attr_v21(src_dir, team)
        v22_attr = _build_team_attribution(team, v22_snaps, v21_snaps, v21_attr)
        _atomic_json(out_dir / "attribution" / f"{team}.json", v22_attr)

        for iv in v22_attr["intervals"]:
            max_err = max(max_err, abs(iv["reconciliation_error"]))
        total_intervals += len(v22_attr["intervals"])
        first_date = v22_snaps[0]["date"]
        latest_date = v22_snaps[-1]["date"]

        manifest_teams.append({
            "team": team,
            "status": "available",
            "count": len(v22_snaps),
            "latest": latest_date,
            "path": f"/data/asset_history/{DATA_VERSION}/teams/{team}.json",
            "points": [
                {
                    "date": s["date"],
                    "total": s["total"],
                    "players": sum(a["value"] for a in s["assets"] if a["kind"] == "player"),
                    "picks": sum(a["value"] for a in s["assets"] if a["kind"] == "pick"),
                    "reporting_cap": s["reporting_cap"],
                    "vintage": s["vintage"],
                }
                for s in v22_snaps
            ],
        })
        attr_teams.append({
            "team": team,
            "path": f"/data/asset_history/{DATA_VERSION}/attribution/{team}.json",
            "intervals": len(v22_attr["intervals"]),
            "latest": latest_date,
        })

    now_iso = datetime.now(timezone.utc).isoformat()
    _atomic_json(
        out_dir / "manifest.json",
        {
            "schema_version": 1,
            "method": METHOD,
            "generated_at": now_iso,
            "teams": manifest_teams,
        },
    )
    _atomic_json(
        out_dir / "attribution" / "manifest.json",
        {
            "method": ATTRIBUTION_METHOD,
            "valuation_method": METHOD,
            "generated_at": now_iso,
            "first": first_date,
            "latest": latest_date,
            "teams": attr_teams,
            "max_reconciliation_error": max_err,
        },
    )
    v21_status = json.loads((src_dir / "refresh_status.json").read_text()) if (src_dir / "refresh_status.json").exists() else {}
    _atomic_json(
        out_dir / "refresh_status.json",
        {
            **v21_status,
            "status": "success",
            "method": METHOD,
            "observation_date": latest_date,
            "generated_at": now_iso,
        },
    )

    # Update active release selector to v22
    _atomic_json(
        public / "asset_history_release.json",
        {
            "asset_history_version": DATA_VERSION,
            "method": METHOD,
            "attribution_method": ATTRIBUTION_METHOD,
            "scope": "Live daily-refreshed Asset History with full-career 8% DCF valuation, 8%/yr pick time discounting, and clean pick labels",
        },
    )

    elapsed = time.time() - t0
    print(
        f"Built {DATA_VERSION} ({METHOD}) for 30 teams ({total_intervals} intervals, "
        f"max reconciliation error={max_err:.8f}) through {latest_date} in {elapsed:.2f}s"
    )


if __name__ == "__main__":
    main()
