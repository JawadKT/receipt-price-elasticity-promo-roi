"""Promotion profitability simulation (Monte Carlo).

For a promo of depth d lasting L days, followed by a P-day pull-forward window:

    promo units    = q0 * L * (1 - d) ** e * lift        # price effect x flyer/display lift
    post units     = q0 * P * dip                         # stock-up pulls demand forward
    baseline units = q0 * (L + P)                         # what we'd sell with no promo

    incremental profit = (p(1-d) - c + f*d*p) * promo_units + (p - c) * post_units
                         - (p - c) * baseline_units - fixed_cost

where f is the vendor-funded share of the markdown (suppliers often reimburse
part of a temporary price reduction).

Revenue can rise while profit falls: each discounted unit earns a thinner margin.
The closed-form break-even (ignoring dip and fixed cost) says the promo-week volume
lift must exceed  d' / (m - d'),  where m = (p - c) / p is the regular-price margin and
d' = d * (1 - f) is the discount the retailer actually pays for. With no funding, a
20% discount at a 30% margin needs +200% volume just to break even.

Elasticity, lift and dip are uncertain, so we draw them from their estimated
sampling distributions and report the *distribution* of incremental profit:
expected value, a 90% interval, and P(profit > 0).
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from .promo_analysis import dow_factors


def breakeven_lift(discount: float | np.ndarray, margin: float | np.ndarray, funding: float = 0.0):
    """Required promo-period volume lift to keep gross profit flat (no dip, no fixed cost)."""
    discount = np.asarray(discount, float) * (1 - funding)
    margin = np.asarray(margin, float)
    with np.errstate(divide="ignore", invalid="ignore"):
        return np.where(discount < margin, discount / (margin - discount), np.inf)


def promo_outcome(price, cost, q0, discount, elasticity, lift=1.0, dip=1.0,
                  promo_days=7, post_days=7, fixed_cost=0.0, funding=0.0) -> dict[str, np.ndarray]:
    """Vectorised over elasticity / lift / dip draws."""
    e, lift, dip = np.asarray(elasticity, float), np.asarray(lift, float), np.asarray(dip, float)
    promo_price = price * (1 - discount)
    promo_units = q0 * promo_days * (1 - discount) ** e * lift
    post_units = q0 * post_days * dip
    base_units = q0 * (promo_days + post_days)
    funded = funding * discount * price                  # supplier reimbursement per promo unit
    profit = ((promo_price - cost + funded) * promo_units + (price - cost) * post_units
              - (price - cost) * base_units - fixed_cost)
    revenue = promo_price * promo_units + price * post_units - price * base_units
    spend = (discount * price - funded) * promo_units + fixed_cost   # retailer's net promo investment
    return {"incremental_profit": profit, "incremental_revenue": revenue,
            "incremental_units": promo_units + post_units - base_units, "promo_spend": spend}


def baselines(daily: pd.DataFrame, weeks: int = 8) -> pd.DataFrame:
    """Current regular price and DOW-adjusted regular-day demand over the last `weeks` weeks."""
    f = dow_factors(daily)
    cutoff = daily.date.max() - pd.Timedelta(weeks=weeks)
    recent = daily[(daily.date > cutoff) & daily.is_regular]
    b = (recent.assign(adj=recent.units / recent.dow.map(f))
         .groupby("product_name").agg(baseline_daily_units=("adj", "mean")).reset_index())
    last = daily.sort_values("date").groupby("product_name").tail(1)
    b = b.merge(last[["product_name", "category", "regular_price", "unit_cost"]], on="product_name")
    b["margin_pct"] = 1 - b.unit_cost / b.regular_price
    return b


def _effect(effects: pd.DataFrame, name: str) -> tuple[float, float]:
    r = effects[effects.effect == name]
    return (float(r.coef.iloc[0]), float(r.se.iloc[0])) if len(r) else (0.0, 0.0)


def funding_share(cfg: dict, category: str) -> float:
    return float((cfg.get("vendor_funding_share") or {}).get(category, 0.0))


def simulate_scenarios(base: pd.DataFrame, elasticities: pd.DataFrame, effects: pd.DataFrame,
                       cfg: dict) -> pd.DataFrame:
    rng = np.random.default_rng(cfg["seed"])
    n = cfg["n_draws"]
    L, P, fixed = cfg["promo_length_days"], cfg["post_window_days"], cfg["fixed_cost_per_promo"]
    lift_b, lift_se = _effect(effects, "promo_nonprice_lift")
    m = base.merge(elasticities[["product_name", "elasticity", "se"]], on="product_name")
    rows = []
    for _, r in m.iterrows():
        dip_b, dip_se = _effect(effects, f"post_promo_{r.category}")
        e = rng.normal(r.elasticity, r.se, n)
        lift = np.exp(rng.normal(lift_b, lift_se, n))
        dip = np.exp(rng.normal(dip_b, dip_se, n))
        f = funding_share(cfg, r.category)
        for d in cfg["discounts"]:
            o = promo_outcome(r.regular_price, r.unit_cost, r.baseline_daily_units, d, e, lift, dip, L, P, fixed, f)
            pi = o["incremental_profit"]
            rows.append({
                "product_name": r.product_name, "category": r.category, "discount": d,
                "regular_price": r.regular_price, "unit_cost": r.unit_cost, "margin_pct": r.margin_pct,
                "vendor_funding_share": f,
                "baseline_daily_units": r.baseline_daily_units, "elasticity": r.elasticity,
                "expected_promo_lift_pct": float(np.mean((1 - d) ** e * lift) - 1),
                "breakeven_lift_pct": float(breakeven_lift(d, r.margin_pct, f)),
                "exp_incremental_units": float(o["incremental_units"].mean()),
                "exp_incremental_revenue": float(o["incremental_revenue"].mean()),
                "exp_incremental_profit": float(pi.mean()),
                "profit_p05": float(np.percentile(pi, 5)), "profit_p95": float(np.percentile(pi, 95)),
                "prob_profitable": float((pi > 0).mean()),
                "exp_roi": float(pi.mean() / o["promo_spend"].mean()),
            })
    return pd.DataFrame(rows)


def recommend(scen: pd.DataFrame, min_prob: float = 0.5) -> pd.DataFrame:
    """Best discount per product by expected profit; 'no promo' if nothing beats doing nothing."""
    best = scen.loc[scen.groupby("product_name").exp_incremental_profit.idxmax()].copy()
    ok = (best.exp_incremental_profit > 0) & (best.prob_profitable >= min_prob)
    best["recommendation"] = np.where(ok, "promote at " + (best.discount * 100).round().astype(int).astype(str) + "%",
                                      "do not promote")
    best["recommended_discount"] = np.where(ok, best.discount, 0.0)
    cols = ["product_name", "category", "recommendation", "recommended_discount", "elasticity", "margin_pct",
            "vendor_funding_share",
            "exp_incremental_profit", "profit_p05", "profit_p95", "prob_profitable", "exp_roi"]
    return best[cols].sort_values("exp_incremental_profit", ascending=False).reset_index(drop=True)


def oracle_check(base: pd.DataFrame, truth: pd.DataFrame, recs: pd.DataFrame, cfg: dict) -> pd.DataFrame:
    """Synthetic only: what would the *true* parameters recommend, and what does our choice cost?"""
    rows = []
    t = base.merge(truth, on=["product_name", "category"])
    L, P, fixed = cfg["promo_length_days"], cfg["post_window_days"], cfg["fixed_cost_per_promo"]
    for _, r in t.iterrows():
        def true_profit(d, r=r):
            if d == 0:
                return 0.0
            return float(promo_outcome(r.regular_price, r.unit_cost, r.baseline_daily_units, d,
                                       r.true_elasticity, r.true_promo_lift, 1 - r.true_pullforward,
                                       L, P, fixed, funding_share(cfg, r.category))["incremental_profit"])
        options = [0.0] + list(cfg["discounts"])
        profits = {d: true_profit(d) for d in options}
        best_d = max(profits, key=profits.get)
        chosen = float(recs.loc[recs.product_name == r.product_name, "recommended_discount"].iloc[0])
        rows.append({"product_name": r.product_name, "oracle_discount": best_d, "chosen_discount": chosen,
                     "oracle_profit": profits[best_d], "chosen_true_profit": profits[chosen],
                     "regret": profits[best_d] - profits[chosen],
                     "same_go_no_go": (best_d > 0) == (chosen > 0)})
    return pd.DataFrame(rows)
