"""Feature engineering: product-day panel, pricing/promo features, purchase frequency.

Three feature families (mirrors the project description):

* **Pricing**   - paid price, regular price, discount depth, log prices, category promo pressure
* **Promotion** - promo flag/event id, post-promo window, days since last promo
* **Purchase frequency** - buyers, penetration, units per buyer, inter-purchase time,
  customer visit frequency segments, new-to-product buyers
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from .detection import detect


# --------------------------------------------------------------------------- panel
def build_daily_panel(lines: pd.DataFrame) -> pd.DataFrame:
    """Aggregate receipt lines to a *complete* product x day grid.

    Zero-sales days are kept (units = 0). Dropping them would bias elasticity:
    the days with no sales are disproportionately high-price days.
    """
    g = lines.groupby(["product_name", "date"])
    daily = g.agg(units=("quantity", "sum"), revenue=("line_total", "sum"),
                  n_lines=("quantity", "size"), n_baskets=("transaction_id", "nunique"),
                  n_buyers=("customer_id", "nunique"), price=("unit_price", "median")).reset_index()
    loyal_units = (lines[lines.customer_id.notna()].groupby(["product_name", "date"])["quantity"]
                   .sum().rename("loyalty_units"))
    daily = daily.merge(loyal_units, on=["product_name", "date"], how="left")

    products = lines[["product_name", "category"]].drop_duplicates()
    dates = pd.date_range(lines.date.min(), lines.date.max(), freq="D")
    grid = pd.MultiIndex.from_product([products.product_name, dates], names=["product_name", "date"]).to_frame(index=False)
    daily = grid.merge(daily, on=["product_name", "date"], how="left").merge(products, on="product_name")
    for c in ["units", "revenue", "n_lines", "n_baskets", "n_buyers", "loyalty_units"]:
        daily[c] = daily[c].fillna(0)
    # price on a no-sale day is unobserved; carry the last shelf price forward
    daily["price"] = daily.groupby("product_name")["price"].transform(lambda s: s.ffill().bfill())

    store = lines.groupby("date").agg(store_baskets=("transaction_id", "nunique"),
                                      loyalty_shoppers=("customer_id", "nunique")).reset_index()
    daily = daily.merge(store, on="date", how="left")
    return daily.sort_values(["product_name", "date"]).reset_index(drop=True)


# --------------------------------------------------------------------------- pricing + promo
def add_price_promo_features(daily: pd.DataFrame, catalog: pd.DataFrame, det_cfg: dict):
    ann, events, perms = detect(
        daily, window=det_cfg["reference_window_days"], min_discount=det_cfg["promo_min_discount"],
        max_promo_days=det_cfg["max_promo_days"], permanent_min_change=det_cfg["permanent_min_change"],
        post_window=det_cfg["post_promo_window_days"])
    ann = ann.merge(catalog[["product_name", "unit_cost"]], on="product_name", how="left")
    ann["log_price"] = np.log(ann["price"])
    ann["log_regular_price"] = np.log(ann["regular_price"])
    ann["log_units"] = np.log(ann["units"].where(ann["units"] > 0))
    ann["dow"] = ann["date"].dt.day_of_week
    ann["week"] = ((ann["date"] - ann["date"].min()).dt.days // 7).astype(int)
    ann["trend"] = (ann["date"] - ann["date"].min()).dt.days / 7.0
    ann["gross_profit"] = ann["revenue"] - ann["unit_cost"] * ann["units"]
    ann["margin_pct_at_price"] = 1 - ann["unit_cost"] / ann["price"]
    ann["is_regular"] = ~ann["is_promo"] & ~ann["post_promo"]
    # promo pressure from *other* items in the same category (possible cannibalisation)
    cat_promos = ann.groupby(["category", "date"])["is_promo"].transform("sum")
    cat_n = ann.groupby(["category", "date"])["is_promo"].transform("size")
    ann["cat_other_promo_share"] = ((cat_promos - ann["is_promo"]) / (cat_n - 1).clip(lower=1)).round(3)
    return ann, events, perms


# --------------------------------------------------------------------------- purchase frequency
def add_frequency_features(daily: pd.DataFrame) -> pd.DataFrame:
    d = daily.copy()
    d["penetration"] = d["n_buyers"] / d["loyalty_shoppers"].replace(0, np.nan)   # share of shoppers who bought it
    d["units_per_buyer"] = d["loyalty_units"] / d["n_buyers"].replace(0, np.nan)
    d["units_per_line"] = d["units"] / d["n_lines"].replace(0, np.nan)
    return d


def customer_table(lines: pd.DataFrame) -> pd.DataFrame:
    """One row per loyalty customer: trip frequency, spend, recency and a frequency segment."""
    loyal = lines[lines.customer_id.notna()]
    end = lines.date.max()
    span_weeks = (lines.date.max() - lines.date.min()).days / 7 + 1 / 7
    c = loyal.groupby("customer_id").agg(
        visits=("transaction_id", "nunique"), spend=("line_total", "sum"),
        units=("quantity", "sum"), first_visit=("date", "min"), last_visit=("date", "max"),
        distinct_products=("product_name", "nunique")).reset_index()
    c["visits_per_week"] = c["visits"] / span_weeks
    c["avg_basket_value"] = c["spend"] / c["visits"]
    c["recency_days"] = (end - c["last_visit"]).dt.days
    c["frequency_segment"] = pd.qcut(c["visits_per_week"].rank(method="first"), 3,
                                     labels=["light", "medium", "heavy"]).astype(str)
    return c


def purchase_occasions(lines: pd.DataFrame, annotated: pd.DataFrame, lookback_days: int = 56) -> pd.DataFrame:
    """One row per (loyalty customer, product, purchase date) with inter-purchase timing.

    * ``days_to_next`` - inter-purchase time (IPT) until this customer's next purchase of the product
    * ``new_to_product`` - no purchase of this product in the previous ``lookback_days``
      (only defined once we have that much history: ``ntp_eligible``)
    """
    loyal = lines[lines.customer_id.notna()]
    occ = (loyal.groupby(["customer_id", "product_name", "date"])["quantity"].sum()
           .reset_index().sort_values(["customer_id", "product_name", "date"]))
    grp = occ.groupby(["customer_id", "product_name"])["date"]
    occ["days_since_prev"] = grp.diff().dt.days
    occ["days_to_next"] = -grp.diff(-1).dt.days
    start = lines.date.min()
    occ["ntp_eligible"] = (occ["date"] - start).dt.days >= lookback_days
    occ["new_to_product"] = occ["ntp_eligible"] & (occ["days_since_prev"].isna() | (occ["days_since_prev"] > lookback_days))
    occ = occ.merge(annotated[["product_name", "date", "is_promo", "post_promo", "promo_event_id"]],
                    on=["product_name", "date"], how="left")
    return occ.reset_index(drop=True)


def customer_product_frequency(occ: pd.DataFrame, lines: pd.DataFrame) -> pd.DataFrame:
    """Purchase frequency of each product per customer (purchases/week, mean IPT)."""
    span_weeks = (lines.date.max() - lines.date.min()).days / 7 + 1 / 7
    f = occ.groupby(["customer_id", "product_name"]).agg(
        purchases=("date", "size"), units=("quantity", "sum"),
        mean_ipt_days=("days_since_prev", "mean"),
        promo_share=("is_promo", "mean")).reset_index()
    f["purchases_per_week"] = f["purchases"] / span_weeks
    return f
