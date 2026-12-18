"""Staged NBA Trade Finder: fit shortlist, full-roster replay, feasibility review.

Search 1-for-1 player swaps with up to one confirmed whole pick. No scalar
exchange rate between a title chance and future assets is supplied. Proposals
that require trading one for the other remain labeled, not automatic wins.
"""
import argparse
from collections import defaultdict
from itertools import combinations, product
import json
from pathlib import Path
import subprocess
import sys

from . import build_trade_suggestions as b
from .valuation_v3 import Valuation

EPS = 1e-10
CALENDAR = {2027: ("2027-02-11", "2027-04-11")}  # NBA.com/news/key-dates


def pick_book(valuation):
    """Identity-resolved DCF rights, not invented team-specific pick outcomes.

    Every team sees where a pick could come from; only clear rights enter
    search. Rights' best observed use is inferred later from feasible offers.
    """
    return {t: {p["id"]: dict(origin=p["origin"], year=p["year"], round=p["round"],
                             val_m=p["val"], probability=p["prob"],
                             transferable=p["clear"])
                for p in row["inventory"]} for t, row in valuation.teams.items()}


def status(points, assets):
    if min(points, assets) >= -EPS and max(points, assets) > EPS:
        return "improves_vs_hold"
    if max(points, assets) > EPS:
        return "requires_tradeoff"
    return "not_better_than_hold"


def payroll(prof, op, ip, thresholds):
    obligations = [a + y - x for a, x, y in zip(prof["books"], op["obligations"], ip["obligations"])]
    obligations[0] = prof["books"][0] + ip["sal27"] - op["sal27"]
    before = thresholds["apron2"] / 1e6 - prof["books"][0]
    return dict(active_salary_delta_m=ip["sal27"] - op["sal27"],
                current_second_apron_room_before_m=before,
                current_second_apron_room_after_m=thresholds["apron2"] / 1e6 - obligations[0],
                projected_apron_book_m=obligations)


def check_app(offers, data, as_of):
    """Check the same app rules, using the matching, explicit season dates."""
    deadline, end = CALENDAR[2027]
    args = dict(as_of=as_of, trade_deadline=deadline, regular_season_end=end, data_dir=str(data.resolve()),
                deals=offers)
    tool = Path(__file__).with_name("check_packages_v3.mjs")
    out = subprocess.run(["node", str(tool)], input=json.dumps(args), text=True, capture_output=True)
    if out.returncode:
        raise RuntimeError(f"Trade Machine replay failed: {out.stderr.strip()}")
    return json.loads(out.stdout)


def incoming(x):
    return {"nba_id": x.get("nba_id"), "asset_id": x.get("asset_id"), "from": x["team"]}


def details(p):
    return dict(id=p["id"], name=p["name"], owner=p["team"])


def edge_candidates(v, matrix, limit, focus):
    """Shortlist relative demand without summing the standalone values as a trade verdict."""
    for a, c in combinations(sorted(v.teams), 2):
        if focus and focus not in (a, c):
            continue
        pa, pc = v.teams[a], v.teams[c]
        if not (14 <= pa["count"] <= 15 and 14 <= pc["count"] <= 15):
            continue
        def demand(buyer, owner, p):
            return (matrix[buyer][p["id"]]["marginal_titles_5"] -
                    matrix[owner][p["id"]]["marginal_titles_5"])
        a_players = sorted(pa["players"], key=lambda p: -demand(c, a, p))[:limit]
        c_players = sorted(pc["players"], key=lambda p: -demand(a, c, p))[:limit]
        for x, y in product(a_players, c_players):
            if (b.check_cba_legal(pa, [x], [y], v.inputs["thresholds"])[0]
                    and b.check_cba_legal(pc, [y], [x], v.inputs["thresholds"])[0]):
                yield a, c, x, y


def rough_package(v, a, c, x, y):
    changes = {}
    for t, out, inc in ((a, x, y), (c, y, x)):
        roster = [p for p in v.rosters[t] if p["id"] != out["id"]] + [v.players[inc["id"]]]
        changes[t] = v.roster_weights(t, roster)
    odds = v.odds(changes, (a, c))
    return {t: float(sum(odds[t][:5] - v.base_mean_odds[t][:5])) for t in odds}


def economic_options(v, a, c, x, y):
    """Try no pick and a clear pick either way; never count it twice."""
    yield None
    for t in (a, c):
        for p in v.teams[t]["picks"]:
            if p.get("asset_id") and b.pick_legal(v.teams[t], [p], []):
                yield p


def pick_effect(p, t):
    return 0. if p is None else p["val"] * (-1 if p["team"] == t else 1)


def dominates(a, c):
    return all(x >= y - EPS for x, y in zip(a, c)) and any(x > y + EPS for x, y in zip(a, c))


def title_screen(sides):
    five = min(s["expected_titles_delta_5"] for s in sides.values())
    eight = min(s["expected_titles_delta_8"] for s in sides.values())
    lower = min(s["paired_title_delta_5_p10_p90"][0] for s in sides.values())
    return dict(both_five_year=five > EPS, both_eight_year=eight > EPS,
                paired_lower_bound_positive=lower > EPS)


def economic_frontier(options):
    """Compare offers that can be accepted but cannot all be executed together."""
    kept = []
    for d in options:
        dimensions = d["dimensions"]
        if not any(other["teams"] == d["teams"] and dominates(other["dimensions"], dimensions)
                   for other in options if other["id"] != d["id"]):
            kept.append(d)
    return kept


def alternatives(deal, candidates):
    """One mutually feasible portfolio, not separate mutually exclusive 'best offers'."""
    asset_sets = {d["id"]: {q["id"] for q in d["assets"]} for d in candidates}
    used_teams, used_assets, out = set(), set(), []
    offered = {q["id"] for q in deal["assets"]}
    for d in candidates:
        if d["id"] == deal["id"] or not any(t in deal["teams"] for t in d["teams"]):
            continue
        if not offered & asset_sets[d["id"]]:
            continue
        if used_teams.intersection(d["teams"]) or used_assets.intersection(asset_sets[d["id"]]):
            continue
        used_teams.update(d["teams"])
        used_assets.update(asset_sets[d["id"]])
        out.append(d["id"])
    return out


def run_search(v, matrix, *, focus=None, depth=8, budget=120, verifier=check_app):
    compact, checks = [], []
    rough = []
    for a, c, x, y in edge_candidates(v, matrix, depth, focus):
        odds = rough_package(v, a, c, x, y)
        title_floor = min(odds.values())
        # Include both win-now and buyer/seller routes rather than require both
        # title odds to rise just to make it into full valuation.
        rough.append((title_floor, max(odds.values()), a, c, x, y))
    win_now = sorted(rough, key=lambda z: (-z[0], -z[1], z[4]["id"], z[5]["id"]))
    win_window = sorted(rough, key=lambda z: (-z[1], -z[0], z[4]["id"], z[5]["id"]))
    shortlisted = {}
    for ls, allowance in ((win_now, (budget + 1) // 2), (win_window, budget // 2)):
        added = 0
        for _, _, a, c, x, y in ls:
            key = x["id"], y["id"]
            if key in shortlisted:
                continue
            if added >= allowance:
                break
            shortlisted[key] = (a, c, x, y)
            added += 1
    for a, c, x, y in shortlisted.values():
        cs = v.project_trade({a: ([x["id"]], [y["id"]]), c: ([y["id"]], [x["id"]])})
        ap = payroll(v.teams[a], x, y, v.inputs["thresholds"])
        cp = payroll(v.teams[c], y, x, v.inputs["thresholds"])
        for p in economic_options(v, a, c, x, y):
            gains = (y["residual"] - x["residual"] + pick_effect(p, a),
                     x["residual"] - y["residual"] + pick_effect(p, c))
            decisions = {t: status(cs[t]["expected_titles_delta_5"], f)
                         for t, f in zip((a, c), gains)}
            if "not_better_than_hold" in decisions.values():
                continue
            iid = f'{x["id"]}/{y["id"]}/{p["id"] if p else "none"}'
            sides = {}
            routed = {}
            for t, old, new, flow, cap in ((a, x, y, gains[0], ap), (c, y, x, gains[1], cp)):
                sides[t] = dict(cs[t], **cap, remaining_asset_delta_m=flow,
                                published_dcf_delta_m=new["val"]-old["val"]+pick_effect(p,t),
                                outgoing=details(old), incoming=details(new), decision=decisions[t])
                routed[t] = dict(in_players=[incoming(new)],
                                 in_picks=[incoming(p)] if p and p["team"] != t else [])
            compact.append(dict(id=iid, teams=[a,c], sides=sides,
                                assets=[details(q) for q in (x,y,p) if q is not None],
                                dimensions=[cs[a]["expected_titles_delta_5"], gains[0],
                                            cs[c]["expected_titles_delta_5"], gains[1]]))
            checks.append(dict(id=iid, teams=[a,c], sides=routed))
    statuses = verifier(checks, v.data, v.inputs["as_of"]) if checks else {}
    viable = []
    for d in compact:
        legal, warnings = statuses.get(d["id"], ("unverified", []))
        if legal not in ("legal", "warning"):
            continue
        d.update(review=legal, warnings=warnings)
        d["title_screen"] = title_screen(d["sides"])
        d["unconditional_vs_hold"] = all(s["decision"] == "improves_vs_hold" for s in d["sides"].values())
        viable.append(d)
    candidates = economic_frontier(viable)
    candidates.sort(key=lambda d: (d["review"] != "legal", not d["unconditional_vs_hold"],
                                   -min(s["expected_titles_delta_5"] for s in d["sides"].values()),
                                   d["id"]))
    confirmed = [d for d in candidates if d["review"] == "legal" and d["unconditional_vs_hold"]]
    for d in candidates:
        d["non_overlapping_outside_options"] = alternatives(d, confirmed)
    # Rank once per distinct player swap, not once per optional draft sweetener.
    # Choose the variant with the smallest maximum economic concession; this
    # is a transparent diagnostic, not a conversion of assets into title odds.
    review = {}
    for d in candidates:
        screen = d["title_screen"]
        if d["review"] != "legal" or not (screen["both_five_year"] and screen["both_eight_year"]):
            continue
        k = tuple(d["sides"][t]["outgoing"]["id"] for t in d["teams"])
        loss = max(-s["remaining_asset_delta_m"] for s in d["sides"].values())
        if k not in review or loss < review[k][0]:
            review[k] = (loss,d)
    shortlist = sorted((d for _,d in review.values()), key=lambda d: (
        not d["title_screen"]["paired_lower_bound_positive"],
        -min(s["expected_titles_delta_5"] for s in d["sides"].values()),d["id"]))
    return dict(review_ready_title_cases=[d["id"] for d in shortlist],
                preliminary_packages=len(rough), sampled_packages=len(shortlisted),
                app_checked_variations=len(checks), app_passed_or_warned=len(viable),
                confirmed_mutual=len(confirmed), frontier=candidates)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--data", type=Path, required=True)
    p.add_argument("--output", type=Path, required=True, help="Research JSON outside frontend/public")
    p.add_argument("--draws", type=int, default=32)
    p.add_argument("--depth", type=int, default=8)
    p.add_argument("--budget", type=int, default=120)
    p.add_argument("--focus")
    p.add_argument("--matrix-only", action="store_true")
    p.add_argument("--replay-feed", type=Path, help="Replay a matching-date Trade Finder feed without searching")
    p.add_argument("--min-share", type=float, default=.05)
    args = p.parse_args()
    for path in (args.output.resolve(),):
        if "frontend/public" in path.as_posix() or args.data.resolve() in path.parents:
            p.error("Do not overwrite or publish production data")
    if min(args.depth, args.budget) < 1 or args.draws < 8:
        p.error("Require depth and budget >=1 and at least 8 scenario draws")
    v = Valuation(args.data, draws=args.draws, min_share=args.min_share)
    matrix = v.asset_matrix()
    if args.focus and args.focus not in v.teams:
        p.error("Unknown focus team")
    r = dict(as_of=v.inputs["as_of"], focus=args.focus, seed=v.seed, draws=v.draws, position_share_floor=args.min_share,
             sampled_title_odds={t: x.tolist() for t,x in v.base_odds.items()},
             matrix=matrix, picks=pick_book(v),
             notes=["Seasons six to eight are unaudited tail scenarios, not a production forecast.",
                    "Matrix is basketball-only stand-alone fit, not a price or a trade.",
                    "Warnings are unresolved. Title vs asset tradeoffs are not automatic wins."])
    print(f"Inspected {sum(map(len, matrix.values()))} player-team values as of {r['as_of']}", file=sys.stderr)
    if args.replay_feed:
        old = json.loads(args.replay_feed.read_text())
        if old["as_of"] != v.inputs["as_of"]:
            p.error("Replay feed and model inputs must have the same cutoff")
        r["prior_feed_replay"] = [dict(id=d["id"], headline=d["headline"], review=d.get("review"),
            sides=v.project_trade({t: ([q["id"] for q in s["out_players"]],
                                       [q["id"] for q in s["in_players"]]) for t,s in d["sides"].items()}))
            for d in old["deals"] if not args.focus or args.focus in d["sides"]]
    if not args.matrix_only:
        r["search"] = run_search(v, matrix, focus=args.focus, depth=args.depth, budget=args.budget)
    args.output.write_text(json.dumps(r, allow_nan=False))


if __name__ == "__main__":
    main()
