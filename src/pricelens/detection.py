"""Regular-price, promotion and permanent-price-change detection.

Receipts only show the price paid. To know whether a day was a "promotion" we
need the *regular* (reference) price the shopper would otherwise have paid.

Algorithm (per product, on the daily price series):

1. regular_price[t] = max price over the trailing ``reference_window_days``.
   Retailers mark *down* from a regular price, so the recent maximum is a good
   estimate of it; this is the standard "reference price" heuristic.
2. discount[t] = 1 - price[t] / regular_price[t]; a promo day has discount >= 5%.
3. A run of "promo" days longer than ``max_promo_days`` isn't a promo -- it's a
   permanent price cut. We restart the reference window at the start of that run
   and recompute (repeat until stable).
4. Steps in the regular price >= ``permanent_min_change`` are logged as permanent
   price changes (increases show up immediately, cuts at the start of the run).
"""
from __future__ import annotations

import numpy as np
import pandas as pd


def _runs(mask: np.ndarray) -> list[tuple[int, int]]:
    """Return [start, end] index pairs (inclusive) of consecutive True values."""
    runs, start = [], None
    for i, m in enumerate(mask):
        if m and start is None:
            start = i
        elif not m and start is not None:
            runs.append((start, i - 1))
            start = None
    if start is not None:
        runs.append((start, len(mask) - 1))
    return runs


def reference_price(price: np.ndarray, window: int, resets: set[int]) -> np.ndarray:
    ref = np.empty_like(price, dtype=float)
    last_reset = 0
    for t in range(len(price)):
        if t in resets:
            last_reset = t
        lo = max(t - window + 1, last_reset)
        ref[t] = price[lo:t + 1].max()
    return ref


def detect_series(price: np.ndarray, window: int = 28, min_discount: float = 0.05,
                  max_promo_days: int = 21) -> tuple[np.ndarray, np.ndarray]:
    """Return (regular_price, is_promo) for one product's daily price array."""
    price = np.asarray(price, dtype=float)
    resets: set[int] = set()
    for _ in range(20):                       # converges in 1-2 passes in practice
        ref = reference_price(price, window, resets)
        promo = (1 - price / ref) >= min_discount
        long_runs = [s for s, e in _runs(promo) if e - s + 1 > max_promo_days and s not in resets]
        if not long_runs:
            break
        resets.update(long_runs)
    return ref, promo


def detect(daily: pd.DataFrame, window: int = 28, min_discount: float = 0.05, max_promo_days: int = 21,
           permanent_min_change: float = 0.02, post_window: int = 7):
    """Annotate a complete product-day panel (columns product_name, date, price).

    Returns (annotated_daily, promo_events, permanent_changes).
    """
    out, events, perms = [], [], []
    for name, g in daily.sort_values("date").groupby("product_name", sort=True):
        g = g.copy()
        p = g["price"].to_numpy()
        ref, promo = detect_series(p, window, min_discount, max_promo_days)
        g["regular_price"] = ref
        g["discount_depth"] = np.where(promo, 1 - p / ref, 0.0).round(4)
        g["is_promo"] = promo

        dates = g["date"].to_numpy()
        event_id = np.full(len(g), "", dtype=object)
        post = np.zeros(len(g), bool)
        since = np.full(len(g), np.nan)
        for k, (s, e) in enumerate(_runs(promo)):
            eid = f"{name}|{k}"
            event_id[s:e + 1] = eid
            post[e + 1:e + 1 + post_window] = True
            since[e + 1:] = np.arange(1, len(g) - e)       # overwritten by later events
            events.append({
                "event_id": eid, "product_name": name,
                "start_date": pd.Timestamp(dates[s]), "end_date": pd.Timestamp(dates[e]),
                "length_days": e - s + 1, "regular_price": round(float(np.median(ref[s:e + 1])), 2),
                "promo_price": round(float(np.median(p[s:e + 1])), 2),
                "depth": round(float(np.median(1 - p[s:e + 1] / ref[s:e + 1])), 3),
            })
        g["promo_event_id"] = event_id
        g["post_promo"] = post & ~promo
        g["days_since_promo"] = since

        step = ref[1:] / ref[:-1] - 1
        for i in np.flatnonzero(np.abs(step) >= permanent_min_change) + 1:
            # ignore steps that are just the trailing window forgetting an old high
            # inside a promo; real changes persist for >= 14 days
            if np.all(np.abs(ref[i:i + 14] - ref[i]) < 1e-9):
                perms.append({"product_name": name, "date": pd.Timestamp(dates[i]),
                              "old_price": round(float(ref[i - 1]), 2), "new_price": round(float(ref[i]), 2),
                              "pct_change": round(float(step[i - 1]), 4),
                              "direction": "increase" if step[i - 1] > 0 else "decrease"})
        out.append(g)
    ev_cols = ["event_id", "product_name", "start_date", "end_date", "length_days",
               "regular_price", "promo_price", "depth"]
    pc_cols = ["product_name", "date", "old_price", "new_price", "pct_change", "direction"]
    return (pd.concat(out, ignore_index=True), pd.DataFrame(events, columns=ev_cols),
            pd.DataFrame(perms, columns=pc_cols))


def score_against_truth(annotated: pd.DataFrame, truth_prices: pd.DataFrame,
                        perms: pd.DataFrame, truth_perms: pd.DataFrame, tol_days: int = 3) -> pd.DataFrame:
    """Day-level precision/recall for promo flags + hit rate for permanent changes."""
    m = annotated.merge(truth_prices[["date", "product_name", "is_promo"]].rename(columns={"is_promo": "true_promo"}),
                        on=["date", "product_name"])
    tp = (m.is_promo & m.true_promo).sum()
    fp = (m.is_promo & ~m.true_promo).sum()
    fn = (~m.is_promo & m.true_promo).sum()
    hits = 0
    for _, t in truth_perms.iterrows():
        c = perms[(perms.product_name == t.product_name) &
                  ((perms.date - pd.Timestamp(t.date)).abs().dt.days <= tol_days)]
        hits += len(c) > 0
    return pd.DataFrame([
        {"metric": "promo_day_precision", "value": tp / max(tp + fp, 1)},
        {"metric": "promo_day_recall", "value": tp / max(tp + fn, 1)},
        {"metric": "permanent_change_recall", "value": hits / max(len(truth_perms), 1)},
        {"metric": "permanent_changes_detected", "value": float(len(perms))},
        {"metric": "permanent_changes_true", "value": float(len(truth_perms))},
    ]).round(4)
