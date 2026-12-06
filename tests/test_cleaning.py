import numpy as np
import pandas as pd
import pytest

from pricelens.cleaning import SchemaError, clean_receipts, normalize_name

CATALOG = pd.DataFrame({"product_name": ["milk 2L", "chicken breast kg"],
                        "category": ["dairy", "meat"], "unit_cost": [3.0, 9.0]})
NAME_MAP = pd.DataFrame({"raw_name": ["CHKN BRST KG"], "canonical_name": ["chicken breast kg"]})


def _raw(rows):
    cols = ["transaction_id", "line_no", "timestamp", "customer_id", "product_name", "category",
            "quantity", "unit_price", "line_total"]
    return pd.DataFrame(rows, columns=cols)


def _base_rows():
    ts = "2025-03-03 10:00:00"
    return [
        ["T1", 1, ts, "C1", "milk 2L", "dairy", 2, 4.99, 9.98],
        ["T1", 2, ts, "C1", "milk 2L", "dairy", 1, 4.99, 4.99],     # same item, separate scan: keep
        ["T2", 1, ts, None, "MILK  2 L", "dairy", 1, 4.99, 4.99],   # name variant
        ["T3", 1, ts, "C2", "CHKN BRST KG", "meat", 1, 14.99, 14.99],  # abbreviation via name map
        ["T4", 1, ts, "C3", "milk 2L", "dairy", 1, 4.99, 4.99],
    ]


def test_normalize_name():
    assert normalize_name("  MILK   2 L ") == "milk 2l"
    assert normalize_name("milk 2L") == "milk 2l"


def test_clean_rows_pass_through():
    r = clean_receipts(_raw(_base_rows()), CATALOG, NAME_MAP)
    assert len(r.lines) == 5
    assert set(r.lines.product_name) == {"milk 2L", "chicken breast kg"}
    assert r.lines.quantity.sum() == 6


def test_duplicates_returns_and_bad_rows_removed():
    rows = _base_rows()
    ts = "2025-03-03 10:00:00"
    rows += [
        rows[0],                                                     # exact duplicate (double post)
        ["R1", 1, "2025-03-05 09:00:00", "C1", "milk 2L", "dairy", -1, 4.99, -4.99],  # return
        ["T5", 1, "##########", "C1", "milk 2L", "dairy", 1, 4.99, 4.99],            # bad timestamp
        ["T6", 1, ts, None, "TEST ITEM - DO NOT SELL", "misc", 1, 0.01, 0.01],       # unknown product
        ["T7", 1, ts, None, "milk 2L", "dairy", 1, 49.90, 49.90],                    # outlier
    ]
    r = clean_receipts(_raw(rows), CATALOG, NAME_MAP)
    rep = r.report.set_index("step").rows_affected
    assert rep["drop_exact_duplicates"] == 1
    assert rep["split_out_returns"] == 1 and len(r.returns) == 1
    assert rep["drop_bad_timestamps"] == 1
    assert rep["drop_unknown_products"] == 1
    assert rep["drop_price_outliers"] == 1
    assert len(r.lines) == 5


def test_price_repair():
    rows = _base_rows()
    rows[4] = ["T4", 1, "2025-03-03 10:00:00", "C3", "milk 2L", "dairy", 2, np.nan, 9.98]   # missing price
    rows[2] = ["T2", 1, "2025-03-03 10:00:00", None, "milk 2L", "dairy", 1, 49.90, 4.99]   # typo, total right
    r = clean_receipts(_raw(rows), CATALOG, NAME_MAP)
    assert (r.lines.loc[r.lines.product_name == "milk 2L", "unit_price"] == 4.99).all()


def test_schema_error():
    with pytest.raises(SchemaError):
        clean_receipts(pd.DataFrame({"foo": [1]}), CATALOG)
