"""Strictly point-in-time incumbent retention probabilities for unsigned out-years.

Fits an L2-regularized logistic regression on completed NBA expiring contracts
(contract_agreements.json joined with completed annual impact panels) where
the outcome season (expiring_season + 1) is <= completed_year. When fewer than
100 completed expiring observations exist (early historical cutoffs before
2023), falls back to an explicit conservative baseline logistic prior.
"""
from __future__ import annotations

import json
import math
from collections import defaultdict
from pathlib import Path

import numpy as np

MIN_TRAINING_SAMPLES = 100
MIN_RETENTION_PROB = 0.05
MAX_RETENTION_PROB = 0.95
L2_PENALTY = 2.0
# Expected asset value per dollar of freed cap/apron space when an unsigned
# player departs (reflecting partial conversion into market-rate production via
# cap space, exceptions, or trade absorption).
UNSIGNED_REDEPLOYMENT_VALUE = 0.50

# Explicit conservative prior matching empirical 2023-2026 structure for early cutoffs (<100 samples):
# features = [total, mpg/36, max(0, age - 28), is_rfa, is_rfa * max(0, total + 1.5)]
PRIOR_INTERCEPT = -0.85
PRIOR_COEF = np.array([0.45, 0.35, -0.04, 1.00, 0.08], dtype=float)


def unsigned_year_asset(production, market_cost, p_ret: float, redeployment: float = UNSIGNED_REDEPLOYMENT_VALUE):
    """Expected asset value of a non-declined unsigned market year.

    With probability p_ret the incumbent retains the player at market_cost
    (value 1.8*production - 0.8*market_cost); with probability (1 - p_ret)
    the player departs and the freed market_cost of apron space converts at
    `redeployment` value per dollar.
    """
    return p_ret * (1.8 * production - 0.8 * market_cost) + (1.0 - p_ret) * (redeployment * market_cost)


def unsigned_year_cost(production, market_cost, p_ret: float, redeployment: float = UNSIGNED_REDEPLOYMENT_VALUE):
    """Equivalent contract cost keeping underlying production unscaled.

    Satisfies 1.8*production - 0.8*unsigned_year_cost(...) == unsigned_year_asset(...)
    so retention/expiration accounting stays strictly in Contract Management
    and never contaminates Aging production forecasts.
    """
    asset = unsigned_year_asset(production, market_cost, p_ret, redeployment)
    return (1.8 * production - asset) / 0.8


def _clamp(value: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, float(value)))


def _sigmoid(z):
    z = np.clip(np.asarray(z, dtype=float), -30.0, 30.0)
    return 1.0 / (1.0 + np.exp(-z))


def retention_features(total: float, age: float, mpg: float, is_rfa: bool) -> np.ndarray:
    tot = _clamp(total, -4.0, 8.0)
    age_over = max(0.0, float(age) - 28.0)
    m = _clamp(mpg, 0.0, 38.0) / 36.0
    rfa = 1.0 if is_rfa else 0.0
    return np.array([tot, m, age_over, rfa, rfa * max(0.0, tot + 1.5)], dtype=float)


def is_rfa_boundary(draft, first_unsigned_year: int, first_unsigned_yos: float) -> bool:
    """Return True if the first unsigned season is an NBA restricted free agency boundary."""
    if draft is not None and len(draft) >= 2:
        draft_year, draft_slot = int(draft[0]), int(draft[1])
        if draft_slot <= 30 and int(first_unsigned_year) == draft_year + 5:
            return True
    return float(first_unsigned_yos) <= 3.0


def _fit_l2_logistic(X: np.ndarray, y: np.ndarray, l2: float = L2_PENALTY, max_iter: int = 35):
    """Deterministic pure-NumPy Newton-IRLS L2-regularized logistic regression."""
    n, d = X.shape
    Xd = np.column_stack([np.ones(n, dtype=float), X])
    beta = np.zeros(d + 1, dtype=float)
    reg = np.diag([0.0] + [float(l2)] * d)
    for _ in range(max_iter):
        p = _sigmoid(Xd @ beta)
        w = np.clip(p * (1.0 - p), 1e-9, None)
        grad = Xd.T @ (p - y) + reg @ beta
        hess = (Xd.T * w) @ Xd + reg
        try:
            step = np.linalg.solve(hess, grad)
        except np.linalg.LinAlgError:
            step = np.linalg.lstsq(hess, grad, rcond=None)[0]
        beta -= step
        if float(np.max(np.abs(step))) < 1e-8:
            break
    return float(beta[0]), beta[1:].copy()


PRECOMPUTED_FILE = 'unsigned_retention_model.json'


class UnsignedRetentionModel:
    """Point-in-time incumbent retention probability model for unsigned market years."""

    def __init__(self, runtime_root: Path | None = None, agreements: list[dict] | None = None):
        self.runtime_root = Path(runtime_root) if runtime_root is not None else None
        self.agreements = agreements or []
        self._cache: dict[int, tuple[float, np.ndarray, str, int]] = {}
        self._rows_by_outcome_year: dict[int, list[tuple[np.ndarray, float]]] | None = None
        self._load_precomputed()

    def _load_precomputed(self) -> None:
        if self.runtime_root is None:
            return
        path = self.runtime_root / PRECOMPUTED_FILE
        if not path.is_file():
            return
        payload = json.loads(path.read_text())
        for yr_str, entry in (payload.get('models') or {}).items():
            self._cache[int(yr_str)] = (
                float(entry['intercept']),
                np.asarray(entry['coef'], dtype=float),
                str(entry['method']),
                int(entry['samples']),
            )

    def _build_observations(self) -> dict[int, list[tuple[np.ndarray, float]]]:
        if self._rows_by_outcome_year is not None:
            return self._rows_by_outcome_year
        rows_by_out: dict[int, list[tuple[np.ndarray, float]]] = defaultdict(list)
        if self.runtime_root is None or not self.agreements:
            self._rows_by_outcome_year = rows_by_out
            return rows_by_out

        agreements_by_pid: dict[int, list[tuple[str, int, int]]] = defaultdict(list)
        for agreement in self.agreements:
            if agreement.get('adjustment_only'):
                continue
            kf = str(agreement.get('known_from') or '')
            sals = agreement.get('salaries') or []
            yrs = [int(s['year']) for s in sals if s.get('year') is not None]
            if not yrs:
                continue
            lo, hi = min(yrs), max(yrs)
            pids = [agreement.get('nba_id'), *(agreement.get('app_id_aliases') or [])]
            for raw_pid in pids:
                if raw_pid is not None:
                    agreements_by_pid[int(raw_pid)].append((kf, lo, hi))

        app_model = self.runtime_root / 'app_model'
        panel: dict[int, dict[int, dict]] = {}
        if app_model.is_dir():
            for path in sorted(app_model.glob('impact_*.json')):
                stem = path.stem.removeprefix('impact_')
                if not stem.isdigit():
                    continue
                yr = int(stem)
                by_pid: dict[int, dict] = {}
                for r in json.loads(path.read_text()):
                    if r.get('nba_id') is not None:
                        by_pid[int(r['nba_id'])] = r
                panel[yr] = by_pid

        for yr in sorted(panel):
            if (yr + 1) not in panel:
                continue
            cutoff = f'{yr}-04-15'
            for pid, r in panel[yr].items():
                games = float(r.get('games') or 0.0)
                if games < 15.0:
                    continue
                ags = [
                    ag for ag in agreements_by_pid.get(pid, [])
                    if ag[0] and ag[0] <= cutoff and ag[1] <= yr <= ag[2]
                ]
                if not ags or max(ag[2] for ag in ags) != yr:
                    continue
                nxt = panel[yr + 1].get(pid)
                retained = 1.0 if (nxt is not None and nxt.get('team') == r.get('team')) else 0.0
                yoe = float(r.get('yoe') or 0.0)
                is_rfa = 1.0 <= yoe <= 4.0
                minutes = float(r.get('Minutes') or r.get('minutes') or 0.0)
                mpg = minutes / games if games > 0 else 0.0
                total = float(r.get('total') if r.get('total') is not None else 0.0)
                age = float(r.get('age') if r.get('age') is not None else 26.0)
                rows_by_out[yr + 1].append((retention_features(total, age, mpg, is_rfa), retained))

        self._rows_by_outcome_year = rows_by_out
        return rows_by_out

    def fit_asof(self, completed_year: int) -> tuple[float, np.ndarray, str, int]:
        completed_year = int(completed_year)
        if completed_year in self._cache:
            return self._cache[completed_year]
        obs = self._build_observations()
        X_list: list[np.ndarray] = []
        y_list: list[float] = []
        for out_yr, pairs in obs.items():
            if out_yr <= completed_year:
                for feat, ret in pairs:
                    X_list.append(feat)
                    y_list.append(ret)
        if len(X_list) >= MIN_TRAINING_SAMPLES:
            intercept, coef = _fit_l2_logistic(
                np.vstack(X_list),
                np.asarray(y_list, dtype=float),
                l2=L2_PENALTY,
            )
            fitted = (intercept, coef, 'asof_empirical_retention_logistic_v1', len(X_list))
        else:
            fitted = (PRIOR_INTERCEPT, PRIOR_COEF.copy(), 'explicit_retention_prior_v1', len(X_list))
        self._cache[completed_year] = fitted
        return fitted

    def predict(
        self,
        completed_year: int,
        total: float,
        age: float,
        mpg: float,
        is_rfa: bool,
    ) -> float:
        intercept, coef, _, _ = self.fit_asof(completed_year)
        feat = retention_features(total, age, mpg, is_rfa)
        prob = float(_sigmoid(intercept + float(coef @ feat)))
        if not math.isfinite(prob):
            prob = 0.5
        return _clamp(prob, MIN_RETENTION_PROB, MAX_RETENTION_PROB)


def train_and_save(runtime_root: Path, agreements: list[dict], first_year: int = 2016, last_year: int = 2030) -> Path:
    """Pre-fit as-of retention models for all completed years and write a compact JSON cache."""
    runtime_root = Path(runtime_root)
    target = runtime_root / PRECOMPUTED_FILE
    if target.exists():
        target.unlink()
    model = UnsignedRetentionModel(runtime_root, agreements)
    models = {}
    for yr in range(first_year, last_year + 1):
        intercept, coef, method, samples = model.fit_asof(yr)
        models[str(yr)] = {
            'intercept': intercept,
            'coef': [float(v) for v in coef],
            'method': method,
            'samples': samples,
        }
    tmp = target.with_suffix('.tmp')
    tmp.write_text(json.dumps({'schema_version': 1, 'models': models}, separators=(',', ':'), allow_nan=False))
    tmp.replace(target)
    return target
