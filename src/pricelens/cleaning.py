"""Receipt cleaning in Pandas.

Raw POS exports are messy. Each rule below fixes or removes one kind of
problem and is logged to a data-quality (DQ) report, so every dropped or
modified row is accounted for. Rule order matters: e.g. we must normalise
product names *before* computing product-day median prices for outlier checks.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

REQUIRED_COLUMNS = ["transaction_id", "timestamp", "product_name", "quantity", "unit_price", "line_total"]
OPTIONAL_COLUMNS = ["customer_id", "category"]


class SchemaError(ValueError):
    pass


@dataclass
class CleaningResult:
    lines: pd.DataFrame                 # clean sales lines (one row per receipt line)
    returns: pd.DataFrame               # refund lines, kept separately
    report: pd.DataFrame                # one row per cleaning rule
    unknown_products: list[str] = field(default_factory=list)


def normalize_name(s: str) -> str:
    """Lower-case, trim, collapse spaces and glue units to numbers ('2 L' -> '2l')."""
    s = re.sub(r"\s+", " ", str(s).strip().lower())
    return re.sub(r"(\d)\s+([a-z]+)\b", r"\1\2", s)


def validate_schema(df: pd.DataFrame) -> None:
    missing = [c for c in REQUIRED_COLUMNS if c not in df.columns]
    if missing:
        raise SchemaError(f"raw receipts are missing required columns: {missing}")


def load_raw(path) -> pd.DataFrame:
    df = pd.read_csv(path, dtype={"transaction_id": str, "customer_id": str, "timestamp": str})
    validate_schema(df)
    for c in OPTIONAL_COLUMNS:
        if c not in df.columns:
            df[c] = np.nan
    return df


class _Log:
    def __init__(self):
        self.rows = []

    def add(self, step: str, before: int, after: int, affected: int, note: str):
        self.rows.append({"step": step, "rows_before": before, "rows_after": after,
                          "rows_affected": int(affected), "note": note})

    def frame(self) -> pd.DataFrame:
        return pd.DataFrame(self.rows)


def clean_receipts(raw: pd.DataFrame, catalog: pd.DataFrame, name_map: pd.DataFrame | None = None,
                   price_outlier_ratio: float = 3.0, line_total_tolerance: float = 0.02) -> CleaningResult:
    """Apply all cleaning rules. ``catalog`` (product_name, category, unit_cost) is the
    list of valid canonical products; anything that can't be mapped onto it is dropped."""
    validate_schema(raw)
    log = _Log()
    df = raw.copy()
    for c in OPTIONAL_COLUMNS:
        if c not in df.columns:
            df[c] = np.nan

    # 1. exact duplicates (POS double-posts)
    n0 = len(df)
    df = df.drop_duplicates()
    log.add("drop_exact_duplicates", n0, len(df), n0 - len(df), "identical rows posted twice")

    # 2. timestamps
    n0 = len(df)
    df["timestamp"] = pd.to_datetime(df["timestamp"], errors="coerce")
    bad = df["timestamp"].isna()
    df = df[~bad]
    log.add("drop_bad_timestamps", n0, len(df), bad.sum(), "unparseable timestamp")

    # 3. product names -> canonical catalog names
    n0 = len(df)
    canon = {normalize_name(n): n for n in catalog["product_name"]}
    if name_map is not None and len(name_map):
        for raw_name, c in zip(name_map["raw_name"], name_map["canonical_name"]):
            canon.setdefault(normalize_name(raw_name), c)
    original = df["product_name"].astype(str)
    df["product_name"] = original.map(lambda s: canon.get(normalize_name(s)))
    changed = (df["product_name"].notna() & (df["product_name"] != original)).sum()
    unknown = sorted(original[df["product_name"].isna()].unique().tolist())
    log.add("standardize_product_names", n0, n0, changed, "variants / abbreviations mapped to catalog names")
    df = df[df["product_name"].notna()]
    log.add("drop_unknown_products", n0, len(df), n0 - len(df), f"not in catalog: {unknown[:5]}")

    # 4. category comes from the catalog (single source of truth)
    df = df.drop(columns="category").merge(catalog[["product_name", "category"]], on="product_name")

    # 5. returns are not demand: split them out
    n0 = len(df)
    df["quantity"] = pd.to_numeric(df["quantity"], errors="coerce")
    is_return = df["quantity"] < 0
    returns = df[is_return].copy()
    df = df[~is_return]
    log.add("split_out_returns", n0, len(df), is_return.sum(), "negative quantity = refund line")

    n0 = len(df)
    bad_q = df["quantity"].isna() | (df["quantity"] == 0)
    df = df[~bad_q]
    log.add("drop_zero_or_missing_qty", n0, len(df), bad_q.sum(), "")

    # 6. missing unit price -> recover from line_total / quantity
    df["unit_price"] = pd.to_numeric(df["unit_price"], errors="coerce")
    df["line_total"] = pd.to_numeric(df["line_total"], errors="coerce")
    miss = df["unit_price"].isna() & df["line_total"].notna()
    df.loc[miss, "unit_price"] = (df.loc[miss, "line_total"] / df.loc[miss, "quantity"]).round(2)
    log.add("impute_missing_unit_price", len(df), len(df), miss.sum(), "unit_price = line_total / quantity")

    # 7. unit_price inconsistent with line_total -> trust line_total (what was actually charged)
    mismatch = (df["unit_price"] * df["quantity"] - df["line_total"]).abs() > line_total_tolerance
    df.loc[mismatch, "unit_price"] = (df.loc[mismatch, "line_total"] / df.loc[mismatch, "quantity"]).round(2)
    log.add("fix_price_total_mismatch", len(df), len(df), mismatch.sum(), "unit_price disagreed with line_total")

    # 8. price outliers vs the product's median price that day
    n0 = len(df)
    df["date"] = df["timestamp"].dt.normalize()
    med = df.groupby(["product_name", "date"])["unit_price"].transform("median")
    ratio = df["unit_price"] / med
    outlier = (ratio > price_outlier_ratio) | (ratio < 1 / price_outlier_ratio) | (df["unit_price"] <= 0)
    df = df[~outlier]
    log.add("drop_price_outliers", n0, len(df), outlier.sum(), f"price >{price_outlier_ratio}x or <1/{price_outlier_ratio}x product-day median")

    df["customer_id"] = df["customer_id"].replace("", np.nan)
    df["quantity"] = df["quantity"].astype(int)
    df = df.sort_values(["timestamp", "transaction_id"]).reset_index(drop=True)
    cols = ["transaction_id", "timestamp", "date", "customer_id", "product_name", "category",
            "quantity", "unit_price", "line_total"]
    log.add("final", len(raw), len(df), len(raw) - len(df), "total rows removed from sales")
    return CleaningResult(df[cols], returns.reset_index(drop=True), log.frame(), unknown)
