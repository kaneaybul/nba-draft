# Trade Finder v3 research runner

This is an offline continuation of PR #83. It does not write the live feed,
change Player Impact Total, or change the shared minutes, draft, or Asset
History models. Use the pinned December 17, 2026 data on the audit branch for
reproduction. No model was selected by fitting to the outcome of a real trade.

## Run

```sh
python -m pip install -r script/trade_finder/requirements-valuation-v3.txt
npm ci --prefix frontend
python -m unittest script.trade_finder.test_title_model script.trade_finder.test_audit_trade_valuation script.trade_finder.test_rotation_v3 script.trade_finder.test_valuation_v3
python -m script.trade_finder.backtest_playing_time frontend/public/data/v2/impact_players --last-completed 2026
python -m script.trade_finder.search_v3 --data frontend/public/data --output /tmp/trade-v3.json --focus UTA --draws 48 --budget 120 --replay-feed frontend/public/data/trade_suggestions.json
```

Omit `--focus UTA` for a league sample. Use `--matrix-only` to test the exact
same frozen trades without generating more. Toggle `--min-share` to audit
position eligibility; five percent is an explicit exploratory threshold,
not an empirically established rule.

## What is modeled

1. First-five mean impact is unchanged. The first-five path still comes from the
   existing point inputs. Archived forecasts do not have a completed target
   season on this snapshot. Reconstructed franchise history supports a
   matched December impact diagnostic; annual GP/minutes exports support a
   prior-only comparables benchmark versus flat. Neither tests the deployed
   forecasts out of sample. Unmatched outcomes are not zero games or exits.
2. Centered historical impact errors and observed GP/conditional-MPG changes
   provide exploratory player distributions. The same stable player ID gets
   the same draw on both rosters. Workload means stay fixed. Shared player
   quantiles capture persistent upside/downside with deliberately strong
   correlation, not a fit of year-to-year joint tails. Workload change examples
   are analog variation rather than production forecast errors.
3. An exact allocation reassigns incumbent minutes across plausible positions
   to maximize production, constrained to 48 minutes per position and each
   player's available minutes. It also shows an all-available rotation.
   Below-replacement production is not assumed to be necessary when a
   replacement is available. The first-year level is anchored to the existing
   team nowcast. Hold and trade use the same scenarios. Expected titles is the
   sum across seasons; the probability of at least one conditions on the shared
   draws and assumes season independence conditional on those draws. Simulated
   delta bands are sensitivity bands, not confidence intervals.
4. Eight years appear, but only the first five have detailed explicit player
   paths. Years 6–8 extrapolate median age drift and observed conditional
   incumbent turnover, use the last bracket curve and are shown separately.
   Roster composition after the final modeled contract years is highly
   uncertain, not a detailed offseason forecast.
5. The matrix values all priced players against each team in title terms under
   the same inputs. Acquisitions are add-only and own-player keep values are
   remove-only; neither assumes this shadow roster is affordable or legal.
   A complete package must be rescored with departures and arrivals jointly.
   Pick rights list DCF, ownership confidence and transferability separately.
   We do not assign pretend team-specific title value to a pick without a
   feasible deployment path or a validated prospect distribution. Prices,
   matching and projected second-apron room stay explicit; money is not
   converted into title points by a chosen coefficient.
6. The pilot searches 1-for-1 players with at most one confirmed whole pick,
   then passes candidates to the same Trade Machine and compares hold, post-trade
   title chances, and remaining asset value without weighting them together.
   It presents the within-matchup frontier. Shared assets and teams cannot be
   counted as two simultaneous outside options. Warnings are unresolved;
   “requires tradeoff” is not “should accept.” A finalist giving up future
   assets needs an explicit spending tolerance and comparison with credible
   alternatives. There is no predicted GM agreement score.

The Trade Machine calendar uses the [NBA key dates](https://www.nba.com/news/key-dates)
(2027-02-11 trade deadline and 2027-04-11 end of regular season). The app checks
player-level rules against input facts; the dates do not clear incomplete
signing, compensation or pick provenance. The pre-trade Gordon fixture remains
a useful control: the two league-confirmed rights have no canonical transfer
IDs in that snapshot, and the preliminary salary screen rejects the Clippers.
No research offer without settled inputs should be promoted to the live app.

## December 17 frozen run

- The matched-survivor comparables benchmark reduced H1 GP RMSE from 21.0
  to 17.5 games and conditional-MPG RMSE from 5.5 to 5.1. At H4 the analogous
  errors were 24.5 to 19.4 games and 8.0 to 6.9 MPG. There were 2,008 H1
  and 493 H4 matched player cohorts; 454 and 473 respectively were unresolved.
- The matrix covered 440 players × 30 teams, plus 643 held-right rows.
  OKC, San Antonio, Boston, Houston and the Lakers were the first five
  destinations for Lauri's add-only title contribution in both position
  eligibility runs. This is not an instruction to move him or a price quote.
- In the Utah hold comparison, the Lauri/Filipowski-for-Ja package reduced
  five-year expected titles by 0.0045 at 48 draws and by 0.0042 at 96 draws
  with tighter positional admissibility. The full-availability lineup removed
  about 19.5 MPG from Keyonte (33.8 to 14.3) and none from Darryn (27.7).
  Keyonte-for-Wiggins reduced expected titles by 0.0083 and 0.0099.
  These are conditional model results, not probabilities of acceptance.
- The Utah run sampled 120 player swaps, ran the app check on 1,168 package
  variants, and retained 597 warnings and zero fully cleared suggestions.
  The league run sampled 160 swaps, checked 821 variants, and retained 263
  warnings and zero fully cleared suggestions. Utah signing-date warnings
  persisted even with correct season dates. Keep these research-only.
