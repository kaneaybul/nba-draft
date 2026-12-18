"""Recheck the identical shortlisted packages with independent joint draws."""
import argparse
import json
from pathlib import Path

from .valuation_v3 import Valuation


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("data",type=Path);p.add_argument("report",type=Path);p.add_argument("output",type=Path)
    p.add_argument("--seed",type=int,default=20261218)
    p.add_argument("--draws",type=int,default=192)
    p.add_argument("--min-share",type=float,default=.10)
    a=p.parse_args()
    if "frontend/public" in a.output.resolve().as_posix():
        p.error("Write diagnostics outside published data")
    report=json.loads(a.report.read_text())
    v=Valuation(a.data,seed=a.seed,draws=a.draws,min_share=a.min_share)
    if report['as_of']!=v.inputs['as_of']:
        raise ValueError("Review date does not match sensitivity inputs")
    s=report["search"]
    ids=set(s["review_ready_title_cases"])
    output={}
    for d in s["frontier"]:
        if d["id"] not in ids:
            continue
        legs={t:([side["outgoing"]["id"]],[side["incoming"]["id"]]) for t,side in d["sides"].items()}
        output[d["id"]]=v.project_trade(legs)
    a.output.write_text(json.dumps(dict(as_of=report["as_of"],seed=a.seed,draws=a.draws,
        min_share=a.min_share,sensitivity=output),allow_nan=False))
