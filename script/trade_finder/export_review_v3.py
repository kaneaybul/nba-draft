"""Write a small, opt-in Trade Finder preview. Never replace the live feed."""
import argparse
import json
from pathlib import Path

SCHEMA = "title-window-review-v3"


def make_preview(report, sensitivity=None):
    if sensitivity and report["as_of"] != sensitivity["as_of"]:
        raise ValueError("Review and sensitivity must use the same cutoff")
    s = report["search"]
    readiness = set(s["review_ready_title_cases"])
    checks = (sensitivity or {}).get("sensitivity", {})
    cards = []
    for d in s["frontier"]:
        if d["id"] not in readiness or d["review"] != "legal" or d["warnings"]:
            continue
        side = {}
        for team, r in d["sides"].items():
            fixed = checks.get(d["id"],{}).get(team,{})
            side[team] = {k:r[k] for k in (
                "expected_titles_delta_5","expected_titles_delta_8",
                "remaining_asset_delta_m","active_salary_delta_m",
                "annual_delta","paired_title_delta_5_p10_p90"
            )}
            side[team]["sensitivity_title_delta_5"] = fixed.get("expected_titles_delta_5")
            side[team]["sensitivity_title_delta_8"] = fixed.get("expected_titles_delta_8")
        confirmed = bool(side) and all((x["sensitivity_title_delta_5"] or 0)>0
                                       and (x["sensitivity_title_delta_8"] or 0)>0
                                       for x in side.values())
        cards.append(dict(id=d["id"], teams=d["teams"], assets=d["assets"], sides=side,
                          sensitivity_positive=confirmed,
                          paired_lower_bound_positive=d["title_screen"]["paired_lower_bound_positive"]))
    return dict(model=SCHEMA,as_of=report["as_of"],sampled_packages=s["sampled_packages"],
                app_checked=s["app_checked_variations"],
                app_clear=sum(d["review"]=="legal" and not d["warnings"] for d in s["frontier"]),
                candidates=cards,
                coverage_scope=report.get("focus") or "league")


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("report",type=Path);p.add_argument("output",type=Path)
    p.add_argument("--sensitivity",type=Path)
    a=p.parse_args()
    if a.output.name!="trade_review_v3.json" or "frontend/public" in a.output.resolve().as_posix():
        p.error("Use a staged directory and the distinct trade_review_v3.json filename")
    a.output.write_text(json.dumps(make_preview(json.loads(a.report.read_text()),
                      json.loads(a.sensitivity.read_text()) if a.sensitivity else None),allow_nan=False))
