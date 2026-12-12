"""Forecast future rotation MPG and expected minutes from completed seasons.

Uses a pooled monotonic hurdle + direct-minutes ensemble across horizons:
  expected_minutes = 0.5 * P(active) * E[minutes | active] + 0.5 * E[minutes]
and derives consistent (games, mpg) anchors where games * mpg == expected_minutes.
Horizon is left unconstrained so young players (age 19-23) can ramp up naturally,
while post-26 age is monotonically non-increasing and talent/role/starter-pedigree
features are monotonically non-decreasing.
"""
from __future__ import annotations

import csv
import json
import math
import shutil
import sys
from pathlib import Path

FORECAST_FILE = 'direct_future_minutes.json'
HORIZONS = range(1, 6)
MAX_GAMES = 82.0
MAX_MPG = 38.0
MIN_COND_MPG = 5.0
MAX_ANNUAL_MINUTES = MAX_GAMES * MAX_MPG

# Monotonic constraints matching pooled_feature_row (28 features):
#   0:horizon (0: unconstrained so young players can ramp up)
#   1:fut_age_under_25 (0), 2:fut_age_over_29 (-1), 3:fut_age_over_32 (-1), 4:fut_age_over_35 (-1)
#   5:total (+1), 6:avg2_total (+1), 7:avg3_total (+1)
#   8:mpg (+1), 9:role_mpg (+1), 10:best_hist_mpg (+1), 11:lag1_mpg (+1)
#   12:games_shrunk (+1), 13:avg2_games_shrunk (+1), 14:best_hist_games (+1)
#   15:role_minutes (+1), 16:gs_rate (+1), 17:prev_gs_rate (+1)
#   18:yoe (0), 19:pos_C (0), 20:pos_G (0), 21:delta_total (0), 22:role_trend (0)
#   23:vet_decay_x_low_talent (-1), 24:horizon_x_low_talent (-1),
#   25:horizon_x_age_over_29 (-1), 26:young_x_talent (+1), 27:horizon_x_star_retention (+1)
MONO_MINUTES = [
    0, 0, -1, -1, -1,
    +1, +1, +1,
    +1, +1, +1, +1,
    +1, +1, +1,
    +1, +1, +1,
    0, 0, 0, 0, 0,
    -1, -1, -1, +1, +1,
]
MONO_MPG = [
    0, 0, -1, -1, -1,
    +1, +1, +1,
    +1, +1, +1, +1,
    0, 0, 0,
    0, +1, +1,
    0, 0, 0, 0, 0,
    -1, -1, -1, +1, +1,
]


def _clamp(value: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, float(value)))


def _sigmoid_scalar(value: float) -> float:
    return 1.0 / (1.0 + math.exp(-_clamp(value, -20.0, 20.0)))


def load_games_started_map(bref_csv: Path) -> dict[tuple[int, str], tuple[float, float]]:
    """Map (season, normalized lowercase name) -> (games, games_started) from BRef."""
    gs_map: dict[tuple[int, str], tuple[float, float]] = {}
    if not bref_csv.is_file():
        return gs_map
    with bref_csv.open(newline='', encoding='utf-8') as stream:
        for row in csv.DictReader(stream):
            g_raw = row.get('games')
            gs_raw = row.get('games_started')
            y_raw = row.get('year')
            if not g_raw or not gs_raw or not y_raw:
                continue
            try:
                year = int(y_raw)
                games = float(g_raw)
                gs = float(gs_raw)
            except ValueError:
                continue
            name = (row.get('player_name') or '').strip().lower()
            if not name or games <= 0:
                continue
            key = (year, name)
            if key not in gs_map or games > gs_map[key][0]:
                gs_map[key] = (games, gs)
    return gs_map


def _games_started_from_panel(panel) -> dict[tuple[int, str], tuple[float, float]]:
    gs_map: dict[tuple[int, str], tuple[float, float]] = {}
    for (year, _), row in getattr(panel, 'bref', {}).items():
        g_raw = row.get('games')
        gs_raw = row.get('games_started')
        if not g_raw or not gs_raw:
            continue
        try:
            games = float(g_raw)
            gs = float(gs_raw)
        except ValueError:
            continue
        name = (row.get('player_name') or '').strip().lower()
        if not name or games <= 0:
            continue
        key = (year, name)
        if key not in gs_map or games > gs_map[key][0]:
            gs_map[key] = (games, gs)
    return gs_map


def pooled_feature_row(
    *,
    age: float,
    yoe: float,
    total: float,
    games: float,
    mpg: float,
    horizon: int,
    prior_records: list[dict],
    position: str = '',
    gs_rate: float | None = None,
    prev_gs_rate: float | None = None,
) -> list[float]:
    """Build one strictly point-in-time feature vector for (player_state, horizon).

    prior_records must be ordered newest-first (lag1, lag2, ...) from seasons
    strictly before the origin season, each containing keys: games, mpg, total.
    """
    age = float(age)
    yoe = max(0.0, float(yoe))
    total = float(total)
    games = _clamp(games, 0.0, MAX_GAMES)
    mpg = _clamp(mpg, 0.0, MAX_MPG)
    minutes = games * mpg

    r1 = prior_records[0] if len(prior_records) >= 1 else None

    tots = [total] + [float(r['total']) for r in prior_records[:2] if r.get('total') is not None]
    avg2_total = sum(tots[:2]) / len(tots[:2])
    avg3_total = sum(tots[:3]) / len(tots[:3])

    prior_mpgs = [float(r['mpg']) for r in prior_records[:2] if float(r['games']) >= 15.0]
    w_cur = min(games, 55.0)
    if prior_mpgs:
        role_mpg = _clamp((mpg * w_cur + (sum(prior_mpgs) / len(prior_mpgs)) * 18.0) / (w_cur + 18.0), 0.0, MAX_MPG)
    else:
        prior_est = _clamp(14.0 + 2.2 * total, 8.0, 26.0)
        rel = _clamp((minutes - 250.0) / 1400.0, 0.0, 1.0)
        role_mpg = _clamp(rel * mpg + (1.0 - rel) * prior_est, 0.0, MAX_MPG)

    qual_mpgs = [float(r['mpg']) for r in prior_records if float(r['games']) >= 20.0]
    if games >= 20.0:
        qual_mpgs.append(mpg)
    best_hist_mpg = max(qual_mpgs) if qual_mpgs else mpg
    lag1_mpg = float(r1['mpg']) if (r1 is not None and float(r1['games']) > 0) else role_mpg
    delta_total = total - float(r1['total']) if (r1 is not None and r1.get('total') is not None) else 0.0
    role_trend = mpg - lag1_mpg if r1 is not None else 0.0

    # Empirical-Bayes shrunk games so a single injury-shortened starter season
    # does not permanently depress multi-year durability projections.
    role_g_prior = _clamp(44.0 + 0.68 * role_mpg, 44.0, 68.0)
    prior_gs = [float(r['games']) for r in prior_records[:2] if float(r['games']) >= 10.0]
    prior_w = 1.8 if role_mpg >= 24.0 else 1.0
    games_shrunk = (games + sum(prior_gs) + prior_w * role_g_prior) / (1.0 + len(prior_gs) + prior_w)
    avg2_games_shrunk = (games + (prior_gs[0] if prior_gs else role_g_prior)) / 2.0
    best_hist_games = max([games] + [float(r['games']) for r in prior_records])
    role_minutes = games_shrunk * role_mpg

    if gs_rate is None or not math.isfinite(gs_rate):
        gs_rate = 1.0 if mpg >= 28.0 else 0.0
    if prev_gs_rate is None or not math.isfinite(prev_gs_rate):
        prev_gs_rate = gs_rate

    fut_age = age + float(horizon)
    pos = str(position or '')
    low_talent = _sigmoid_scalar(-avg2_total)
    star_retention = _sigmoid_scalar(avg2_total - 0.5) * _sigmoid_scalar(29.0 - fut_age)

    return [
        float(horizon),
        max(0.0, 25.0 - fut_age),
        max(0.0, fut_age - 29.0),
        max(0.0, fut_age - 32.0),
        max(0.0, fut_age - 35.0),
        total,
        avg2_total,
        avg3_total,
        mpg,
        role_mpg,
        best_hist_mpg,
        lag1_mpg,
        games_shrunk,
        avg2_games_shrunk,
        best_hist_games,
        role_minutes,
        float(gs_rate),
        float(prev_gs_rate),
        yoe,
        float('C' in pos),
        float('G' in pos),
        delta_total,
        role_trend,
        max(0.0, fut_age - 29.0) * low_talent,
        float(horizon) * low_talent,
        float(horizon) * max(0.0, age - 29.0),
        max(0.0, 25.0 - age) * max(0.0, avg2_total + 1.5),
        float(horizon) * star_retention,
    ]


def reconcile_games_mpg(expected_minutes: float, cond_mpg: float) -> tuple[float, float]:
    """Return (games, mpg) within [0, 82] x [5, 38] whose product equals expected_minutes."""
    emin = _clamp(expected_minutes, 0.0, MAX_ANNUAL_MINUTES)
    mpg = _clamp(cond_mpg, MIN_COND_MPG, MAX_MPG)
    if emin <= 0.0:
        return 0.0, mpg
    games = emin / mpg
    if games > MAX_GAMES:
        mpg = _clamp(emin / MAX_GAMES, MIN_COND_MPG, MAX_MPG)
        games = _clamp(emin / mpg, 0.0, MAX_GAMES)
    return float(games), float(mpg)


class MonotonicMinutesEnsemble:
    """Pooled multi-horizon hybrid (75% Monotonic HGBR + 25% Spline-Interaction Linear)."""

    LINEAR_WEIGHT = 0.25

    def __init__(self, random_state: int = 615):
        from sklearn.ensemble import HistGradientBoostingClassifier, HistGradientBoostingRegressor
        from sklearn.impute import SimpleImputer
        from sklearn.linear_model import LogisticRegression, Ridge
        from sklearn.pipeline import make_pipeline
        from sklearn.preprocessing import StandardScaler

        common = dict(
            max_iter=180,
            max_leaf_nodes=13,
            learning_rate=0.035,
            l2_regularization=12.0,
            min_samples_leaf=22,
            random_state=random_state,
        )
        self.surv_model = HistGradientBoostingClassifier(monotonic_cst=MONO_MINUTES, **common)
        self.cond_min_model = HistGradientBoostingRegressor(monotonic_cst=MONO_MINUTES, **common)
        self.uncond_min_model = HistGradientBoostingRegressor(monotonic_cst=MONO_MINUTES, **common)
        self.cond_mpg_model = HistGradientBoostingRegressor(monotonic_cst=MONO_MPG, **common)

        self.surv_linear = make_pipeline(SimpleImputer(strategy='median'), StandardScaler(), LogisticRegression(C=0.4, max_iter=500))
        self.cond_min_linear = make_pipeline(SimpleImputer(strategy='median'), StandardScaler(), Ridge(alpha=80.0))
        self.uncond_min_linear = make_pipeline(SimpleImputer(strategy='median'), StandardScaler(), Ridge(alpha=80.0))
        self.cond_mpg_linear = make_pipeline(SimpleImputer(strategy='median'), StandardScaler(), Ridge(alpha=80.0))

    def fit(self, X, y_active, y_minutes, y_mpg):
        import numpy as np
        from threadpoolctl import threadpool_limits

        X = np.asarray(X, dtype=float)
        y_active = np.asarray(y_active, dtype=float)
        y_minutes = np.asarray(y_minutes, dtype=float)
        y_mpg = np.asarray(y_mpg, dtype=float)
        active_mask = (y_active == 1.0) & np.isfinite(y_mpg)
        if len(X) < 200 or active_mask.sum() < 100:
            raise ValueError('Insufficient training rows for MonotonicMinutesEnsemble')
        self._surv_linear_fitted = False
        with threadpool_limits(limits=1):
            self.surv_model.fit(X, y_active)
            self.cond_min_model.fit(X[active_mask], y_minutes[active_mask])
            self.uncond_min_model.fit(X, y_minutes)
            self.cond_mpg_model.fit(X[active_mask], y_mpg[active_mask])

            if len(np.unique(y_active)) >= 2:
                self.surv_linear.fit(X, y_active)
                self._surv_linear_fitted = True
            self.cond_min_linear.fit(X[active_mask], y_minutes[active_mask])
            self.uncond_min_linear.fit(X, y_minutes)
            self.cond_mpg_linear.fit(X[active_mask], y_mpg[active_mask])
        return self

    def predict(self, X):
        """Return (expected_minutes, games, mpg) arrays with games * mpg == expected_minutes."""
        import numpy as np
        from threadpoolctl import threadpool_limits

        X = np.asarray(X, dtype=float)
        w = self.LINEAR_WEIGHT
        with threadpool_limits(limits=1):
            p_gb = self.surv_model.predict_proba(X)[:, 1] if hasattr(self.surv_model, 'classes_') and len(self.surv_model.classes_) >= 2 else np.full(len(X), float(self.surv_model.classes_[0]))
            if self._surv_linear_fitted:
                p_act = np.clip((1.0 - w) * p_gb + w * self.surv_linear.predict_proba(X)[:, 1], 0.0, 1.0)
            else:
                p_act = np.clip(p_gb, 0.0, 1.0)
            cond_min = np.clip(
                (1.0 - w) * self.cond_min_model.predict(X) + w * self.cond_min_linear.predict(X),
                0.0,
                MAX_ANNUAL_MINUTES,
            )
            uncond_min = np.clip(
                (1.0 - w) * self.uncond_min_model.predict(X) + w * self.uncond_min_linear.predict(X),
                0.0,
                MAX_ANNUAL_MINUTES,
            )
            cond_mpg = np.clip(
                (1.0 - w) * self.cond_mpg_model.predict(X) + w * self.cond_mpg_linear.predict(X),
                MIN_COND_MPG,
                MAX_MPG,
            )
        expected_minutes = 0.5 * (p_act * cond_min) + 0.5 * uncond_min
        games_out = np.empty(len(X), dtype=float)
        mpg_out = np.empty(len(X), dtype=float)
        for i in range(len(X)):
            g, m = reconcile_games_mpg(float(expected_minutes[i]), float(cond_mpg[i]))
            games_out[i] = g
            mpg_out[i] = m
        return games_out * mpg_out, games_out, mpg_out


def features(panel, year, pid, horizon=1, gs_map=None):
    """Build pooled feature vector for one (year, pid) row in HistoricalPanel."""
    state = panel.states[year, pid]
    history = list(reversed(panel.history(year, pid)))
    prior_records = [
        {'games': s.games, 'mpg': s.minutes / s.games if s.games > 0 else 0.0, 'total': s.total}
        for s in history
        if s.games > 0
    ]
    info = panel.by_id[year, pid]
    position = info.get('position') or ''
    name = (info.get('player_name') or '').strip().lower()
    if gs_map is None:
        gs_map = _games_started_from_panel(panel)
    gb, gsb = gs_map.get((year, name), (0.0, 0.0))
    gs_rate = gsb / gb if gb > 0 else None
    gbp, gsbp = gs_map.get((year - 1, name), (0.0, 0.0))
    prev_gs_rate = gsbp / gbp if gbp > 0 else gs_rate
    mpg = state.minutes / state.games if state.games > 0 else 0.0
    return pooled_feature_row(
        age=state.age,
        yoe=state.yoe,
        total=state.total,
        games=state.games,
        mpg=mpg,
        horizon=horizon,
        prior_records=prior_records,
        position=position,
        gs_rate=gs_rate,
        prev_gs_rate=prev_gs_rate,
    )


def fit_forecasts(panel, first_origin=2020):
    import numpy as np

    gs_map = _games_started_from_panel(panel)
    keys = sorted(key for key, state in panel.states.items() if state.games >= 5)
    years = np.array([year for year, _ in keys])

    # Precompute outcomes per horizon strictly from panel
    outcomes = {}
    for horizon in HORIZONS:
        act = np.full(len(keys), np.nan)
        mins = np.full(len(keys), np.nan)
        mpgs = np.full(len(keys), np.nan)
        for index, (year, pid) in enumerate(keys):
            outcome = year + horizon
            if outcome > panel.last_year:
                continue
            target = panel.states.get((outcome, pid))
            if target is not None:
                mins[index] = target.minutes
                act[index] = 1.0 if target.games >= 5 else 0.0
                if target.games >= 5:
                    mpgs[index] = target.minutes / target.games
            else:
                name = panel.by_id[year, pid]['key']
                if (outcome, name) not in panel.bref and (outcome, pid) not in panel.actual_stats:
                    act[index] = 0.0
                    mins[index] = 0.0
        outcomes[horizon] = (act, mins, mpgs)

    # Precompute feature matrices per horizon once
    feat_by_h = {
        horizon: np.asarray([features(panel, y, pid, horizon=horizon, gs_map=gs_map) for y, pid in keys], dtype=float)
        for horizon in HORIZONS
    }

    forecasts = {}
    for origin in range(first_origin, panel.last_year + 1):
        test_idx = np.flatnonzero(years == origin)
        if not len(test_idx):
            continue
        X_parts, a_parts, min_parts, mpg_parts = [], [], [], []
        for horizon in HORIZONS:
            act, mins, mpgs = outcomes[horizon]
            eligible = (years + horizon <= origin) & np.isfinite(act) & np.isfinite(mins)
            if eligible.any():
                X_parts.append(feat_by_h[horizon][eligible])
                a_parts.append(act[eligible])
                min_parts.append(mins[eligible])
                mpg_parts.append(mpgs[eligible])
        if not X_parts:
            continue
        X_tr = np.vstack(X_parts)
        a_tr = np.concatenate(a_parts)
        min_tr = np.concatenate(min_parts)
        mpg_tr = np.concatenate(mpg_parts)
        if len(X_tr) < 200 or ((a_tr == 1.0) & np.isfinite(mpg_tr)).sum() < 100:
            continue

        model = MonotonicMinutesEnsemble(random_state=615).fit(X_tr, a_tr, min_tr, mpg_tr)
        for horizon in HORIZONS:
            _, games_pred, mpg_pred = model.predict(feat_by_h[horizon][test_idx])
            for idx, g_val, m_val in zip(test_idx, games_pred, mpg_pred):
                _, pid = keys[idx]
                row = forecasts.setdefault(str(origin), {}).setdefault(str(pid), {})
                row[str(origin + horizon)] = {
                    'games': round(float(g_val), 6),
                    'mpg': round(float(m_val), 6),
                }
    return forecasts


def train(runtime, repo, output):
    from calibration.historical import HistoricalPanel

    projections = runtime / 'monthly_reconstruction/projections'
    sys.path.insert(0, str(projections))
    with (projections / 'annual_history.csv').open() as stream:
        last = max(int(row['season']) for row in csv.DictReader(stream))
    source = output / 'future_minutes_inputs'
    source.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(repo / 'raw/bref_player_seasons.csv', source / 'bref_player_seasons.csv')
    shutil.copyfile(repo / 'processed/livedata/impactrefresh/salary_cap_assumptions.csv',
                    source / 'salary_cap_assumptions.csv')
    panel = HistoricalPanel(runtime, source, last_year=last)
    forecasts = fit_forecasts(panel)
    if str(last) not in forecasts:
        raise ValueError('No direct minutes forecasts for the latest completed season')
    path = runtime / FORECAST_FILE
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(forecasts, separators=(',', ':'), allow_nan=False))
    temporary.replace(path)
    return forecasts


def apply_forecast(path, table, pid, current_year, target_year, regular_season_finished,
                   observed_games=None, observed_minutes=None):
    """Keep current rotation separate from future estimates and use dated season cutoffs."""
    origin = current_year if regular_season_finished else current_year - 1
    rows = table.get(str(origin), {}).get(str(pid), {})
    anchor = rows.get(str(current_year))
    role_change = 0.0
    if not regular_season_finished and anchor and observed_games and observed_minutes is not None:
        # Use only verified appearances. The roster allocator and the injury
        # overlay do not supply evidence for future-season conditional MPG.
        observed_mpg = observed_minutes / observed_games
        weight = .5 * min(observed_games / 82, 1) * observed_games / (observed_games + 10)
        role_change = weight * (observed_mpg - anchor['mpg'])
    result = {}
    for year, value in path.items():
        row = rows.get(str(year)) if year > target_year else None
        if row is None:
            result[year] = value
        else:
            mpg = row['mpg'] + role_change / (year - target_year)
            result[year] = {'games': row['games'], 'mpg': max(0, min(38, mpg))}
    return result
