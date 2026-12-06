import numpy as np
import pandas as pd

from pricelens.profitability import breakeven_lift, promo_outcome, recommend


def test_breakeven_formula():
    assert np.isclose(breakeven_lift(0.20, 0.30), 2.0)        # needs +200%
    assert np.isclose(breakeven_lift(0.10, 0.40), 1 / 3)
    assert np.isinf(breakeven_lift(0.40, 0.30))                # discount > margin: impossible
    assert np.isclose(breakeven_lift(0.20, 0.30, funding=0.5), 0.5)


def test_profit_is_zero_exactly_at_breakeven():
    p, c, d = 10.0, 7.0, 0.2
    need = float(breakeven_lift(d, 1 - c / p))
    e = np.log(1 + need) / np.log(1 - d)                       # elasticity that delivers that lift
    o = promo_outcome(p, c, q0=10, discount=d, elasticity=e, post_days=0)
    assert abs(float(o["incremental_profit"])) < 1e-8


def test_no_response_loses_markdown_and_dip_hurts():
    o = promo_outcome(10, 7, 10, 0.2, elasticity=0.0, post_days=0)
    assert np.isclose(float(o["incremental_profit"]), -0.2 * 10 * 10 * 7)
    a = promo_outcome(10, 7, 10, 0.2, -3.0, dip=1.0)["incremental_profit"]
    b = promo_outcome(10, 7, 10, 0.2, -3.0, dip=0.8)["incremental_profit"]
    assert b < a


def test_funding_increases_profit():
    a = promo_outcome(10, 7, 10, 0.2, -2.0)["incremental_profit"]
    b = promo_outcome(10, 7, 10, 0.2, -2.0, funding=0.5)["incremental_profit"]
    assert np.isclose(b - a, 0.5 * 0.2 * 10 * 10 * 7 * 0.8 ** -2.0)


def test_recommend_rejects_losers():
    scen = pd.DataFrame({
        "product_name": ["a", "a", "b", "b"], "category": "x", "discount": [0.1, 0.2, 0.1, 0.2],
        "elasticity": -2.0, "margin_pct": 0.3, "vendor_funding_share": 0.0,
        "exp_incremental_profit": [5.0, 12.0, -3.0, -9.0], "profit_p05": 0.0, "profit_p95": 0.0,
        "prob_profitable": [0.6, 0.8, 0.2, 0.1], "exp_roi": 0.0})
    r = recommend(scen).set_index("product_name")
    assert r.loc["a", "recommended_discount"] == 0.2
    assert r.loc["b", "recommendation"] == "do not promote"
