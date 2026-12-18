# Trade Finder valuation audit

This branch adds offline diagnostics only. It does not change candidate search, scoring, Player Impact Total, minutes, Asset History, the Draft model, or deployed data.

From the PR #83 checkout, with its December 17 feed:

```sh
python -m script.trade_finder.audit_trade_valuation frontend/public/data/trade_suggestions.json \
  --team UTA --history frontend/public/data/asset_history/v22/teams
python -m unittest script.trade_finder.test_audit_trade_valuation script.trade_finder.test_title_model
```

For the Gordon deal, add `--fixed-package script/trade_finder/gordon_replay.json --fixed-data PATH_TO_DEC16_CHECKOUT/frontend/public/data`. The pre-trade data commit is `647901a11ca958ca05fe1b0d14c6ccf670db48df`. Verify that the replay reports December 16. The script compares changed rosters with holding without asking the search to discover the deal. Unclear pick rights prevent a full grade and do not become zero-value picks. Preliminary salary matching is not a legality verdict. Tax and subsequent roster moves are not modeled in the replay.

On the December 17 feed the reconstructed December impact-path diagnostic favored the aging forecast over a flat healthy-impact estimate for every origin/horizon cohort with matched observations. Pooled RMSE for horizons 1–4 was 0.914, 1.186, 1.367 and 1.491 versus 0.977, 1.353, 1.669 and 1.941. The matched share fell from 79% to 47%. The forecasts were reconstructed, not historical pre-season vintages; the December observations measure the model's later healthy-impact estimate, not realized wins, GP or MPG. Use this to diagnose the existing path, not as proof of out-of-sample accuracy or as a calibrated distribution.

Next validate paired games-played and conditional-MPG forecasts against completed outcomes, separating exit from injury and role. Keep the current point forecasts intact unless they lose against appropriately dated baselines. Then use common player-outcome draws for hold and trade, and report annual title changes and aggregate expected titles separately from feasible payroll and pick alternatives. Use team-by-asset valuations to shortlist, not add up a trade grade.
