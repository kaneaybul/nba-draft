# December 17 eligibility and review checkpoint

This is the first app-cleared **research** slate, not a production cutover. It
uses the frozen December 17 data commit. The normal Trade Recs view, published
data, current Player Impact Total and all dependent models are unchanged by
this work on the review branch.

## What changed

- The signing adapter used to look for slash dates but the shared ledger emits
  “Signed agreement known from YYYY-MM-DD.” The known-by date isn't asserted as
  an exact execution date. With [NBA's CBA summary](https://cms.nba.com/wp-content/uploads/sites/4/2024/11/2024-25-CBA-101.pdf)
  the app can use a conservative latest possible expiry; it warns before that
  date if terms remain unknown, and separately preserves hard restrictions
  supported by exact dates. Three reviewed new-team free-agent signings have
  a tighter date backed by NBA team/league announcements. The stage adapter
  validates player identity, current contract type and source month.
- A known reduced matching salary remains part of the actual matching check
  and is disclosed. It is no longer a missing-data warning. A null guarantee
  can't become an asserted zero, or an optimistic fully guaranteed amount;
  when relevant, the app uses the conservative lower bound and keeps the
  warning. The original regression still requires that a reduced salary can
  cause the underlying trade to fail.
- The 2031 Cleveland first and the 2032 Sacramento second now have their
  existing canonical IDs bound to Denver before the Gordon deal and the
  Clippers after it in the staged view. The sources establish the June and
  August chain and December transfer. Unexpected protection, multi-owner
  or cutoff conflicts fail closed. No historical or live ledger was rewritten.
  The fixed pre-trade Gordon replay can now price both picks ($53.0M combined);
  the Clippers salary route still fails the preliminary model on that frozen
  cap file. Do not assert the legal route or edit matching to accept the deal.

## Reproduce the staged preview

```sh
npm ci --prefix frontend
python -m pip install -r script/trade_finder/requirements-valuation-v3.txt
python -m script.trade_finder.stage_pick_reconciliation frontend/public/data /tmp/nba-review-input
python -m script.trade_finder.search_v3 --data /tmp/nba-review-input --output /tmp/nba-review-run.json --draws 64 --budget 250
python -m script.trade_finder.validate_review_v3 /tmp/nba-review-input /tmp/nba-review-run.json /tmp/nba-review-sensitivity.json --draws 256 --min-share .10
python -m script.trade_finder.export_review_v3 /tmp/nba-review-run.json /tmp/trade_review_v3.json --sensitivity /tmp/nba-review-sensitivity.json
node script/trade_finder/test_trade_eligibility_v3.mjs
node script/trade_finder/test_trade_review_render.mjs /tmp/trade_review_v3.json
npm --prefix frontend run test:trade-machine
npm --prefix frontend run test:trade-suggestions
npm --prefix frontend run build
cp /tmp/trade_review_v3.json frontend/dist/data/
npm --prefix frontend run preview
```

Open the local preview with `?tradeReview=v3`; the normal route continues to
use the original feed. The review does not export candidates with unresolved
Trade Machine warnings or without positive five- and eight-year model deltas
for both sides. It represents one price per player swap and labels sensitivity,
not advice that the teams should accept or confirmation from the league.

## Frozen results

The league run checked 1,529 packages from 250 sampled player combinations;
87 eligible frontier variants cleared all modeled rules. Two distinct swaps
improved both teams' expected title totals at five and eight seasons in the
main run. In the tighter 256-draw replay, the Hugo González/Jaxson Hayes
package did not hold for Boston. Boston sending Hugo González to Utah for Kyle Filipowski and Utah’s 2031
second held its sign: roughly +1.16 expected
titles per 100 simulations for Boston and +0.04 for Utah over five seasons.
The latter is effectively a tie, and paired scenario ranges include losses.
A separate Utah-focused run had 126 app-cleared frontier variants; both positive
title cases from that narrower search failed the tighter replay. This is
evidence the app can distinguish a constrained shortlist from confident
recommendations, not grounds to promote the model.

Before replacing the live slate, require materially robust examples across
more frozen dates, audit against official trades not used to tune the search,
and solve that pre-trade Clippers salary trace without guessing. Long-window
playing-time accuracy cannot yet be verified for the live forecast vintage.
