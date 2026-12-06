"""Own-price elasticity estimation with Statsmodels.

Elasticity e = % change in quantity / % change in price. In a log-log model

    log(units) = a + e * log(price) + controls + error

the slope on log(price) *is* the elasticity: a 1% price cut changes units by ~ -e %.

Models (all reported, so you can see why the final choice was made):

* ``naive``          per product: log_units ~ log_price. No controls -> the extra
                     flyer/display lift on promo days gets wrongly credited to price.
* ``per_product``    per product: + is_promo + post_promo + day-of-week + trend. Often
                     *not identified*: if a product only had one promo depth, price and
                     the promo flag move together perfectly (collinear).
* ``pooled_ols``     one panel regression over all products: product intercepts,
                     product-specific price slopes, a *shared* promo lift, category
                     post-promo dips, day-of-week and trend. Sharing the promo effect
                     across products is what makes each slope identifiable.
                     HC3 heteroskedasticity-robust standard errors.
* ``pooled_poisson`` same right-hand side as a Poisson GLM (log link) on raw units.
                     Handles zero-sales days and avoids the log-transform bias of OLS.
* ``*_eb``           empirical-Bayes shrinkage of noisy product slopes toward their
                     category average (precision-weighted "partial pooling").
"""
from __future__ import annotations

import re
import warnings

import numpy as np
import pandas as pd
import statsmodels.api as sm
import statsmodels.formula.api as smf
from scipy import stats

CONTROLS = "is_promo + post_promo + C(dow) + trend"
POOLED_RHS = ("C(product_name) + C(product_name):log_price + is_promo + C(category):post_promo"
              " + C(dow) + trend")
_SLOPE = re.compile(r"C\(product_name\)\[(.+)\]:log_price")


def _prep(daily: pd.DataFrame) -> pd.DataFrame:
    d = daily.copy()
    d["is_promo"] = d["is_promo"].astype(int)
    d["post_promo"] = d["post_promo"].astype(int)
    return d


def _row(product, model, b, se, dof, n, identified=True, extra=None):
    crit = stats.t.ppf(0.975, dof) if dof and dof > 0 else 1.96
    p = 2 * stats.t.sf(abs(b / se), dof) if se and np.isfinite(se) and se > 0 else np.nan
    r = {"product_name": product, "model": model, "elasticity": b, "se": se,
         "ci_low": b - crit * se, "ci_high": b + crit * se, "p_value": p, "n_obs": n, "identified": identified}
    if extra:
        r.update(extra)
    return r


# --------------------------------------------------------------------------- per-product models
def fit_per_product(daily: pd.DataFrame, min_days=28, min_unique_prices=3, cov_type="HC3") -> pd.DataFrame:
    rows = []
    d = _prep(daily)
    for name, g in d.groupby("product_name"):
        g = g[g.units > 0]
        if len(g) < min_days or g.price.nunique() < min_unique_prices:
            continue
        naive = smf.ols("log_units ~ log_price", g).fit(cov_type=cov_type)
        rows.append(_row(name, "naive", naive.params["log_price"], naive.bse["log_price"], naive.df_resid, len(g)))

        model = smf.ols(f"log_units ~ log_price + {CONTROLS}", g)
        X = model.exog
        rank_ok = np.linalg.matrix_rank(X) == X.shape[1]
        cond = np.linalg.cond(X)
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")      # singular designs are flagged below, not hidden
            full = model.fit(cov_type=cov_type)
        identified = bool(rank_ok and cond < 1e6 and np.isfinite(full.bse["log_price"]) and full.bse["log_price"] < 5)
        rows.append(_row(name, "per_product", full.params["log_price"], full.bse["log_price"], full.df_resid, len(g), identified,
                         {"condition_number": cond}))
    return pd.DataFrame(rows)


# --------------------------------------------------------------------------- pooled models
def fit_pooled(daily: pd.DataFrame, cov_type="HC3"):
    """Returns (slopes table, statsmodels OLS result, statsmodels Poisson result)."""
    d = _prep(daily)
    pos = d[d.units > 0]
    ols = smf.ols(f"log_units ~ {POOLED_RHS}", pos).fit(cov_type=cov_type)
    poi = smf.glm(f"units ~ {POOLED_RHS}", d, family=sm.families.Poisson()).fit(cov_type="HC0")

    n_by_prod_pos = pos.groupby("product_name").size()
    n_by_prod = d.groupby("product_name").size()
    rows = []
    for res, model, counts in [(ols, "pooled_ols", n_by_prod_pos), (poi, "pooled_poisson", n_by_prod)]:
        for term in res.params.index:
            m = _SLOPE.fullmatch(term)
            if m:
                rows.append(_row(m.group(1), model, res.params[term], res.bse[term], res.df_resid,
                                 int(counts[m.group(1)])))
    return pd.DataFrame(rows), ols, poi


def promo_effects(res, model: str) -> pd.DataFrame:
    """Shared promo lift and category post-promo dips as multiplicative effects."""
    rows = []
    for term in res.params.index:
        if term == "is_promo" or term.endswith(":post_promo"):
            b, se = res.params[term], res.bse[term]
            label = "promo_nonprice_lift" if term == "is_promo" else "post_promo_" + re.search(r"\[(.+)\]", term).group(1)
            rows.append({"model": model, "effect": label, "coef": b, "se": se,
                         "multiplier": np.exp(b), "mult_low": np.exp(b - 1.96 * se), "mult_high": np.exp(b + 1.96 * se)})
    return pd.DataFrame(rows)


# --------------------------------------------------------------------------- shrinkage
def empirical_bayes(est: pd.DataFrame, categories: pd.DataFrame) -> pd.DataFrame:
    """Shrink each product's slope toward its category's precision-weighted mean.

    shrunk = m_c + B * (b - m_c),   B = tau^2 / (tau^2 + se^2)

    tau^2 (true between-product spread) is estimated by method of moments: observed
    variance of the estimates minus the average sampling variance. Precise estimates
    (small se) barely move; noisy ones are pulled toward the category average.
    """
    e = est.merge(categories, on="product_name", how="left").copy()
    w = 1 / e.se ** 2
    cat_mean = (e.elasticity * w).groupby(e.category).sum() / w.groupby(e.category).sum()
    e["category_mean"] = e.category.map(cat_mean)
    resid = e.elasticity - e.category_mean
    tau2 = max(float(resid.var(ddof=1) - (e.se ** 2).mean()), 1e-4)
    B = tau2 / (tau2 + e.se ** 2)
    out = e.assign(elasticity=e.category_mean + B * resid, se=np.sqrt(B) * e.se,
                   shrink_weight=B, tau=np.sqrt(tau2))
    out["ci_low"] = out.elasticity - 1.96 * out.se
    out["ci_high"] = out.elasticity + 1.96 * out.se
    out["p_value"] = 2 * stats.norm.sf(abs(out.elasticity / out.se))
    out["model"] = est["model"].iloc[0] + "_eb"
    return out.drop(columns=["category", "category_mean"])


# --------------------------------------------------------------------------- orchestration
def estimate_all(daily: pd.DataFrame, cfg: dict):
    """Fit every model. Returns (long estimates table, promo effects table, fitted results)."""
    per = fit_per_product(daily, cfg["min_days"], cfg["min_unique_prices"], cfg["cov_type"])
    pooled, ols, poi = fit_pooled(daily, cfg["cov_type"])
    cats = daily[["product_name", "category"]].drop_duplicates()
    parts = [per, pooled]
    if cfg.get("shrinkage", True):
        for m in ["pooled_ols", "pooled_poisson"]:
            parts.append(empirical_bayes(pooled[pooled.model == m].reset_index(drop=True), cats))
    est = pd.concat(parts, ignore_index=True)
    effects = pd.concat([promo_effects(ols, "pooled_ols"), promo_effects(poi, "pooled_poisson")], ignore_index=True)
    return est, effects, {"pooled_ols": ols, "pooled_poisson": poi}


def compare_to_truth(est: pd.DataFrame, truth: pd.DataFrame) -> pd.DataFrame:
    """Synthetic-data only: how close is each model to the planted elasticities?"""
    m = est.merge(truth[["product_name", "true_elasticity"]], on="product_name")
    m = m[m.identified.fillna(True).astype(bool)]
    m["err"] = m.elasticity - m.true_elasticity
    m["covered"] = (m.true_elasticity >= m.ci_low) & (m.true_elasticity <= m.ci_high)
    g = m.groupby("model")
    return pd.DataFrame({
        "products": g.size(),
        "bias": g.err.mean(), "mae": g.err.apply(lambda x: x.abs().mean()),
        "rmse": g.err.apply(lambda x: np.sqrt((x ** 2).mean())),
        "ci95_coverage": g.covered.mean(), "median_se": g.se.median(),
    }).reset_index().sort_values("rmse")
