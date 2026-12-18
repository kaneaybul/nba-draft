"""Read-only same-terms audit for the Trade Finder championship valuation.

Run: python -m script.trade_finder.audit_trade_valuation PATH_TO_PINNED_FEED
A multiplier here is a break-even diagnostic, never a ranking weight.
"""

import argparse
import gzip
import json
from pathlib import Path
from collections import defaultdict
from math import sqrt
from statistics import mean


def acceptable_interval(court, residual):
    """Nonnegative scale where residual + scale * court is strictly positive."""
    if court == 0:
        return (0.0, None) if residual > 0 else None
    k = -residual / court
    if court > 0:
        return max(0.0, k), None
    return (0.0, k) if k > 0 else None


def audit(feed, teams=()):
    baseline = feed["team_profiles"]
    deals = []
    for deal in feed["deals"]:
        if teams and not set(teams) <= deal["sides"].keys():
            continue
        sides = {}
        for team, side in deal["sides"].items():
            before, after = baseline[team]["before"], side["after"]
            if len(before) != len(after):
                raise ValueError(f"Incompatible title paths for {deal['id']}/{team}")
            delta = [100 * (a - b) for a, b in zip(after, before)]
            sides[team] = {
                "in_players": [p["name"] for p in side["in_players"]],
                "out_players": [p["name"] for p in side["out_players"]],
                "in_picks": [p["name"] for p in side["in_picks"]],
                "out_picks": [p["name"] for p in side["out_picks"]],
                "title_before_pct": [100 * p for p in before],
                "title_after_pct": [100 * p for p in after],
                "annual_title_delta_pp": delta,
                "delta_expected_titles": sum(delta) / 100,
                "salary_change_m": side["sal_delta"],
                "published_dcf_change_m": side["val_net"],
                "remaining_asset_value_change_m": side["residual"],
                "existing_title_dollar_change_m": side["court"],
                "existing_net_gain_m": side["gain"],
                "positive_gain_at_title_scale_between": acceptable_interval(side["court"], side["residual"]),
            }
        intervals = [s["positive_gain_at_title_scale_between"] for s in sides.values()]
        lo = max((i[0] for i in intervals if i is not None), default=0)
        hi = min((i[1] for i in intervals if i is not None and i[1] is not None), default=None)
        deals.append({
            "id": deal["id"],
            "headline": deal["headline"],
            "review": deal.get("review"),
            "joint_positive_scale_band": [lo, hi] if all(i is not None for i in intervals) and (hi is None or lo < hi) else None,
            "sides": sides,
        })
    return {
        "as_of": feed["as_of"],
        "model": feed["model"],
        "note": "Break-even bands vary the existing dollar conversion only; endpoints are break-even. This is not a new score or legal review.",
        "deals": deals,
    }


def projection_diagnostic(root):
    """Matched December healthy-impact estimates vs a flat nowcast baseline.

    Group by the origin snapshot's provenance. Missing future observations
    are counted, not given zero impact. This does not evaluate GP or MPG.
    """
    by_date = defaultdict(dict)
    vintage = defaultdict(set)
    for path in sorted(root.glob("*.json.gz")):
        with gzip.open(path, "rt") as stream:
            team = json.load(stream)
        for snap in team["snapshots"]:
            date = snap["date"]
            if date[5:7] != "12":
                continue
            vintage[date].add(snap.get("vintage", "unknown"))
            for a in snap["assets"]:
                d = a.get("details", {})
                now = d.get("healthy_current_total")
                if a["kind"] != "player" or now is None:
                    continue
                future = {int(r["season"]): float(r["total"])
                          for r in (d.get("aging_basis") or {}).get("annual", [])
                          if r.get("total") is not None}
                record = (float(now), future)
                old = by_date[date].setdefault(a["id"], record)
                if old != record:
                    by_date[date][a["id"]] = None  # ambiguous identity/date
    if not by_date:
        raise ValueError("No December snapshots found")
    selected = {int(date[:4]): date for date in sorted(by_date)}
    errors = defaultdict(list)
    missing = defaultdict(int)
    for origin, date in selected.items():
        tag = "+".join(sorted(vintage[date]))
        for h in range(1, 5):
            target = selected.get(origin + h)
            if target is None:
                continue  # not mature
            key = origin, h, tag
            for pid, record in by_date[date].items():
                if record is None:
                    continue
                now, path = record
                projected = path.get(origin + 1 + h)
                if projected is None:
                    continue
                actual = by_date[target].get(pid)
                if actual is None:
                    missing[key] += 1
                    continue
                errors[key].append((projected - actual[0], now - actual[0]))
    rows = []
    for key in sorted(errors.keys() | missing.keys()):
        origin, h, tag = key
        paired = errors[key]
        row = dict(origin=selected[origin], target=selected[origin+h], horizon=h,
                   origin_vintage=tag, target_vintage="+".join(sorted(vintage[selected[origin+h]])),
                   matched=len(paired), unmatched=missing[key])
        if paired:
            for label, values in zip(("aging", "flat"), zip(*paired)):
                row[label] = dict(bias=mean(values), mae=mean(map(abs, values)),
                                  rmse=sqrt(mean(x*x for x in values)))
        rows.append(row)
    return rows


def score_fixed(data, package):
    """Compute a frozen two-team roster comparison independently of the search.

    Pick ownership and preliminary constraints are reported separately. A
    missing pick leaves the combined score unset; it never becomes a $0 pick.
    """
    from . import build_trade_suggestions as builder
    from .title_model import League, roster, YEARS, PER_NET, DISCOUNT_RATE

    builder.DATA_DIR = data
    inp = builder.load_inputs()
    teams = builder.build_team_profiles(inp)
    league = League(teams, data, inp["history"])
    if len(package) != 2 or not set(package) <= teams.keys():
        raise ValueError("Specify exactly two valid teams")
    legs = {}
    missing_picks, observed_picks = {}, {}
    for t, give in package.items():
        team = teams[t]
        items = []
        for player in give["players"]:
            matches = [p for p in team["players"] if
                       (p["nba_id"] == player if isinstance(player, int) else
                        builder.norm_name(p["name"]) == builder.norm_name(player))]
            if len(matches) != 1 or matches[0] in items:
                raise ValueError(f"{t}: cannot resolve {player!r} uniquely")
            items.append(matches[0])
        picks, missing, observed = [], [], []
        for selector in give["picks"]:
            if set(selector) != {"origin", "year", "round"}:
                raise ValueError(f"{t}: picks need origin, year, and round")
            matches = [p for p in team["inventory"] if all(p.get(k) == v for k, v in selector.items())]
            if len(matches) == 1:
                observed.append({k: matches[0][k] for k in ("id", "val", "clear", "asset_id")})
            if len(matches) != 1 or not matches[0]["clear"] or matches[0] in picks:
                missing.append(selector)
            else:
                picks.append(matches[0])
        missing_picks[t], observed_picks[t] = missing, observed
        legs[t] = dict(out_players=items, out_picks=picks)
    t1, t2 = legs
    for t, other in ((t1, t2), (t2, t1)):
        legs[t].update(in_players=legs[other]["out_players"], in_picks=legs[other]["out_picks"])

    weights, info = {}, {}
    for t, leg in legs.items():
        team = teams[t]
        sent = {p["id"] for p in leg["out_players"]}
        after = [p for p in team["players"] if p["id"] not in sent] + leg["in_players"]
        mu, _, minutes = roster(after)
        mu[0] += team["offset"]
        weights[t] = league.weight(mu, league.base[t][1])
        salary = sum(p["sal27"] for p in leg["in_players"]) - sum(p["sal27"] for p in leg["out_players"])
        cap_ok, cap_label = builder.check_cba_legal(team, leg["out_players"], leg["in_players"], inp["thresholds"])
        roster_count = team["count"] + len(leg["in_players"]) - len(leg["out_players"])
        info[t] = dict(net_rating_delta=[x-y for x,y in zip(mu, league.base[t][0])],
                       incoming_mpg={p["name"]: minutes[p["id"]] for p in leg["in_players"]},
                       salary_delta_m=salary, post_trade_roster_count=roster_count,
                       preliminary_salary_matching_pass=cap_ok, matching_label=cap_label)
    odds = league.odds(weights, legs)
    for t, leg in legs.items():
        delta = [odds[t][h]-league.before[t][h] for h in YEARS]
        court = sum(delta[h] / league.rate[t][h] * PER_NET
                    * (teams[t]["remaining"] if h == 0 else 1)
                    / (1+DISCOUNT_RATE)**h for h in YEARS)
        flow = lambda k: sum(p[k] for p in leg["in_players"]) - sum(p[k] for p in leg["out_players"])
        pick_change = None if any(missing_picks.values()) else (
            builder.amount(leg["in_picks"]) - builder.amount(leg["out_picks"]))
        info[t].update(title_before=league.before[t], title_after=odds[t],
                       title_delta=sum(delta), player_residual_m=flow("residual"),
                       player_dcf_m=flow("val"), title_conversion_m=court, pick_dcf_m=pick_change,
                       unfiltered_gain_m=None if pick_change is None else court+flow("residual")+pick_change)
    return dict(as_of=inp["as_of"], missing_or_unclear_picks=missing_picks,
                observed_pick_rows=observed_picks, sides=info, note="Diagnostics only. Does not certify legality or prove the search would generate these terms.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("feed", type=Path)
    parser.add_argument("--team", action="append", default=[])
    parser.add_argument("--history", type=Path, help="Optional v22 teams directory")
    parser.add_argument("--fixed-package", type=Path, help="Two-team JSON with each side's outgoing players and picks")
    parser.add_argument("--fixed-data", type=Path, help="Frozen public data directory for the fixed package")
    args = parser.parse_args()
    if bool(args.fixed_package) != bool(args.fixed_data):
        parser.error("--fixed-package and --fixed-data must be supplied together")
    report = audit(json.loads(args.feed.read_text()), args.team)
    if args.history is not None:
        report["reconstructed_projection_diagnostic"] = projection_diagnostic(args.history)
    if args.fixed_package is not None:
        report["fixed_package"] = score_fixed(args.fixed_data, json.loads(args.fixed_package.read_text()))
    print(json.dumps(report, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
