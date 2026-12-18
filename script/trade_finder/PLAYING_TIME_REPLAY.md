# Dated playing-time replay

`backtest_playing_time_window.py` tests the saved rest-of-season forecasts as
rate estimates on subsequently observed game windows. It does not claim to
recreate date-specific injury probabilities from an aggregate season forecast.

```sh
f=frontend/public/data/v2/impact_players/2027.json
git show 064a82787959d5205ade092d16cbff5ff5f005f7:$f >/tmp/nov21-impact.json
git show 0d11c1ed95a29259820bed833d7527094b6b3d27:$f >/tmp/dec04-impact.json
git show 524c6bceb3680601cd02b612cdd09585298c81cd:$f >/tmp/dec17-impact.json
python -m script.trade_finder.backtest_playing_time_window /tmp/nov21-impact.json /tmp/dec04-impact.json
python -m script.trade_finder.backtest_playing_time_window /tmp/dec04-impact.json /tmp/dec17-impact.json --fit /tmp/nov21-impact.json /tmp/dec04-impact.json
```

Inputs are dated Git exports. Compare players observed with the same team and
reconciling cumulative appearance/minute counts; unmatched players, zero
opening appearances, and invalid deltas are counted separately. MPG is scored
conditionally on appearing during the window. A season-to-date baseline uses
only minutes and appearances at the opening snapshot. Do not interpret these
scores as pregame accuracy or completed multi-year forecast errors.

| Window | Outcome | Matched | Dated forecast RMSE | Season-to-date RMSE | Prior-window blend RMSE |
| --- | --- | ---: | ---: | ---: | ---: |
| Nov 21–Dec 4 | Games | 467 | 1.95 | 1.84 | — |
| Nov 21–Dec 4 | Conditional MPG | 404 | 6.15 | 4.85 | — |
| Nov 21–Dec 4 | Total minutes | 467 | 49.50 | 44.97 | — |
| Dec 4–17 | Games | 446 | 1.65 | 1.52 | 1.46 |
| Dec 4–17 | Conditional MPG | 369 | 6.36 | 4.98 | 4.98 |
| Dec 4–17 | Total minutes | 446 | 36.57 | 34.06 | 32.65 |

The blend weights learned from Nov 21–Dec 4 were 0.414 for the published GP
forecast and 0.246 for the published conditional MPG forecast; remaining
weight is on season-to-date. Total minutes are GP times MPG, not a separately
tuned estimate. These results warrant more frozen windows, not a switch.
The second window omitted 28 previously rostered players with non-reconciling
cumulative counts; no imputation. The second window's dated forecasts
underpredicted appearances (−0.38 games) but overpredicted conditional MPG
(+2.26). Nothing here changes any forecast consumed by the site.
