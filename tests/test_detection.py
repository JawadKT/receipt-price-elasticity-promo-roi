import numpy as np
import pandas as pd

from pricelens.detection import detect, detect_series


def test_promo_and_permanent_increase():
    p = np.full(120, 5.0)
    p[30:37] = 4.0          # 20% promo
    p[70:] = 5.5            # permanent +10%
    p[90:97] = 4.4          # promo off the new regular price
    ref, promo = detect_series(p)
    assert promo[30:37].all() and promo[90:97].all()
    assert promo.sum() == 14
    assert ref[80] == 5.5 and ref[93] == 5.5


def test_long_discount_is_permanent_cut():
    p = np.full(100, 5.0)
    p[40:] = 4.5            # never comes back -> not a promo
    ref, promo = detect_series(p, max_promo_days=21)
    assert not promo[40:].any()
    assert ref[50] == 4.5


def test_detect_panel_outputs():
    dates = pd.date_range("2025-01-01", periods=60)
    price = np.full(60, 3.0)
    price[20:27] = 2.4
    daily = pd.DataFrame({"product_name": "x", "date": dates, "price": price})
    ann, events, perms = detect(daily)
    assert len(events) == 1 and abs(events.depth.iloc[0] - 0.2) < 1e-6
    assert ann.post_promo.sum() == 7 and ann.loc[27:33, "post_promo"].all()
    assert len(perms) == 0
