# Trade Finder

Run from the repo root with synchronized 2027 data. Release the component and generated feed together.

```sh
npm ci --prefix frontend
python3 script/trade_finder/build_trade_suggestions.py
python3 -m unittest script.trade_finder.test_title_model
python3 -m script.trade_finder.validate_model
npm run build --prefix frontend
```

## Decision rule

Each team compares the deal with holding. Gain is the change in the dollar equivalent of five seasons of championship odds plus remaining discounted asset value. Each side must gain. A side giving up title equity must also gain DCF at both the published and control-adjusted prices. The score is the geometric mean of team gains. Teams may trade present contention for future assets.

- The current season keeps Player Impact Total. Forecasts use dated aging and workload estimates. Year five carries forward year four’s workload because the last column covers only a partial year. Players compete for 48 minutes per position in order of impact. Observed position shares partition available minutes. Unfilled minutes receive replacement production.
- Contract years include options and non-guaranteed seasons. For the first lapse within five years, a logistic fit estimates return from healthy minutes using June players listed as July free agents and observed on the same team in December. Apply this probability once to later minutes and NBA-derived cash flows, including the tail. This pooled estimate ignores differences in restricted rights and future extension terms. The rookie draft prior stays intact. No other feature consumes this adjustment.
- Prior playoff games fit a game curve. A best-of-seven bracket against representative seeds maps team strength to title odds. Integrate the interpolated curve analytically against normal forecast errors, using the same variance before and after. Normalize jointly across teams each season. Late-year estimates are especially uncertain as unsigned slots increase.
- Price a unit of net rating at one reporting cap divided by five average players’ advantage over replacement. Convert annual title changes at the greater of the team and league marginal title returns for that unit. This limits the price a favorite pays when it could add production elsewhere. Discount at the v22 rate and prorate the current season. The UI also reports the undiscounted change in expected championships.
- Subtract the explicit NBA production being replaced from control-adjusted DCF. The balance retains payroll economics, prior value and the discounted tail. Picks transfer once at published v22 DCF. There is no forecast of subsequent trades, pick repricing or offseason signings.

## Scope and checks

The search tests singles, salary and value neighbors for two-for-one and two-for-two deals, and salary-matched three-team cycles. Two-team offers choose the feasible pick payment nearest equal gains from the enumerated menu of clear whole rights. The shared Trade Machine runs on selected terms. A failed check drops the offer without retrying another price. Warnings remain visible. Missing calendar dates and uncertain contract terms need review.

Second-apron exceptions require top-three projected odds in each overage season and no more than two consecutive years over the line within the five available books. Prior overages and future signings are outside this screen.

The market shows sampled two-team net returns for a single outgoing player plus optional picks. Competing offers can displace weaker alternatives. A team page shows at most one sale per leading outgoing asset by absolute v22 value. Offers are alternatives and cannot be added together.

The diagnostic checks playoff game calibration on later seasons and replays fixed terms under narrower position shares. Pass an earlier same-date feed as an optional argument to compare versions. These checks measure sensitivity. They cannot establish future title outcomes or GM acceptance.
