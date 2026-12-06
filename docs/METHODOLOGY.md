# PriceLens methodology & study guide

This document explains **what** each stage does, **why** it is done that way, and the **theory** behind it. It closes with likely interview questions. Read it next to the code: each section names the module that implements it.

---

## 0. The project in 60 seconds

> Grocery receipts record what people bought and at what price. I built a pipeline that cleans those receipts, works out from the prices alone when products were on promotion, and estimates how sensitive each product's demand is to price (its elasticity). It then compares promo weeks to regular weeks and simulates whether a promotion at a given discount would make or lose money. Real data never tells you the true elasticity, so I wrote a simulator that plants known elasticities and messy-data problems, and validated every stage against that ground truth. The key findings: a naive regression overstates price sensitivity by about 0.5, because promo weeks also carry a flyer/display boost. Promotions lifted units about 58% but usually lost gross profit; only elastic, supplier-funded products are worth promoting.

---

## 1. Data and the simulator (`simulate.py`)

### Why simulate?
You can't check a model against a truth you don't know. With real data you can only check fit (R², residuals), and a model can fit well and still give a badly biased elasticity. A simulator with a **known data-generating process (DGP)** lets you measure bias, RMSE and confidence-interval coverage directly. This is standard practice in econometrics (Monte Carlo studies).

### The data-generating process
- **22 products** in 6 categories, each with a planted elasticity (−0.5 for bananas to −2.4 for cola), a regular price and a unit cost (from a category margin).
- **900 loyalty customers** with heterogeneous trip frequency (Gamma-distributed) and product affinity (Gamma, mean 1, very skewed, so a few heavy buyers dominate). There are also about 60 anonymous baskets a day.
- **Day-of-week traffic:** Saturday traffic is about 1.6× Tuesday's.
- **Prices:** a regular price, plus some permanent changes (milk +12% is planted), plus 2–5 one-week promotions per product at depths of 10–30%.
- **Demand:** for each basket and product, `units ~ Poisson(rate × affinity × (price/base)^e × lift^promo × dip^post)`.
  - `lift = 1.10`: an extra non-price boost on promo weeks (flyer, end-cap display).
  - `dip`: demand in the week *after* a promo falls by 3–18% (by category), because shoppers stocked up. This is called **pull-forward**.
- Because the Poisson mean is multiplicative, the expected units per day follow `log E[units] = a + e·log(price) + log(lift)·promo + log(dip)·post + DOW`. **That is exactly the model we estimate**, so a correct method should recover `e`.

> **Lesson learned during the build:** the first version capped purchase probability at 95%. That cap quietly made deep discounts less effective than the planted elasticity, so every model looked biased. Getting the DGP exactly right matters as much as the model.

### The messiness injected
Name variants (`MILK 2L`, `milk  2L`, `CHKN BRST KG`), exact duplicate lines (POS double-posts), refunds (negative quantity), missing unit prices, price typos (×10), unparseable timestamps and test-mode scans. Rates are set in `config/default.yaml`.

---

## 2. Cleaning (`cleaning.py`)

Each rule fixes one kind of problem and is **logged** (`data_quality.csv`), so every dropped or changed row is accounted for. Order matters:

| # | Rule | Why |
|---|---|---|
| 1 | Drop exact duplicates | A double-post would inflate demand. We use `line_no` so that the same item legitimately scanned twice on two lines is **not** treated as a duplicate. |
| 2 | Drop unparseable timestamps | Every later step needs a date. |
| 3 | Standardise product names | Normalise (lower-case, collapse spaces, `2 L`→`2l`), then look up a name map for abbreviations. Otherwise one product is split into several "products" with fewer observations each. |
| 4 | Drop unknown products | Test scans and items not in the catalog. |
| 5 | Split out returns | A refund isn't negative demand on the day it happens; it would distort daily units. It is kept in its own table. |
| 6 | Impute missing price = `line_total / quantity` | The information is still there. |
| 7 | If `unit_price × qty ≠ line_total`, trust `line_total` | `line_total` is what the customer was actually charged. |
| 8 | Drop price outliers (>3× or <⅓ of the product-day median) | Remaining typos where both fields are wrong. This needs clean names first (rule 3), or the medians are wrong. |

Result: 597 of 71,841 rows removed; after cleaning, every surviving line's price equals the true shelf price.

---

## 3. Detecting promotions from prices (`detection.py`)

Receipts show the **price paid**, not whether something was "on sale". We need the **regular (reference) price**.

**Algorithm**
1. `regular_price[t] = max(price over the trailing 28 days)`. Retailers mark *down* from a regular price, so the recent maximum is a robust estimate of it. This is the standard "reference price" heuristic in retail analytics.
2. `discount = 1 − price / regular`. A day with discount ≥ 5% is a promo day.
3. If a "promo" lasts more than 21 days it isn't a promo; it's a **permanent price cut**. Restart the reference window at that point and recompute.
4. Steps in the regular price that persist for 14 or more days are logged as permanent changes. Increases show up immediately.

**Validation:** 100% day-level precision and recall, and all permanent changes found. **Caveat:** that is because simulated prices are clean (one shelf price per day). Real data with loyalty coupons, multi-buy deals ("2 for $5") or several stores needs tolerance bands and store-level series.

---

## 4. Features (`features.py`)

### The product × day panel
Lines are aggregated to one row per product per day, on a **complete grid**: days with zero sales are kept with `units = 0`, and the shelf price is carried forward. **Why:** zero-sale days are disproportionately high-price days. Dropping them removes exactly the observations that show demand falling, which biases elasticity toward zero.

### Pricing features
`price`, `regular_price`, `discount_depth`, `log_price`, `margin_pct_at_price`, and `cat_other_promo_share` (how many *other* products in the category are on promo, a hook for cannibalisation).

### Promotion features
`is_promo`, `promo_event_id`, `post_promo` (the 7 days after a promo), `days_since_promo`, `is_regular` (neither promo nor post-promo, a clean baseline).

### Purchase-frequency features (loyalty customers)
| Feature | Definition | What it tells you |
|---|---|---|
| `n_buyers` | distinct customers buying the product that day | reach |
| `penetration` | buyers ÷ loyalty shoppers in store that day | share of shoppers who bought it (controls for traffic) |
| `units_per_buyer` | loyalty units ÷ buyers | stock-up / quantity effect |
| inter-purchase time (IPT) | days between a customer's purchases of a product | purchase cycle; it lengthens after stock-up |
| `visits_per_week`, frequency segment | customer trip rate, split into light / medium / heavy terciles | who promos reach |
| `new_to_product` | no purchase of this product in the prior 56 days | does a promo recruit new buyers or subsidise existing ones? |

Decomposition worth knowing: **units = shoppers × penetration × units per buyer**. A promo can work through any of the three.

---

## 5. Price elasticity (`elasticity.py`)

### What elasticity is
`e = (% change in quantity) / (% change in price)`. With `e = −2`, a 1% price cut raises units by about 2%.
- `|e| > 1` is **elastic**: a price cut *raises revenue*, since R = p·q ⇒ %ΔR ≈ (1 + e)·%Δp.
- `|e| < 1` is **inelastic**: a price cut *lowers revenue*, and a price rise raises it. The planted milk hike shows this: +12% price, about −7% units, so revenue rises about 4%.
- **Profit-maximising margin (Lerner rule):** `(p − c)/p = 1/|e|`. A product with e = −2 "wants" a 50% margin. If an estimated |e| < 1, theory says raise the price, which is a sign that the estimate is noisy or that substitution limits apply.

### Why log-log?
If `q = A·p^e`, then `log q = log A + e·log p`, so the slope on log price *is* the elasticity, with a constant elasticity at every price level. It also makes multiplicative effects (day of week, promo lift) additive.

### Controls and omitted-variable bias
A regression slope is only "the effect of price" if nothing else that moves sales is correlated with price. Promo weeks have lower prices **and** a flyer/display boost. Leave out an `is_promo` dummy and the model credits the display boost to price: an **omitted-variable bias** that makes products look more elastic than they are. We control for:
- `is_promo`: the non-price promo effect
- `post_promo`: the pull-forward dip (otherwise post-promo weeks at regular price look like "low demand at high price")
- day of week (traffic) and a linear trend

**Measured:** the naive model (no controls) is biased by −0.48 on average, and its CIs cover the truth only 55% of the time.

### Identification: why pool?
Per product there are only 2–5 promo weeks. If a product's promos are all at the same depth, `log_price` and `is_promo` move *perfectly together* (collinear). The data can't say how much of the lift is price and how much is display. Per-product estimates are therefore extremely noisy (RMSE 1.26).

**Pooled model:** one regression across all products, with product intercepts, **product-specific price slopes**, but a **shared promo effect** and category-level post-promo dips:

```
units ~ C(product) + C(product):log_price + is_promo + C(category):post_promo + C(dow) + trend
```

Because the promo effect is common, it is pinned down by variation in depth *across* products, which frees each product's slope to be identified. The assumption is that display effects are similar across products; that is a modelling choice to state openly.

### OLS vs Poisson GLM
- **Log-OLS** models `E[log units]`. But `E[log y] ≠ log E[y]` (Jensen's inequality). For count data the gap is roughly `−1/(2μ)`, which is bigger when sales are small, i.e. on high-price days. That makes demand look like it falls faster with price than it really does: a **negative bias** (measured −0.19). It also can't use zero days (log 0 is undefined).
- **Poisson GLM** models `log E[units] = Xβ` directly on counts and keeps zero days. It is consistent as long as the *mean* is correctly specified, even if the data aren't really Poisson (quasi-likelihood). Robust (sandwich) standard errors fix the variance. **Measured bias: ≈ 0.**

### Robust standard errors
- **HC3** (for OLS): heteroskedasticity-consistent; it inflates each residual by its leverage, `1/(1−h)²`, which behaves better in modest samples.
- **HC0 sandwich** (for the GLM): it guards against over-dispersion, where variance exceeds the mean, as with real counts.

### Empirical-Bayes shrinkage (partial pooling)
Each product's slope `b_i` is a noisy measurement of its true elasticity. Assume true elasticities within a category scatter around a category mean `m_c` with spread `τ`:

```
shrunk_i = m_c + B_i (b_i − m_c),    B_i = τ² / (τ² + se_i²)
```

- Precise estimate (small `se`): `B ≈ 1`, so it barely moves.
- Noisy estimate (large `se`): it is pulled toward the category average.
- `τ²` is estimated from the data (variance of the estimates minus average sampling variance).

This is the same idea as a hierarchical / mixed model, in closed form. It trades a little bias for a big variance reduction and lowers RMSE (Stein's paradox). **Measured:** RMSE 0.21 → 0.20, and CI coverage 91% → 95%.

### Model selection
| model | bias | RMSE | 95% CI coverage |
|---|---|---|---|
| pooled_poisson_eb (**selected**) | −0.01 | 0.20 | 95% |
| pooled_poisson | 0.00 | 0.21 | 91% |
| pooled_ols_eb | −0.18 | 0.27 | 86% |
| pooled_ols | −0.19 | 0.31 | 91% |
| naive | −0.48 | 0.56 | 55% |
| per_product | −0.14 | 1.26 | 90% |

On real data you can't compute this table. You'd choose on theory (counts → Poisson), out-of-sample prediction and stability, which is exactly why the simulation matters.

### The big caveat: endogeneity
All of this assumes price changes are *as good as random* with respect to demand shocks. Real retailers cut prices when they expect weak demand, or match competitors, and that correlation biases observational elasticities. The gold standard is **randomised price tests**; the econometric fix is **instrumental variables** (e.g. wholesale cost shocks that move price but not demand). Say this unprompted in an interview.

---

## 6. Regular vs promotional periods (`promo_analysis.py`)

This part is model-free: it describes what happened.

- **Baseline:** for each promo event, the average units on *regular* days in the 4 weeks before it, **day-of-week adjusted**. A promo week contains a Saturday; if the baseline were a raw mean over mixed days, the lift would be wrong.
- **Lift** = promo-week units ÷ baseline − 1. **Post-promo dip** = following week ÷ baseline − 1.
- **Net incremental units** = (promo + post) − baseline over both weeks. The dip is subtracted, because ignoring pull-forward overstates promo value.
- **Incremental profit** = actual gross profit (promo + post weeks) + vendor funding − baseline gross profit − fixed promo cost.
- **Welch t-test** on daily units, promo vs regular. Welch rather than Student's t because the variances differ (promo days are more volatile).
- **Event study:** average the sales index by day relative to promo start across all 69 events. You can *see* the jump (about ×1.58), the drop below 1 the following week (about ×0.92), and the return to baseline.

**Findings:** units +58% in promo week but median gross profit −42% on promo days. Only 6 of 69 promos were profitable. Heavy shoppers account for about 61% of units both on promo and off, so promotions mostly **subsidise existing buyers** rather than recruiting new ones. The new-to-product share rises only slightly (25.7% vs 22.3%).

---

## 7. Promotion profitability simulation (`profitability.py`)

### The economics
For discount `d`, regular price `p`, unit cost `c`, regular margin `m = (p−c)/p`, vendor-funded share `f`, baseline daily units `q0`, promo length `L`, post window `P`:

```
promo units    = q0 · L · (1−d)^e · lift
post units     = q0 · P · dip
incr. profit   = (p(1−d) − c + f·d·p)·promo_units + (p−c)·post_units − (p−c)·q0·(L+P) − fixed
```

### Break-even (derive this on a whiteboard)
Ignoring dip and fixed cost, with no funding: regular profit per baseline unit is `m·p`; on promo it is `(m−d)·p`. To keep profit flat you need `q1·(m−d) ≥ q0·m`, so the

**required lift = q1/q0 − 1 = d / (m − d)**

| | margin 25% | 35% | 45% |
|---|---|---|---|
| 10% off | +67% | +40% | +29% |
| 20% off | +400% | +133% | +80% |
| 30% off | impossible | +600% | +200% |

With funding, replace `d` by `d·(1−f)`. This table is why most promos lose money, and why supplier funding is so important to retailers.

### Why Monte Carlo?
The elasticity, lift and dip are *estimates* with standard errors. Plugging in point estimates gives one number and hides the risk. Instead we draw 5,000 parameter sets from their sampling distributions (`e ~ N(ê, se)`, `lift ~ exp(N(b, se))`, …) and report:
- **expected incremental profit**
- a **90% interval** (5th–95th percentile)
- **P(profit > 0)**

**Recommendation rule:** pick the discount with the highest expected profit. If that's ≤ 0, or P(profit > 0) < 50%, recommend no promo.

**Result:** 4 of 22 products have a profitable depth: coffee, cola, orange juice and cereal, all elastic (|e| ≈ 1.7–2.2) and 50–60% supplier-funded. Fresh categories (no funding) never pay. Against the true parameters, go/no-go decisions match for 22/22 products, with zero regret.

### Caveats
Constant elasticity is extrapolated to the discount grid; there is no cannibalisation of substitutes, no basket halo (a promo can bring in traffic that buys other items), and no competitor response. Vendor funding is an input, not an estimate.

---

## 8. Software engineering

- **Installable package** (`src/` layout, `pyproject.toml`) with a CLI entry point: `pricelens run`.
- **Config-driven:** every threshold and business input lives in YAML, with nothing magic in the code; tests override config instead of patching code.
- **Pure functions per stage**, plus a thin orchestrator (`pipeline.py`) that returns all tables, so the notebook and CLI share one code path.
- **Tests (pytest, 22):** unit tests with hand-built inputs where the right answer is known (cleaning rules, a synthetic price series for detection, a break-even identity for profit, the EB shrinkage direction, Poisson recovering a planted elasticity); an end-to-end test on a small simulation; a CLI test.
- **CI (GitHub Actions):** lint (ruff), tests on Python 3.10 and 3.12, and a full pipeline smoke run on every push.
- **Reproducibility:** seeded RNGs; generated data is gitignored and rebuilt deterministically; real receipts never committed (`data/raw/` is gitignored).

---

## 9. Likely interview questions

**"Why not just regress quantity on price?"** Omitted variables (promo display, day of week, post-promo dip) bias it. Here the naive estimate was off by −0.48 on average.

**"How do you know your elasticities are right?"** On synthetic data, compare to the planted truth (RMSE 0.20, 95% coverage). On real data, you can't fully know: check out-of-sample prediction, sign and magnitude plausibility, stability across time windows, and ideally run price experiments.

**"Why Poisson instead of OLS on log units?"** Counts, zero days and Jensen's inequality. Log-OLS was biased by −0.19; Poisson by ≈ 0.

**"What is empirical-Bayes shrinkage and why use it?"** It is partial pooling: noisy product estimates borrow strength from their category. It lowers RMSE and improves CI coverage.

**"Your promo detection is 100% accurate. Isn't that suspicious?"** Yes, for real data. The simulator has one clean shelf price per day. Coupons, multi-buys and multiple stores would need tolerance rules. Be upfront about this.

**"Why did revenue go up but profit go down?"** Each promo unit earns a thinner margin; the break-even lift is `d/(m−d)`. Volume up 58% at 20% off and 30% margin falls far short of the +200% needed.

**"What's pull-forward and how did you measure it?"** Shoppers stock up, so the next week dips. Measured with a post-promo dummy in the model and directly in the event study (about −8%).

**"What would you do next with real data?"** Handle endogeneity (instruments or experiments), add cross-elasticities and cannibalisation, model at store level with hierarchical pooling, add basket-level halo effects, and run price tests to validate.

**"Biggest thing you learned?"** Validate against a known truth. My first simulator had a subtle cap that made every model look biased; without ground truth I'd never have caught it.

---

## 10. Glossary

- **Elasticity:** % change in quantity per 1% change in price.
- **Regular / reference price:** the "normal" shelf price that a promotion is measured against.
- **TPR (temporary price reduction):** a time-limited discount, i.e. a promotion.
- **Lift:** promo-period volume ÷ baseline − 1.
- **Pull-forward / post-promo dip:** future demand brought forward by stock-up.
- **Penetration:** share of shoppers who bought the product.
- **IPT:** inter-purchase time.
- **Vendor / trade funding:** the supplier reimburses part of the markdown.
- **HC3 / sandwich SE:** standard errors valid under heteroskedasticity.
- **Empirical Bayes:** estimating the prior from the data, then shrinking estimates toward it.
- **Endogeneity:** the regressor (price) is correlated with the error (unobserved demand shocks), so estimates are biased.
- **Regret:** profit lost by our decision vs the decision made with the true parameters.
