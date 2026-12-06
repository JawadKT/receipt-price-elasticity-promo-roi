"""Synthetic grocery-receipt simulator with known ground truth.

Why simulate? Real receipt data never tells you the *true* elasticity, so you
can't check whether a model is right. Here we plant the truth (elasticities,
promo calendar, pull-forward dips, costs) and then test whether the pipeline
recovers it from receipts alone.

Demand model for loyalty customer c, product j, on a visit on day t:

    units_cjt ~ Poisson( rate_j * affinity_cj * (price_jt / base_price_j) ** elasticity_j
                         * lift ** promo_jt        # flyer/display effect on promo days
                         * dip_jt )                # post-promo pull-forward (<1 after a promo)

A receipt line exists when units > 0. Because the Poisson mean is multiplicative,
expected units per day satisfy the constant-elasticity form *exactly*

    log E[units_jt] = a_j + e_j * log(price_jt) + log(lift) * promo_jt
                      + log(dip_j) * post_promo_jt + day-of-week effect

which is exactly the regression the pipeline estimates. The output receipts are
then deliberately "dirtied" (name variants, duplicates, returns, missing and
mistyped prices, bad timestamps, test items) so the cleaning stage has real work.
"""
from __future__ import annotations

import re

import numpy as np
import pandas as pd

from .config import Config

# name, category, base_price, true_elasticity, base purchase rate per visit, extra-qty factor
PRODUCTS = [
    ("milk 2L", "dairy", 4.99, -0.6, 0.120, 0.15),
    ("eggs dozen", "dairy", 4.49, -0.9, 0.090, 0.10),
    ("butter 454g", "dairy", 6.49, -1.3, 0.060, 0.20),
    ("cheddar 400g", "dairy", 7.99, -1.6, 0.055, 0.15),
    ("yogurt 650g", "dairy", 3.99, -1.4, 0.070, 0.25),
    ("bananas kg", "produce", 1.69, -0.5, 0.140, 0.30),
    ("apples kg", "produce", 4.39, -1.0, 0.080, 0.20),
    ("tomatoes kg", "produce", 4.99, -1.2, 0.060, 0.20),
    ("spinach 312g", "produce", 4.29, -1.5, 0.050, 0.05),
    ("chicken breast kg", "meat", 14.99, -1.8, 0.060, 0.30),
    ("ground beef kg", "meat", 12.99, -1.4, 0.055, 0.30),
    ("bacon 375g", "meat", 6.99, -2.0, 0.050, 0.20),
    ("white bread", "bakery", 3.49, -0.7, 0.110, 0.10),
    ("bagels 6pk", "bakery", 3.99, -1.3, 0.050, 0.15),
    ("croissants 6pk", "bakery", 5.49, -2.2, 0.040, 0.10),
    ("orange juice 1.75L", "beverage", 5.99, -1.7, 0.060, 0.20),
    ("coffee 925g", "beverage", 16.99, -1.9, 0.035, 0.05),
    ("cola 2L", "beverage", 2.79, -2.4, 0.070, 0.60),
    ("pasta 900g", "pantry", 2.99, -1.6, 0.070, 0.50),
    ("rice 2kg", "pantry", 6.49, -0.8, 0.045, 0.05),
    ("olive oil 1L", "pantry", 13.99, -1.1, 0.030, 0.05),
    ("cereal 525g", "pantry", 5.99, -2.1, 0.050, 0.30),
]

# gross margin at regular price (unit_cost = base_price * (1 - margin))
CATEGORY_MARGIN = {"produce": 0.38, "dairy": 0.27, "meat": 0.30,
                   "bakery": 0.45, "beverage": 0.36, "pantry": 0.32}
# share of next-week demand pulled forward by a promo (stock-up); storable goods dip more
CATEGORY_PULLFORWARD = {"produce": 0.03, "dairy": 0.06, "meat": 0.10,
                        "bakery": 0.03, "beverage": 0.15, "pantry": 0.18}
DOW_VISIT_LIFT = np.array([0.90, 0.85, 0.92, 1.00, 1.15, 1.35, 1.10])  # Mon..Sun

# abbreviations a POS system might print; they become entries in the name map
ABBREVIATIONS = {
    "chicken breast kg": "CHKN BRST KG", "ground beef kg": "GRND BEEF KG",
    "orange juice 1.75L": "OJ 1.75L", "croissants 6pk": "CROISSANT 6PK",
    "cheddar 400g": "CHED 400G", "olive oil 1L": "EVOO 1L",
    "white bread": "WHT BREAD", "spinach 312g": "SPINACH BAG 312G",
}
TEST_ITEM = "TEST ITEM - DO NOT SELL"


# --------------------------------------------------------------------------- prices
def _price_schedule(rng: np.random.Generator, sim: dict, n_days: int) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """Build daily price paths: regular price + permanent changes + temporary promos."""
    plen = sim["promo_length_days"]
    gap = sim["min_gap_between_promos_days"]
    post = sim["post_promo_window_days"]
    lo, hi = sim["promo_weeks_range"]

    price_rows, promo_rows, perm_rows = [], [], []
    for name, cat, base, *_ in PRODUCTS:
        regular = np.full(n_days, base)

        # permanent regular-price changes (milk is a planted, guaranteed +12% hike)
        change_day = None
        if name == "milk 2L":
            change_day, pct = 91, 0.12
        elif rng.random() < 0.35:
            change_day = int(rng.integers(40, 150))
            pct = float(rng.uniform(0.03, 0.10)) if rng.random() < 0.8 else -float(rng.uniform(0.04, 0.08))
        if change_day is not None:
            new = round(base * (1 + pct), 2)
            regular[change_day:] = new
            perm_rows.append({"product_name": name, "date": change_day, "old_price": base,
                              "new_price": new, "pct_change": round(new / base - 1, 4)})

        # temporary price reductions (TPRs), non-overlapping, away from permanent changes
        is_promo = np.zeros(n_days, bool)
        depth = np.zeros(n_days)
        promo_id = np.full(n_days, "", dtype=object)
        n_promos = int(rng.integers(lo, hi + 1))
        starts: list[int] = []
        for _ in range(200):
            if len(starts) == n_promos:
                break
            s = int(rng.integers(14, n_days - plen - post))
            if any(abs(s - o) < gap + plen for o in starts):
                continue
            if change_day is not None and abs(s - change_day) < plen + post + 3:
                continue
            starts.append(s)
        for k, s in enumerate(sorted(starts)):
            d = float(rng.choice(sim["promo_depths"]))
            pid = f"{name}|{k}"
            is_promo[s:s + plen] = True
            depth[s:s + plen] = d
            promo_id[s:s + plen] = pid
            promo_rows.append({"promo_id": pid, "product_name": name, "start": s,
                               "end": s + plen - 1, "depth": d, "regular_price": regular[s]})

        post_promo = np.zeros(n_days, bool)
        for s in starts:
            post_promo[s + plen:s + plen + post] = True
        price = np.where(is_promo, np.round(regular * (1 - depth), 2), regular)
        price_rows.append(pd.DataFrame({
            "day": np.arange(n_days), "product_name": name, "category": cat,
            "price": price, "regular_price": regular, "is_promo": is_promo,
            "promo_depth": depth, "promo_id": promo_id, "post_promo": post_promo & ~is_promo,
        }))
    return pd.concat(price_rows, ignore_index=True), pd.DataFrame(promo_rows), pd.DataFrame(perm_rows)


# --------------------------------------------------------------------------- receipts
def _clean_lines(rng: np.random.Generator, sim: dict, prices: pd.DataFrame, n_days: int,
                 start: pd.Timestamp) -> pd.DataFrame:
    n_prod = len(PRODUCTS)
    names = [p[0] for p in PRODUCTS]
    cats = [p[1] for p in PRODUCTS]
    base_price = np.array([p[2] for p in PRODUCTS])
    elast = np.array([p[3] for p in PRODUCTS])
    base_p = np.array([p[4] for p in PRODUCTS])
    qlam = np.array([p[5] for p in PRODUCTS])
    pullf = np.array([CATEGORY_PULLFORWARD[c] for c in cats])
    lift = sim["promo_nonprice_lift"]

    n_cust = sim["n_customers"]
    # heterogeneous shoppers: trip frequency and product affinity both vary
    visit_rate = rng.gamma(2.0, sim["visits_per_week_mean"] / 7 / 2.0, n_cust)
    affinity = rng.gamma(0.6, 1 / 0.6, (n_cust, n_prod))

    P = prices.pivot(index="day", columns="product_name", values="price")[names].to_numpy()
    PROMO = prices.pivot(index="day", columns="product_name", values="is_promo")[names].to_numpy()
    POST = prices.pivot(index="day", columns="product_name", values="post_promo")[names].to_numpy()

    frames = []
    for t in range(n_days):
        date = start + pd.Timedelta(days=t)
        dow = date.day_of_week
        visitors = np.flatnonzero(rng.random(n_cust) < np.clip(visit_rate * DOW_VISIT_LIFT[dow], 0, 1))
        n_anon = rng.poisson(sim["anonymous_baskets_per_day"] * DOW_VISIT_LIFT[dow])
        aff = np.vstack([affinity[visitors], np.ones((n_anon, n_prod))])
        cust = np.concatenate([[f"C{c:04d}" for c in visitors], [""] * n_anon]).astype(object)
        n_b = len(cust)

        price_effect = (P[t] / base_price) ** elast
        dip = np.where(POST[t], 1 - pullf, 1.0)
        promo_lift = np.where(PROMO[t], lift, 1.0)
        rate = base_p * (1 + qlam) * aff * price_effect * dip * promo_lift
        units = rng.poisson(rate)                  # (baskets x products)
        b_idx, p_idx = np.nonzero(units)
        if len(b_idx) == 0:
            continue
        qty = units[b_idx, p_idx]

        minutes = rng.integers(8 * 60, 21 * 60, n_b)
        ts = date + pd.to_timedelta(minutes, unit="m")
        frames.append(pd.DataFrame({
            "transaction_id": [f"T{date:%y%m%d}-{b:04d}" for b in b_idx],
            "timestamp": ts[b_idx],
            "customer_id": cust[b_idx],
            "product_name": np.array(names, dtype=object)[p_idx],
            "category": np.array(cats, dtype=object)[p_idx],
            "quantity": qty,
            "unit_price": P[t][p_idx],
        }))
    lines = pd.concat(frames, ignore_index=True)

    # some cashiers scan multiples one by one -> the same item appears on 2 lines
    split = (lines.quantity >= 2) & (rng.random(len(lines)) < 0.10)
    first = lines[split].copy()
    first["quantity"] = 1
    rest = lines[split].copy()
    rest["quantity"] -= 1
    lines = pd.concat([lines[~split], first, rest], ignore_index=True)
    lines["line_total"] = (lines.quantity * lines.unit_price).round(2)
    lines = lines.sort_values(["timestamp", "transaction_id"]).reset_index(drop=True)
    # POS line number within the receipt: lets us tell a double-post (same line_no)
    # apart from an item legitimately scanned twice (different line_no)
    lines.insert(1, "line_no", lines.groupby("transaction_id").cumcount() + 1)
    return lines


def _name_variants(name: str) -> list[str]:
    v = [name.upper(), "  ".join(name.split()), name.title(), name + " "]
    # "2L" -> "2 L", "454g" -> "454 g"
    spaced = re.sub(r"(\d)([a-zA-Z]+)$", r"\1 \2", name)
    if spaced != name:
        v.append(spaced.upper())
    if name in ABBREVIATIONS:
        v += [ABBREVIATIONS[name]] * 3   # abbreviations are common on real POS receipts
    return v


def _dirty(rng: np.random.Generator, lines: pd.DataFrame, mess: dict) -> pd.DataFrame:
    df = lines.copy()
    df["timestamp"] = df["timestamp"].dt.strftime("%Y-%m-%d %H:%M:%S")
    n = len(df)

    # 1) inconsistent product names
    idx = rng.random(n) < mess["name_variant_rate"]
    df.loc[idx, "product_name"] = [rng.choice(_name_variants(x)) for x in df.loc[idx, "product_name"]]

    # 2) missing unit price (line_total still present)
    idx = rng.random(n) < mess["missing_price_rate"]
    df.loc[idx, "unit_price"] = np.nan

    # 3) price typos: half are unit_price-only (fixable), half shift the whole line (outlier)
    idx = np.flatnonzero(rng.random(n) < mess["price_typo_rate"])
    fixable, outlier = idx[::2], idx[1::2]
    df.loc[df.index[fixable], "unit_price"] *= 10
    df.loc[df.index[outlier], ["unit_price", "line_total"]] *= 10

    # 4) unparseable timestamps
    idx = rng.random(n) < mess["bad_timestamp_rate"]
    df.loc[idx, "timestamp"] = "##########"

    # 5) returns: negative-quantity lines a few days after the original purchase
    ret = df[(rng.random(n) < mess["return_rate"]) & (df.timestamp != "##########")].copy()
    ret["timestamp"] = (pd.to_datetime(ret.timestamp) + pd.to_timedelta(rng.integers(1, 6, len(ret)), unit="D")).dt.strftime("%Y-%m-%d %H:%M:%S")
    ret["transaction_id"] = ["R" + t[1:] for t in ret.transaction_id]
    ret["quantity"] = -ret["quantity"]
    ret["line_total"] = -ret["line_total"]

    # 6) exact duplicate lines (POS double-post)
    dup = df[rng.random(n) < mess["duplicate_line_rate"]]

    # 7) test-mode scans
    test = df.sample(mess["test_item_lines"], random_state=int(rng.integers(1e9))).copy()
    test["product_name"] = TEST_ITEM
    test["category"] = "misc"
    test["quantity"] = 1
    test["unit_price"] = 0.01
    test["line_total"] = 0.01

    out = pd.concat([df, ret, dup, test], ignore_index=True)
    return out.sample(frac=1, random_state=int(rng.integers(1e9))).reset_index(drop=True)


# --------------------------------------------------------------------------- entry point
def simulate(cfg: Config) -> dict[str, pd.DataFrame]:
    sim = cfg["simulation"]
    rng = np.random.default_rng(sim["seed"])
    start = pd.Timestamp(sim["start_date"])
    n_days = sim["days"]

    prices, promos, perms = _price_schedule(rng, sim, n_days)
    lines = _clean_lines(rng, sim, prices, n_days, start)
    raw = _dirty(rng, lines, sim["messiness"])

    def to_date(d):
        return start + pd.to_timedelta(d, unit="D")
    prices.insert(0, "date", to_date(prices.pop("day")))
    if len(promos):
        promos["start"], promos["end"] = to_date(promos["start"]), to_date(promos["end"])
    if len(perms):
        perms["date"] = to_date(perms["date"])

    catalog = pd.DataFrame([{
        "product_name": n, "category": c,
        "unit_cost": round(b * (1 - CATEGORY_MARGIN[c]), 2),
    } for n, c, b, *_ in PRODUCTS])
    truth_products = pd.DataFrame([{
        "product_name": n, "category": c, "base_price": b, "true_elasticity": e,
        "true_pullforward": CATEGORY_PULLFORWARD[c], "true_promo_lift": sim["promo_nonprice_lift"],
    } for n, c, b, e, *_ in PRODUCTS])
    name_map = pd.DataFrame(
        [{"raw_name": a, "canonical_name": n} for n, a in ABBREVIATIONS.items()]
    )
    return {"raw_receipts": raw, "catalog": catalog, "truth_products": truth_products,
            "truth_prices": prices, "truth_promos": promos, "truth_permanent": perms,
            "name_map": name_map}


def write_simulation(cfg: Config) -> dict[str, pd.DataFrame]:
    out = simulate(cfg)
    out["raw_receipts"].to_csv(cfg.path("raw_receipts"), index=False)
    out["catalog"].to_csv(cfg.path("product_catalog"), index=False)
    out["name_map"].to_csv(cfg.path("name_map"), index=False)
    truth = cfg.path("truth_dir")
    out["truth_products"].to_csv(truth / "products.csv", index=False)
    out["truth_prices"].to_csv(truth / "daily_prices.csv", index=False)
    out["truth_promos"].to_csv(truth / "promo_calendar.csv", index=False)
    out["truth_permanent"].to_csv(truth / "permanent_changes.csv", index=False)
    return out
