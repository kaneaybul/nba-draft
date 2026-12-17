# Trade Finder

Run from the repo root with the frontend dependencies installed and the published data available.

```sh
npm ci --prefix frontend
python3 script/trade_finder/build_trade_suggestions.py
python3 -m unittest script.trade_finder.test_title_model
python3 -m script.trade_finder.validate_model
npm run build --prefix frontend
```

The existing daily job calls the builder after installing the frontend. The only generated file is `frontend/public/data/trade_suggestions.json`. The app and feed must be released together.

## How to read a gain

A gain of 0.01 means one additional expected title per 100 comparable ten-season periods. The score is the geometric mean of positive changes in expected championships. Each proposal starts from the same league. Alternatives often spend the same assets, so don't add their gains together.

- The first five seasons use a constrained rotation, the existing Total nowcast, projected workloads and dated aging estimates. Adjacent position eligibility follows the existing share rules. The optimizer uses replacement players for uncovered minutes. SKILL is descriptive.
- Years two through five use the annual v22 contract adjustment once. Years six through ten allocate only the remaining v22 player tail across its aging and control path. The 8% DCF rate converts PV to flows. Championships have equal weight across seasons.
- Draft rights generate an equivalent production stream beginning after the draft. An outgoing pick loses that stream. Whole rights are repriced using a first-order change in expected draft slot. Conditional holdings stay at their published prices and cannot be transferred here. The UI lists the highest title gain using each pick in published deals, including the rest of its package.
- December forecast errors are pooled by age and horizon. These measure later changes in estimated impact among observed players, with survivorship bias. Prior-season playoff scores fit game odds. A best-of-seven bracket against representative seeds produces a lookup curve. Fifteen weighted strength scenarios and annual league normalization approximate title odds. This is a generic field, without exact conference paths or a separate playoff rotation.
- Cross-team forecast dispersion uses correlations of historical December asset flows with subsequent scoring margins. Years three and four are pooled and extrapolated thereafter. Long-term estimates are especially uncertain. There is no terminal value after year ten.

## Search limits

Offer construction is bounded by salary and DCF neighbors, available whole picks, and sampled multi-team routes. A bid is the largest sampled net DCF return that improved the buyer. The ask is the smallest sampled return that improved the seller. Different packages at the same value can have different results. There is no claim of market equilibrium.

The Python screen excludes uncertain transferable picks and checks affected consecutive first-round years. The budget policy allows a projected top-three title team up to two consecutive over-apron seasons within the five available years of books. Future commitments are incomplete. Prior-year overages and unobserved future signings are outside the screen.

The Node adapter bundles the same contract and trade checks as the UI. Failures and unresolved assets are excluded before market comparison. Warnings remain visible. Missing deadlines, incomplete contracts, pick freezes, consent and other unresolved terms require review. Trade Machine's independent asset-value verdict does not control the title objective.

The offline diagnostic evaluates playoff game predictions using earlier seasons only. Its GM comparison is a sensitivity test on the published opportunity set, not an independent test of realized championships.
