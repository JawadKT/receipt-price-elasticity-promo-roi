"""Static report figures (matplotlib, PNG)."""
from __future__ import annotations

from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

# palette: fixed categorical order + neutral ink (validated reference palette)
BLUE, ORANGE, AQUA, RED = "#2a78d6", "#eb6834", "#1baf7a", "#e34948"
INK, INK2, MUTED, GRID, SURFACE = "#0b0b0b", "#52514e", "#8a8984", "#e6e5e0", "#fcfcfb"

plt.rcParams.update({
    "figure.facecolor": SURFACE, "axes.facecolor": SURFACE, "savefig.facecolor": SURFACE,
    "axes.edgecolor": GRID, "axes.labelcolor": INK2, "axes.titlecolor": INK,
    "axes.titlesize": 12, "axes.titleweight": "bold", "axes.titlelocation": "left",
    "axes.labelsize": 9.5, "xtick.color": INK2, "ytick.color": INK2,
    "xtick.labelsize": 8.5, "ytick.labelsize": 8.5, "axes.grid": True, "grid.color": GRID,
    "grid.linewidth": 0.8, "axes.spines.top": False, "axes.spines.right": False,
    "legend.frameon": False, "legend.fontsize": 8.5, "lines.linewidth": 2, "font.size": 9.5,
})


def _save(fig, path: Path):
    fig.tight_layout()
    fig.savefig(path, dpi=150)
    plt.close(fig)


def price_detection(daily: pd.DataFrame, product: str, path: Path, truth_prices: pd.DataFrame | None = None):
    g = daily[daily.product_name == product].sort_values("date")
    fig, (a1, a2) = plt.subplots(2, 1, figsize=(10, 5.6), sharex=True, gridspec_kw={"height_ratios": [1.2, 1]})
    for ax in (a1, a2):
        for _, run in g[g.is_promo].groupby((~g.is_promo).cumsum()):
            ax.axvspan(run.date.min() - pd.Timedelta(hours=12), run.date.max() + pd.Timedelta(hours=12),
                       color=ORANGE, alpha=0.12, lw=0)
    a1.step(g.date, g.price, where="mid", color=BLUE, label="price paid (from receipts)")
    a1.step(g.date, g.regular_price, where="mid", color=INK2, ls="--", lw=1.4, label="detected regular price")
    a1.set_ylabel("$ per unit")
    a1.set_title(f"{product}: detected promotions (shaded) and regular price")
    a1.legend(loc="upper left")
    a2.bar(g.date, g.units, color=BLUE, width=0.8, alpha=0.85)
    a2.set_ylabel("units sold / day")
    _save(fig, path)


def elasticity_vs_truth(est: pd.DataFrame, naive: pd.DataFrame, truth: pd.DataFrame, path: Path, label: str):
    m = est.merge(truth[["product_name", "true_elasticity"]], on="product_name").sort_values("true_elasticity")
    m = m.merge(naive[["product_name", "elasticity"]].rename(columns={"elasticity": "naive"}), on="product_name", how="left")
    y = np.arange(len(m))
    fig, ax = plt.subplots(figsize=(8, 7.5))
    ax.hlines(y, m.ci_low, m.ci_high, color=BLUE, lw=2, alpha=0.5)
    ax.plot(m.elasticity, y, "o", color=BLUE, ms=8, label=f"estimate ({label}) with 95% CI", zorder=3)
    ax.plot(m.true_elasticity, y, "D", color=INK, ms=6, label="true (planted) elasticity", zorder=4)
    ax.plot(m.naive, y, "o", mfc="none", mec=ORANGE, ms=8, mew=1.6, label="naive log-log (no controls)", zorder=2)
    ax.set_yticks(y, m.product_name)
    ax.set_xlabel("own-price elasticity  (−2 means a 1% price cut lifts units ~2%)")
    ax.set_title("Does the model recover the true elasticities?")
    ax.legend(loc="lower right")
    ax.grid(axis="y", visible=False)
    _save(fig, path)


def model_comparison(cmp: pd.DataFrame, path: Path):
    c = cmp.sort_values("rmse", ascending=False)
    fig, ax = plt.subplots(figsize=(7.5, 3.6))
    colors = [BLUE if i == len(c) - 1 else "#9ec5f4" for i in range(len(c))]
    ax.barh(c.model, c.rmse, color=colors, height=0.6)
    for yi, (r, cov) in enumerate(zip(c.rmse, c.ci95_coverage)):
        ax.text(r + 0.01, yi, f"{r:.2f}   (CI coverage {cov:.0%})", va="center", color=INK2, fontsize=8.5)
    ax.set_xlabel("RMSE vs true elasticity (lower is better)")
    ax.set_xlim(0, c.rmse.max() * 1.5)
    ax.set_title("Elasticity model comparison")
    ax.grid(axis="y", visible=False)
    _save(fig, path)


def event_study(es: pd.DataFrame, path: Path, promo_len: int = 7, post_len: int = 7):
    fig, ax = plt.subplots(figsize=(9, 4))
    ax.axvspan(-0.5, promo_len - 0.5, color=ORANGE, alpha=0.12, lw=0)
    ax.axvspan(promo_len - 0.5, promo_len + post_len - 0.5, color=MUTED, alpha=0.12, lw=0)
    ax.fill_between(es.rel_day, es["mean"] - 1.96 * es["sem"], es["mean"] + 1.96 * es["sem"], color=BLUE, alpha=0.15, lw=0)
    ax.plot(es.rel_day, es["mean"], color=BLUE, marker="o", ms=4)
    ax.axhline(1, color=INK2, lw=1)
    ax.text(promo_len / 2 - 0.5, ax.get_ylim()[1] * 0.97, "promo week", ha="center", va="top", color=INK2)
    ax.text(promo_len + post_len / 2 - 0.5, ax.get_ylim()[1] * 0.97, "post-promo dip", ha="center", va="top", color=INK2)
    ax.set_xlabel("days relative to promo start")
    ax.set_ylabel("units index (1 = pre-promo baseline)")
    ax.set_title(f"Average sales around a promotion ({int(es.events.max())} events, 95% band)")
    _save(fig, path)


def lift_vs_breakeven(events: pd.DataFrame, scen_margin: pd.DataFrame, funding: dict, path: Path):
    from .profitability import breakeven_lift
    e = events.merge(scen_margin, on="product_name")
    e["breakeven"] = [float(breakeven_lift(d, m, funding.get(c, 0.0))) for d, m, c in zip(e.depth, e.margin_pct, e.category)]
    fig, ax = plt.subplots(figsize=(6.8, 5.6))
    hi = min(3.0, float(np.nanmax(np.r_[e.lift_pct, e.breakeven.replace(np.inf, np.nan)])) * 1.05)
    hidden = int((e.breakeven > hi).sum())
    e = e[e.breakeven <= hi]
    win = e.incremental_profit > 0
    ax.plot([0, hi], [0, hi], color=INK2, lw=1, ls="--")
    ax.text(hi * 0.97, hi * 0.92, "break-even", color=INK2, ha="right", rotation=0, fontsize=8.5)
    ax.scatter(e.breakeven[~win], e.lift_pct[~win], s=48, color="#9ec5f4", edgecolor=SURFACE, lw=1.5,
               label=f"lost money ({(~win).sum()})")
    ax.scatter(e.breakeven[win], e.lift_pct[win], s=56, color=BLUE, edgecolor=SURFACE, lw=1.5,
               label=f"made money ({win.sum()})")
    ax.set_xlabel("volume lift needed to break even (after vendor funding)")
    ax.set_ylabel("actual promo-week lift")
    ax.xaxis.set_major_formatter(matplotlib.ticker.PercentFormatter(1.0))
    ax.yaxis.set_major_formatter(matplotlib.ticker.PercentFormatter(1.0))
    ax.set_xlim(0, hi), ax.set_ylim(min(0, e.lift_pct.min() * 1.1), hi)
    ax.set_title("Historical promos: actual lift vs break-even")
    ax.legend(loc="upper left")
    note = "Above the line = enough volume to cover the markdown.\nSome still lose money once the post-promo dip\nand fixed promo cost are counted."
    if hidden:
        note += f"\n{hidden} unfunded events need >{hi:.0%} lift (off chart)."
    ax.text(0.98, 0.03, note, transform=ax.transAxes, ha="right", va="bottom", color=INK2, fontsize=8)
    _save(fig, path)


def profit_curves(scen: pd.DataFrame, path: Path, n: int = 6):
    best = scen.groupby("product_name").exp_incremental_profit.max().sort_values(ascending=False)
    picks = list(best.index[:3]) + list(best.index[-3:])
    fig, axes = plt.subplots(2, 3, figsize=(11, 6), sharex=True)
    for ax, prod in zip(axes.flat, picks):
        g = scen[scen.product_name == prod]
        x = g.discount * 100
        ax.fill_between(x, g.profit_p05, g.profit_p95, color=BLUE, alpha=0.15, lw=0)
        ax.plot(x, g.exp_incremental_profit, color=BLUE, marker="o", ms=4)
        ax.axhline(0, color=INK2, lw=1)
        f = g.vendor_funding_share.iloc[0]
        ax.set_title(f"{prod}\ne={g.elasticity.iloc[0]:.2f}, margin {g.margin_pct.iloc[0]:.0%}, funded {f:.0%}",
                     fontsize=9.5)
    for ax in axes[1]:
        ax.set_xlabel("discount %")
    for ax in axes[:, 0]:
        ax.set_ylabel("incremental profit per promo ($)")
    fig.suptitle("Simulated promo profit (expected value, 90% interval): best 3 and worst 3 products",
                 x=0.01, ha="left", fontsize=12, fontweight="bold", color=INK)
    _save(fig, path)


def make_all(res, cfg) -> list[Path]:
    fdir = cfg.path("figures_dir")
    T, daily = res.tables, res.frames["daily"]
    out = []
    p = fdir / "price_detection_example.png"
    price_detection(daily, "milk 2L", p)
    out.append(p)
    if res.has_truth:
        truth = pd.read_csv(cfg.path("truth_dir") / "products.csv")
        est = T["elasticity_all_models"]
        p = fdir / "elasticity_vs_truth.png"
        elasticity_vs_truth(T["elasticity_estimates"], est[est.model == "naive"], truth, p,
                            cfg["elasticity"]["selected_model"])
        out.append(p)
        p = fdir / "model_comparison.png"
        model_comparison(T["validation_elasticity"], p)
        out.append(p)
    p = fdir / "event_study.png"
    event_study(T["event_study"], p, cfg["simulation_profit"]["promo_length_days"],
                cfg["detection"]["post_promo_window_days"])
    out.append(p)
    scen = T["promo_scenarios"]
    margin = scen[["product_name", "category", "margin_pct"]].drop_duplicates()
    p = fdir / "lift_vs_breakeven.png"
    lift_vs_breakeven(T["promo_event_outcomes"], margin, cfg["simulation_profit"].get("vendor_funding_share") or {}, p)
    out.append(p)
    p = fdir / "promo_profit_curves.png"
    profit_curves(scen, p)
    out.append(p)
    return out
