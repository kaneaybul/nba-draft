#!/usr/bin/env python3
"""Build dated shared-minutes game ledger and SHA-pinned config for daily asset pricing."""
from __future__ import annotations
import argparse
import csv
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

VERSION = "shared-minutes-monotonic-hurdle-v4"
HORIZON_SEASONS = 9
HORIZON_GAMES = 82 * HORIZON_SEASONS


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _load_history_meta(history_dir: Path, season: int) -> dict[int, dict[int, tuple[str, str]]]:
    """Map year -> {nba_id: (normalized_name, position)} for completed seasons < season."""
    meta: dict[int, dict[int, tuple[str, str]]] = {}
    for path in sorted(history_dir.glob("*.json")):
        if not path.stem.isdigit() or int(path.stem) >= season:
            continue
        year = int(path.stem)
        year_meta: dict[int, tuple[str, str]] = {}
        for r in json.loads(path.read_text()):
            pid = r.get("nba_id")
            if pid is None:
                continue
            name = (r.get("player_name") or "").strip().lower()
            pos = str(r.get("position") or "")
            year_meta[int(pid)] = (name, pos)
        meta[year] = year_meta
    return meta


def _prior_records_for(history: dict[int, dict[int, dict]], before_year: int, pid: int) -> list[dict]:
    records = []
    for yr in sorted(history, reverse=True):
        if yr >= before_year:
            continue
        rec = history[yr].get(pid)
        if rec is not None and rec["games"] > 0:
            records.append({"games": rec["games"], "mpg": rec["mpg"], "total": rec["impact"]})
    return records


def _gs_rates_for(
    gs_map: dict[tuple[int, str], tuple[float, float]],
    year: int,
    name: str,
) -> tuple[float | None, float | None]:
    if not name:
        return None, None
    gb, gsb = gs_map.get((year, name), (0.0, 0.0))
    gs_rate = (gsb / gb) if gb > 0 else None
    gbp, gsbp = gs_map.get((year - 1, name), (0.0, 0.0))
    prev_gs_rate = (gsbp / gbp) if gbp > 0 else gs_rate
    return gs_rate, prev_gs_rate


def fit_shared_minutes_model(
    history: dict[int, dict[int, dict]],
    meta: dict[int, dict[int, tuple[str, str]]],
    gs_map: dict[tuple[int, str], tuple[float, float]],
    as_of_year: int,
    horizons: int = HORIZON_SEASONS,
):
    """Fit pooled MonotonicMinutesEnsemble strictly on seasons completed by as_of_year."""
    import numpy as np
    from future_minutes import MonotonicMinutesEnsemble, pooled_feature_row

    X_rows: list[list[float]] = []
    y_active: list[float] = []
    y_minutes: list[float] = []
    y_mpg: list[float] = []

    for year in sorted(history):
        if year > as_of_year:
            continue
        year_rows = history[year]
        year_meta = meta.get(year, {})
        for pid, row in year_rows.items():
            if row["games"] < 5:
                continue
            prior_records = _prior_records_for(history, year, pid)
            name, pos = year_meta.get(pid, ("", ""))
            gs_rate, prev_gs_rate = _gs_rates_for(gs_map, year, name)
            for h in range(1, horizons + 1):
                target_year = year + h
                if target_year > as_of_year or target_year not in history:
                    continue
                fut = history[target_year].get(pid)
                if fut is not None and fut["games"] >= 5:
                    act = 1.0
                    mins = float(fut["games"]) * float(fut["mpg"])
                    mpg_out = float(fut["mpg"])
                elif fut is not None:
                    act = 0.0
                    mins = float(fut["games"]) * float(fut["mpg"])
                    mpg_out = float("nan")
                else:
                    act = 0.0
                    mins = 0.0
                    mpg_out = float("nan")
                X_rows.append(
                    pooled_feature_row(
                        age=row["age"],
                        yoe=row["experience"],
                        total=row["impact"],
                        games=row["games"],
                        mpg=row["mpg"],
                        horizon=h,
                        prior_records=prior_records,
                        position=pos,
                        gs_rate=gs_rate,
                        prev_gs_rate=prev_gs_rate,
                    )
                )
                y_active.append(act)
                y_minutes.append(mins)
                y_mpg.append(mpg_out)

    model = MonotonicMinutesEnsemble(random_state=615)
    model.fit(
        np.asarray(X_rows, dtype=float),
        np.asarray(y_active, dtype=float),
        np.asarray(y_minutes, dtype=float),
        np.asarray(y_mpg, dtype=float),
    )
    return model


def predict_roster_anchors(
    model,
    history: dict[int, dict[int, dict]],
    meta: dict[int, dict[int, tuple[str, str]]],
    gs_map: dict[tuple[int, str], tuple[float, float]],
    row: dict,
    season: int,
    near_gp: float,
    near_mpg: float,
    horizons: int = HORIZON_SEASONS,
):
    """Predict (gp_anchors, mpg_anchors) of length `horizons` aligned to season..season+horizons-1."""
    from future_minutes import pooled_feature_row

    pid = int(row.get("source_nba_id") or row["nba_id"])
    origin_year = season - 1
    prior = history.get(origin_year, {}).get(pid)
    name = (row.get("player_name") or "").strip().lower()
    pos = str(row.get("position") or "")

    if prior and prior["games"] >= 5:
        prior_records = _prior_records_for(history, origin_year, pid)
        hist_name, hist_pos = meta.get(origin_year, {}).get(pid, (name, pos))
        gs_rate, prev_gs_rate = _gs_rates_for(gs_map, origin_year, hist_name or name)
        base_kwargs = dict(
            age=prior["age"],
            yoe=prior["experience"],
            total=prior["impact"],
            games=prior["games"],
            mpg=prior["mpg"],
            prior_records=prior_records,
            position=hist_pos or pos,
            gs_rate=gs_rate,
            prev_gs_rate=prev_gs_rate,
        )
    else:
        prior_records = _prior_records_for(history, origin_year, pid)
        gs_rate, prev_gs_rate = None, None
        if prior_records:
            latest_yr = max(yr for yr in history if yr < origin_year and pid in history[yr] and history[yr][pid]["games"] > 0)
            hist_name, hist_pos = meta.get(latest_yr, {}).get(pid, (name, pos))
            gs_rate, prev_gs_rate = _gs_rates_for(gs_map, latest_yr, hist_name or name)
            pos = hist_pos or pos
        # Align horizon h=1 with `season` so fut_age = (row["age"] - 1) + h == row["age"] at h=1.
        base_kwargs = dict(
            age=float(row["age"]) - 1.0,
            yoe=max(0.0, float(row.get("yoe") or 0) - 1.0),
            total=float(row["total"]),
            games=near_gp,
            mpg=near_mpg,
            prior_records=prior_records,
            position=pos,
            gs_rate=gs_rate,
            prev_gs_rate=prev_gs_rate,
        )

    X_query = [pooled_feature_row(horizon=h, **base_kwargs) for h in range(1, horizons + 1)]
    _, gp_anchors, mpg_anchors = model.predict(X_query)
    return gp_anchors, mpg_anchors


def build_shared_config(repo: Path, work_dir: Path, asof: str | None = None) -> dict:
    work_dir.mkdir(parents=True, exist_ok=True)
    pool = json.loads((repo / "raw/live/player_pool.json").read_text())
    if asof is None:
        asof = pool["generated_at"][:10]
    season = int(asof[:4]) + (1 if int(asof[5:7]) >= 7 else 0)

    history_dir = repo / "frontend/public/data/v2/impact_players"
    roster_path = history_dir / f"{season}.json"
    schedule_path = repo / f"frontend/public/data/v2/team_schedules/{season}.json"
    outlook_path = repo / "frontend/public/data/injury_outlook.json"
    bref_csv = repo / "raw/bref_player_seasons.csv"

    rollout = repo / "script/frontend/shared_minutes_rollout"
    backfill_dir = repo / "script/asset_history/backfill"
    for extra in (rollout / "core/candidate", backfill_dir):
        if str(extra) not in sys.path:
            sys.path.insert(0, str(extra))
    from build_shared_roles import read_history
    from future_minutes import load_games_started_map
    from shared_minutes import project_path

    history = read_history(history_dir, season)
    meta = _load_history_meta(history_dir, season)
    gs_map = load_games_started_map(bref_csv)
    roster = json.loads(roster_path.read_text())
    model = fit_shared_minutes_model(history, meta, gs_map, as_of_year=season - 1, horizons=HORIZON_SEASONS)

    healthy_csv = work_dir / "healthy.csv"
    resolved_csv = work_dir / "resolved.csv"
    for p in (healthy_csv, resolved_csv):
        if p.exists():
            p.unlink()

    with healthy_csv.open("w", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["asof", "team", "nba_id", "game", "probability", "conditional_mpg", "forecast_version"])
        seen = set()
        for row in roster:
            if row.get("pool_status") != "roster":
                continue
            pid = int(row.get("source_nba_id") or row["nba_id"])
            if pid in seen:
                raise ValueError(f"Duplicate roster identity: {pid}")
            seen.add(pid)
            elapsed = 82 - int(row["minutes_remaining_team_games"])
            near_gp = float(row["minutes_gp_prior"])
            observed_gp = float(row.get("minutes_actual_games") or 0)
            near_mpg = float(row["minutes_mpg_prior"])
            if observed_gp:
                near_mpg = (10.0 * near_mpg + float(row["minutes_actual"])) / (10.0 + observed_gp)
            gp_anchors, mpg_anchors = predict_roster_anchors(
                model,
                history,
                meta,
                gs_map,
                row,
                season,
                near_gp,
                min(48.0, near_mpg),
                horizons=HORIZON_SEASONS,
            )
            curve = project_path(
                gp_anchors,
                mpg_anchors,
                near_gp,
                min(48.0, near_mpg),
                elapsed,
                length=HORIZON_GAMES - elapsed,
                require_right_support=False,
            )
            for idx, (prob, mpg) in enumerate(zip(curve.probability, curve.conditional_mpg), 1):
                writer.writerow([asof, row["team"], pid, idx, float(prob), float(mpg), VERSION])

    env = {**os.environ, "OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1"}
    subprocess.run(
        [
            "Rscript",
            "--vanilla",
            str(rollout / "core/candidate/allocate_shared_roles.R"),
            str(repo),
            str(healthy_csv),
            str(roster_path),
            str(schedule_path),
            str(outlook_path),
            asof,
            str(resolved_csv),
        ],
        check=True,
        env=env,
    )

    results_data = json.loads((repo / "raw/live/results.json").read_text())
    completed_by_team = {}
    for g in results_data.get("games", []):
        if g.get("is_completed") and g.get("date", "") <= asof:
            for side in ("home_team", "away_team"):
                tm = g.get(side)
                if tm:
                    completed_by_team[tm] = completed_by_team.get(tm, 0) + 1

    # Re-anchor team_game_clock if any team has a postponed/past-dated uncompleted game
    # so the shared ledger always aligns with league_player_values.py's completed-game clock.
    with resolved_csv.open(newline="") as stream:
        reader = csv.DictReader(stream)
        fieldnames = reader.fieldnames
        resolved_rows = list(reader)
    reanchored = False
    for r in resolved_rows:
        tm = r["team"]
        if tm in completed_by_team:
            expected_base = 82 * (season - 2000) + completed_by_team[tm]
            g_num = int(r["game"])
            desired_clock = expected_base + g_num - 1
            if int(float(r["team_game_clock"])) != desired_clock:
                r["team_game_clock"] = str(desired_clock)
                reanchored = True
    if reanchored:
        with resolved_csv.open("w", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=fieldnames)
            writer.writeheader()
            writer.writerows(resolved_rows)

    eligible = {}
    for r in resolved_rows:
        if int(r["game"]) != 1:
            continue
        eligible[str(int(float(r["nba_id"])))] = {
            "team": r["team"],
            "team_game_clock": int(float(r["team_game_clock"])),
        }

    config = {
        "asof": asof,
        "forecast_version": VERSION,
        "scope": "all-eligible-current-endpoints",
        "cutover_booking": "separate-method-rebase",
        "ledger": str(resolved_csv.resolve()),
        "ledger_sha256": sha256_file(resolved_csv),
        "eligible": eligible,
    }
    config_path = work_dir / "shared_native_config.json"
    config_path.write_text(json.dumps(config, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n")
    config_sha = sha256_file(config_path)

    env_path = work_dir / "env.sh"
    env_path.write_text(
        f'export NBA_SHARED_NATIVE_CONFIG="{config_path.resolve()}"\n'
        f'export NBA_SHARED_NATIVE_CONFIG_SHA256="{config_sha}"\n'
        f'export NBA_SHARED_NATIVE_ASOF="{asof}"\n'
    )
    return {
        "asof": asof,
        "season": season,
        "eligible_players": len(eligible),
        "config": str(config_path.resolve()),
        "sha256": config_sha,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, required=True)
    parser.add_argument("--work-dir", type=Path, required=True)
    parser.add_argument("--as-of", default=None)
    args = parser.parse_args()
    result = build_shared_config(args.repo.resolve(), args.work_dir.resolve(), args.as_of)
    print(json.dumps(result))


if __name__ == "__main__":
    main()
