"""Reconcile the verified Gordon pick chain in a read-only research snapshot.

This is a specific ledger reconciliation, not a generic override or a live
asset-history edit. Requires the December 16 or December 17 v22 cutoff.
"""
import argparse
import gzip
import json
from pathlib import Path

PICKS = (("CLE",2031,1,"Own"), ("SAC",2032,2,"SAC"))
AUGUST = "https://www.nba.com/news/peyton-watson-trade-cavaliers"
DECEMBER = "https://www.nba.com/news/2026-27-nba-trade-tracker"
JUNE = "https://www.nba.com/news/cavaliers-kings-trade-2026-nba-draft"
TEAMS = ("CLE","DEN","LAC")
# Confirming announcement and prior team; not an assumption about cap space.
SIGNINGS = (
    (1629637,"UTA","LAL","2026-07-10","https://www.nba.com/news/jaxson-hayes-jazz-free-agency-2026"),
    (1629006,"UTA","HOU","2026-07-10","https://www.nba.com/news/josh-okogie-jazz-free-agency-2026"),
    (1629012,"LAL","CHI","2026-07-12","https://www.nba.com/lakers/news/lakers-sign-guard-collin-sexton"),
)


def apply_reviewed_signings(cap):
    applied = []
    for pid,team,previous,signed_by,url in SIGNINGS:
        matches=[r for r in cap["contracts"] if r.get("nba_id")==pid and r.get("team")==team
                 and r.get("row_type")=="player"]
        if len(matches)!=1:
            raise ValueError(f"{pid}: no unique matching roster contract")
        row=matches[0]
        note=row.get("contract_notes","")
        if (row.get("contract_type")!="VETERAN CONTRACT" or
                not note.startswith(f"Signed agreement known from {signed_by[:7]}-")):
            raise ValueError(f"{pid}: reviewed signing no longer matches the agreement")
        evidence=dict(kind="new_team_free_agent",previous_team=previous,known_signed_by=signed_by,source_url=url)
        row["trade_signing_evidence"]=evidence
        applied.append(dict(nba_id=pid,team=team,**evidence))
    return applied


def read(path):
    return json.loads(path.read_text())


def ledger_id(origin, year, rnd):
    return f"pick:{origin}:{year}:{rnd}"


def reconcile(pick_rows, books):
    cutoffs = {x["snapshots"][-1]["date"] for x in books.values()}
    if len(cutoffs) != 1 or not cutoffs <= {"2026-12-16","2026-12-17"}:
        raise ValueError(f"Unsupported snapshot cutoff: {cutoffs}")
    cutoff = cutoffs.pop()
    owner, source = ("DEN", AUGUST) if cutoff == "2026-12-16" else ("LAC",DECEMBER)
    changes = []
    for origin, year, rnd, old_desc in PICKS:
        aid = ledger_id(origin,year,rnd)
        terms = [x for x in pick_rows if (x.get("origin_team"),x.get("draft_year"),x.get("round")) ==
                 (origin,year,rnd) and x.get("asset_type") == "team_pick"]
        if len(terms) != 1:
            raise ValueError(f"{aid}: ambiguous canonical row")
        old = terms[0]
        if (old.get("team") not in (*TEAMS,) or old.get("protection") or old.get("protection_cutoff")
                or old.get("convey_probability") != 1 or not old.get("asset_id") or not
                (old.get("description") == (old_desc if old["team"]=="CLE" else origin))):
            raise ValueError(f"{aid}: unexpected canonical owner or terms")
        found = [(t,a) for t,b in books.items() for a in b["snapshots"][-1]["assets"]
                 if a["id"] == aid]
        if len(found) != 1 or found[0][0] not in {"DEN",owner} or found[0][1].get("holding_probability") != 1:
            raise ValueError(f"{aid}: conflicting valuation inventory")
        prev, asset = found[0]
        old.update(team=owner, description=origin, label=f"{year} {origin} {'1st' if rnd==1 else '2nd'} (held by {owner})",
                   counterparty_team=origin, source="NBA official trade records",source_url=source)
        if prev != owner:
            books[prev]["snapshots"][-1]["assets"].remove(asset)
            books[owner]["snapshots"][-1]["assets"].append(asset)
            # Keep latest snapshot totals consistent, retaining the published
            # per-right value and leaving all previous dates untouched.
            books[prev]["snapshots"][-1]["total"] -= asset["value"]
            books[owner]["snapshots"][-1]["total"] += asset["value"]
        changes.append(dict(id=aid, owner=owner, canonical_id=old["asset_id"],
                            value=asset["value"], sources=([JUNE] if origin=="SAC" else [])+
                            [AUGUST]+([DECEMBER] if owner=="LAC" else [])))
    return changes


def stage(source, output):
    source,output=source.resolve(),output.resolve()
    if "frontend/public" in output.as_posix() or source == output or source in output.parents:
        raise ValueError("Write the research snapshot outside published data")
    version=read(source/"asset_history_release.json")["asset_history_version"]
    if version!="v22":
        raise ValueError("Expected v22 data")
    books_dir=source/"asset_history"/version/"teams"
    books={t:json.loads(gzip.decompress((books_dir/f"{t}.json.gz").read_bytes())) for t in TEAMS}
    pick_rows=read(source/"pick_assets.json")
    changes=reconcile(pick_rows,books)
    cap = read(source/"cap_tracker.json")
    signings = apply_reviewed_signings(cap)
    # Materialize only changed files. Other inputs are unchanged symlinks.
    for asset in books_dir.glob("*.json.gz"):
        if asset.stem.split(".")[0] in TEAMS:
            continue
        root=json.loads(gzip.decompress(asset.read_bytes()))["snapshots"][-1]
        if {a["id"] for a in root["assets"]}.intersection(c["id"] for c in changes):
            raise ValueError(f"Conflicting extra holdings in {asset.name}")
    output.mkdir()
    replace={source/"pick_assets.json",source/"cap_tracker.json"}
    directories=(source,source/"asset_history",source/"asset_history"/version,books_dir)
    replace.update(directories[1:])
    replace.update(books_dir/f"{t}.json.gz" for t in TEAMS)
    for src in directories:
        dest=output/src.relative_to(source)
        dest.mkdir(exist_ok=True)
        for child in src.iterdir():
            if child not in replace:
                (dest/child.name).symlink_to(child,target_is_directory=child.is_dir())
    (output/"pick_assets.json").write_text(json.dumps(pick_rows))
    (output/"cap_tracker.json").write_text(json.dumps(cap))
    (output/"trade_signing_evidence.json").write_text(json.dumps(signings,indent=2))
    for t,book in books.items():
        (output/books_dir.relative_to(source)/f"{t}.json.gz").write_bytes(
            gzip.compress(json.dumps(book).encode(),mtime=0))
    (output/"trade_pick_reconciliation.json").write_text(json.dumps(changes,indent=2))
    return changes


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("source",type=Path);p.add_argument("output",type=Path)
    a=p.parse_args()
    print(json.dumps(stage(a.source,a.output),indent=2))
