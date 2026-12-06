"""Regular-price vs promotional-period comparison.

Answers "what actually happened when we ran promos?" directly from the data,
without a demand model:

* period summary  - per product: daily units / revenue / gross profit / penetration in
                    regular, promo and post-promo days; lift and a Welch t-test
* event table     - per promo event: lift vs a day-of-week-adjusted pre-promo baseline,
                    post-promo dip (pull-forward), net incremental units and profit
* event study     - average sales index by day relative to promo start (-14..+20)
* buyer mix       - which shoppers promos reach (frequency segments, new-to-product)
                    and whether promo purchases delay the next purchase (stock-up)
"""
from __future__ import annotations

import numpy as np
import pandas as pd
from scipy import stats


def dow_factors(daily: pd.DataFrame) -> pd.Series:
    """Store-wide day-of-week index from regular days (mean = 1)."""
    reg = daily[daily.is_regular]
    rel = reg["units"] / reg.groupby("product_name")["units"].transform("mean")
    f = rel.groupby(reg["dow"]).mean()
    return f / f.mean()


def period_summary(daily: pd.DataFrame) -> pd.DataFrame:
    d = daily.copy()
    d["period"] = np.select([d.is_promo, d.post_promo], ["promo", "post_promo"], "regular")
    metrics = ["units", "revenue", "gross_profit", "penetration", "units_per_buyer", "units_per_line"]
    piv = d.pivot_table(index="product_name", columns="period", values=metrics, aggfunc="mean")
    piv.columns = [f"{m}_{p}" for m, p in piv.columns]
    out = piv.reset_index()
    out["units_lift_pct"] = out.units_promo / out.units_regular - 1
    out["revenue_lift_pct"] = out.revenue_promo / out.revenue_regular - 1
    out["gross_profit_lift_pct"] = out.gross_profit_promo / out.gross_profit_regular - 1
    out["post_promo_dip_pct"] = out.units_post_promo / out.units_regular - 1
    pvals = []
    for name, g in d.groupby("product_name"):
        a, b = g.loc[g.period == "promo", "units"], g.loc[g.period == "regular", "units"]
        pvals.append({"product_name": name, "welch_p_value": stats.ttest_ind(a, b, equal_var=False).pvalue,
                      "promo_days": len(a), "regular_days": len(b)})
    out = out.merge(pd.DataFrame(pvals), on="product_name")
    return out.merge(d[["product_name", "category"]].drop_duplicates(), on="product_name")


def event_table(daily: pd.DataFrame, events: pd.DataFrame, occasions: pd.DataFrame,
                fixed_cost: float = 0.0, baseline_days: int = 28, post_days: int = 7,
                funding: dict | None = None) -> pd.DataFrame:
    """Per-event lift, pull-forward and incremental profit vs a pre-period baseline."""
    f = dow_factors(daily)
    d = daily.assign(dow_f=daily.dow.map(f))
    rows = []
    for _, ev in events.iterrows():
        g = d[d.product_name == ev.product_name].set_index("date")
        pre = g.loc[ev.start_date - pd.Timedelta(days=baseline_days): ev.start_date - pd.Timedelta(days=1)]
        pre = pre[pre.is_regular]
        if len(pre) < 7:
            continue
        level = (pre.units / pre.dow_f).mean()               # DOW-adjusted baseline units/day
        promo = g.loc[ev.start_date: ev.end_date]
        post = g.loc[ev.end_date + pd.Timedelta(days=1): ev.end_date + pd.Timedelta(days=post_days)]
        post = post[~post.is_promo]
        reg_p = ev.regular_price
        cost = g.unit_cost.iloc[0]
        base_promo_units = (level * promo.dow_f).sum()
        base_post_units = (level * post.dow_f).sum()
        actual_gp = promo.gross_profit.sum() + post.gross_profit.sum()
        base_gp = (reg_p - cost) * (base_promo_units + base_post_units)
        markdown = (reg_p - ev.promo_price) * promo.units.sum()
        reimbursed = (funding or {}).get(g.category.iloc[0], 0.0) * markdown
        incr_profit = actual_gp + reimbursed - base_gp - fixed_cost
        occ = occasions[occasions.promo_event_id == ev.event_id]
        occ = occ[occ.ntp_eligible]
        rows.append({
            "event_id": ev.event_id, "product_name": ev.product_name, "start_date": ev.start_date,
            "depth": ev.depth, "regular_price": reg_p, "promo_price": ev.promo_price,
            "baseline_units": base_promo_units, "promo_units": promo.units.sum(),
            "lift_pct": promo.units.sum() / base_promo_units - 1,
            "post_baseline_units": base_post_units, "post_units": post.units.sum(),
            "post_dip_pct": post.units.sum() / base_post_units - 1 if base_post_units else np.nan,
            "net_incremental_units": promo.units.sum() + post.units.sum() - base_promo_units - base_post_units,
            "incremental_revenue": promo.revenue.sum() + post.revenue.sum() - reg_p * (base_promo_units + base_post_units),
            "incremental_profit": incr_profit,
            "vendor_funding": reimbursed,
            "promo_spend": markdown - reimbursed + fixed_cost,
            "roi": incr_profit / (markdown - reimbursed + fixed_cost),
            "new_to_product_share": occ.new_to_product.mean() if len(occ) else np.nan,
        })
    return pd.DataFrame(rows)


def event_study(daily: pd.DataFrame, events: pd.DataFrame, pre: int = 14, post: int = 20) -> pd.DataFrame:
    """Average units index (1 = pre-promo baseline) by day relative to promo start."""
    f = dow_factors(daily)
    d = daily.assign(adj=daily.units / daily.dow.map(f))
    rows = []
    for _, ev in events.iterrows():
        g = d[d.product_name == ev.product_name].set_index("date")
        base = g.loc[ev.start_date - pd.Timedelta(days=28): ev.start_date - pd.Timedelta(days=1)]
        base = base[base.is_regular].adj.mean()
        if not np.isfinite(base) or base == 0:
            continue
        for k in range(-pre, post + 1):
            day = ev.start_date + pd.Timedelta(days=k)
            if day in g.index:
                rows.append({"event_id": ev.event_id, "rel_day": k, "index": g.loc[day, "adj"] / base})
    es = pd.DataFrame(rows)
    return (es.groupby("rel_day")["index"].agg(mean="mean", sem=lambda x: x.std(ddof=1) / np.sqrt(len(x)),
                                              events="size").reset_index())


def buyer_mix(lines: pd.DataFrame, daily: pd.DataFrame, customers: pd.DataFrame,
              occasions: pd.DataFrame) -> dict[str, pd.DataFrame]:
    """Who buys on promo, and does a promo purchase delay the next one?"""
    loyal = lines[lines.customer_id.notna()].merge(
        daily[["product_name", "date", "is_promo", "post_promo"]], on=["product_name", "date"])
    loyal = loyal.merge(customers[["customer_id", "frequency_segment"]], on="customer_id")
    loyal["period"] = np.where(loyal.is_promo, "promo", np.where(loyal.post_promo, "post_promo", "regular"))
    seg = (loyal.groupby(["period", "frequency_segment"])["quantity"].sum()
           .groupby(level=0).transform(lambda s: s / s.sum()).rename("unit_share").reset_index())

    o = occasions.dropna(subset=["days_to_next"])
    ipt = o.groupby("is_promo").agg(occasions=("days_to_next", "size"), mean_days_to_next=("days_to_next", "mean"),
                                    median_days_to_next=("days_to_next", "median"),
                                    mean_qty=("quantity", "mean")).reset_index()
    ipt["is_promo"] = ipt["is_promo"].map({True: "bought on promo", False: "bought at regular price"})
    ntp = (occasions[occasions.ntp_eligible].groupby("is_promo")["new_to_product"].mean()
           .rename("new_to_product_share").reset_index())
    ntp["is_promo"] = ntp["is_promo"].map({True: "promo days", False: "non-promo days"})
    return {"segment_mix": seg, "interpurchase": ipt, "new_to_product": ntp}
