"""End-to-end pipeline: raw receipts -> clean -> features -> models -> simulation -> report."""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path

import pandas as pd

from . import elasticity as E
from . import features as F
from . import profitability as P
from . import promo_analysis as A
from .cleaning import clean_receipts, load_raw
from .config import Config
from .detection import score_against_truth

log = logging.getLogger("pricelens")


@dataclass
class Results:
    tables: dict[str, pd.DataFrame] = field(default_factory=dict)
    frames: dict[str, pd.DataFrame] = field(default_factory=dict)   # large intermediate data
    has_truth: bool = False


def _truth(cfg: Config) -> dict[str, pd.DataFrame] | None:
    d = cfg.path("truth_dir")
    if not (d / "products.csv").exists():
        return None
    return {
        "products": pd.read_csv(d / "products.csv"),
        "prices": pd.read_csv(d / "daily_prices.csv", parse_dates=["date"]),
        "permanent": pd.read_csv(d / "permanent_changes.csv", parse_dates=["date"]),
    }


def run_pipeline(cfg: Config, write: bool = True) -> Results:
    res = Results()
    T = res.tables

    # 1. load + clean
    raw = load_raw(cfg.path("raw_receipts"))
    catalog = pd.read_csv(cfg.path("product_catalog"))
    nm_path = cfg.path("name_map")
    name_map = pd.read_csv(nm_path) if nm_path.exists() else None
    cl = clean_receipts(raw, catalog, name_map, **cfg["cleaning"])
    lines = cl.lines
    T["data_quality"] = cl.report
    log.info("cleaned %d -> %d lines", len(raw), len(lines))

    # 2. features
    daily = F.build_daily_panel(lines)
    daily, events, perms = F.add_price_promo_features(daily, catalog, cfg["detection"])
    daily = F.add_frequency_features(daily)
    customers = F.customer_table(lines)
    occ = F.purchase_occasions(lines, daily, cfg["frequency"]["new_buyer_lookback_days"])
    T["promo_events_detected"] = events
    T["permanent_price_changes"] = perms
    T["customer_product_frequency_summary"] = (
        F.customer_product_frequency(occ, lines).groupby("product_name")
        .agg(buyers=("customer_id", "nunique"), mean_purchases_per_week=("purchases_per_week", "mean"),
             median_ipt_days=("mean_ipt_days", "median"), mean_promo_share=("promo_share", "mean"))
        .reset_index())
    log.info("panel %s, %d promo events, %d permanent changes", daily.shape, len(events), len(perms))

    # 3. elasticity
    est, effects, _ = E.estimate_all(daily, cfg["elasticity"])
    T["elasticity_all_models"] = est
    T["promo_effects"] = effects
    sel_name = cfg["elasticity"]["selected_model"]
    selected = est[est.model == sel_name].reset_index(drop=True)
    T["elasticity_estimates"] = selected
    base_model = sel_name.replace("_eb", "")
    sel_effects = effects[effects.model == base_model]

    # 4. regular vs promo periods
    sp = cfg["simulation_profit"]
    T["period_comparison"] = A.period_summary(daily)
    T["promo_event_outcomes"] = A.event_table(daily, events, occ, sp["fixed_cost_per_promo"],
                                              post_days=cfg["detection"]["post_promo_window_days"],
                                              funding=sp.get("vendor_funding_share"))
    T["event_study"] = A.event_study(daily, events)
    mix = A.buyer_mix(lines, daily, customers, occ)
    T["buyer_segment_mix"] = mix["segment_mix"]
    T["interpurchase_after_promo"] = mix["interpurchase"]
    T["new_to_product_buyers"] = mix["new_to_product"]

    # 5. profitability simulation
    base = P.baselines(daily, sp["baseline_weeks"])
    scen = P.simulate_scenarios(base, selected, sel_effects, sp)
    recs = P.recommend(scen)
    T["promo_scenarios"] = scen
    T["promo_recommendations"] = recs

    # 6. synthetic-only validation against planted truth
    truth = _truth(cfg)
    if truth is not None:
        res.has_truth = True
        T["validation_detection"] = score_against_truth(daily, truth["prices"], perms, truth["permanent"])
        T["validation_elasticity"] = E.compare_to_truth(est, truth["products"])
        T["validation_decisions"] = P.oracle_check(
            base, truth["products"][["product_name", "category", "true_elasticity", "true_promo_lift",
                                     "true_pullforward"]], recs, sp)

    res.frames = {"lines": lines, "daily": daily, "customers": customers, "occasions": occ,
                  "returns": cl.returns}
    if write:
        write_outputs(cfg, res)
    return res


def write_outputs(cfg: Config, res: Results) -> None:
    tdir: Path = cfg.path("tables_dir")
    for name, df in res.tables.items():
        num = df.select_dtypes("number").columns
        df.assign(**{c: df[c].round(4) for c in num}).to_csv(tdir / f"{name}.csv", index=False)
    pdir = cfg.path("processed_dir")
    res.frames["daily"].to_csv(pdir / "product_daily_features.csv", index=False)
    res.frames["customers"].to_csv(pdir / "customers.csv", index=False)
    res.frames["lines"].to_csv(pdir / "clean_lines.csv", index=False)
