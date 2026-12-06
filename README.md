# PriceLens: receipt-driven price elasticity & promotion profitability

PriceLens turns raw grocery receipt lines into answers to three pricing questions:

1. **How sensitive is demand to price?** (own-price elasticity per product)
2. **What actually happens during a promotion?** (lift, post-promo dip, who buys)
3. **Which promotions make money, and at what discount depth?** (Monte Carlo profit simulation)

It cleans the receipts in Pandas; builds pricing, promotion and purchase-frequency features; estimates elasticity with Statsmodels (pooled Poisson GLM plus empirical-Bayes shrinkage); compares regular-price and promotional periods; and simulates promo profitability under parameter uncertainty.

Because real receipts never reveal the *true* elasticity, PriceLens ships with a simulator that plants a known ground truth and then dirties the data. **Every stage is validated against that truth.**

![elasticity vs truth](reports/figures/elasticity_vs_truth.png)

## Headline results (synthetic data, 26 weeks, 22 products, ~72k receipt lines)

| Stage | Result |
|---|---|
| Cleaning | 597 bad rows removed; 10.6k name variants standardised, plus repaired prices. Every rule is logged in `data_quality.csv` |
| Promo detection | 69 promo events and 6 permanent price changes found from prices alone; 100% precision and recall vs truth |
| Elasticity | Selected model RMSE **0.20** vs truth, bias ≈ 0, 95% CI coverage **95%**. A naive log-log model: RMSE 0.56, biased by −0.48 |
| Promo periods | Promo-week units **+58%**, following week **−8%** (pull-forward). Median gross profit on promo days **−42%** |
| History | Only **6 of 69** past promos were profitable after the dip, vendor funding and fixed costs |
| Simulation | 4 of 22 products have a profitable promo depth (elastic *and* supplier-funded). Go/no-go matches the true-parameter optimum for **22/22** products |

Full numbers: [`reports/SUMMARY.md`](reports/SUMMARY.md). Method and theory: [`docs/METHODOLOGY.md`](docs/METHODOLOGY.md). Narrative walkthrough: [`notebooks/01_pricelens_walkthrough.ipynb`](notebooks/01_pricelens_walkthrough.ipynb).

## Quickstart

```bash
python -m venv .venv && source .venv/bin/activate     # Windows: .venv\Scripts\activate
pip install -e ".[dev]"

pricelens run          # simulates data if none exists, then runs every stage (~3 s)
pytest                 # 22 tests
```

Outputs go to `reports/tables/*.csv`, `reports/figures/*.png` and `reports/SUMMARY.md`.

Other commands:

```bash
pricelens simulate                          # regenerate synthetic receipts + ground truth
pricelens run --raw data/raw/receipts.csv   # run on your own receipts
pricelens run --config config/my.yaml       # change thresholds, costs, discounts, seeds
make notebook                               # re-execute the walkthrough notebook
```

## Pipeline

```
raw receipts ─► cleaning ─► product×day panel ─► promo detection ─► features ─┬─► elasticity (Statsmodels)
 (POS lines)    (DQ log)    (zero days kept)     (regular price)    (price,    │        │
                                                                     promo,    ├─► regular vs promo comparison
                                                                     frequency)│        │
                                                                               └─► profit simulation ─► recommendations
```

| Module | What it does |
|---|---|
| `simulate.py` | Baskets from 900 loyalty customers plus anonymous shoppers; Poisson demand with known elasticities, promo lift and post-promo dips; then injects messy-data problems |
| `cleaning.py` | Deduplicates, parses timestamps, maps names to the catalog, splits out returns, repairs or imputes prices, drops outliers. Logs every rule |
| `detection.py` | Trailing-max reference price → promo days, promo events, permanent changes |
| `features.py` | Complete product×day grid; discount depth, post-promo window, days since promo; penetration, units per buyer, inter-purchase time, frequency segments, new-to-product buyers |
| `elasticity.py` | Naive, per-product and pooled log-OLS (HC3); pooled Poisson GLM; empirical-Bayes shrinkage; scoring vs truth |
| `promo_analysis.py` | Period summary (Welch t-tests), event-level incremental profit, event study, buyer mix |
| `profitability.py` | Closed-form break-even plus a Monte Carlo profit distribution per product × discount; recommendations; oracle regret check |
| `pipeline.py` / `cli.py` / `report.py` / `plots.py` | Orchestration, CLI, markdown summary, figures |

All thresholds and business inputs (fixed promo cost, vendor funding by category, discount grid) live in [`config/default.yaml`](config/default.yaml).

## Using real data

Put receipts in `data/raw/` (gitignored, never committed) with at least `transaction_id, timestamp, product_name, quantity, unit_price, line_total`; `customer_id` and `line_no` are optional. Provide `product_catalog.csv` (`product_name, category, unit_cost`) and, optionally, a `product_name_map.csv` for abbreviations. On real data the `validation_*` tables are skipped, because there is no ground truth.

## Limitations

- **Endogeneity:** the model treats price changes as exogenous. Real retailers set prices in response to expected demand and competitors, which biases observational elasticities. Remedies are instruments (e.g. cost shocks) or randomised price tests.
- **Own-price only:** no cross-elasticities, cannibalisation or basket halo. `cat_other_promo_share` is computed as a starting point.
- **Single store, constant elasticity, 26 weeks:** no seasonality, competitor prices or inventory constraints.
- **The simulator and the model share a functional form,** so real data will be harder. Detection is perfect here because prices are clean, and real data with coupons or mixed prices would need tolerance rules.

## Project structure

```
├── config/default.yaml          # every threshold & business input
├── src/pricelens/               # installable package (see table above)
├── tests/                       # pytest: unit tests per module + end-to-end run
├── notebooks/01_pricelens_walkthrough.ipynb
├── docs/METHODOLOGY.md          # the theory, formulas, and design decisions
├── data/raw/                    # real receipts (gitignored)
├── data/sample/product_name_map.csv
├── data/generated/              # synthetic data + truth (gitignored, rebuilt by `pricelens simulate`)
├── reports/{tables,figures,SUMMARY.md}
└── .github/workflows/ci.yml     # lint + tests + pipeline smoke run on every push
```
