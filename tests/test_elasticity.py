import numpy as np
import pandas as pd

from pricelens.elasticity import empirical_bayes, fit_pooled


def _panel(true_e, seed=0, days=180):
    rng = np.random.default_rng(seed)
    rows = []
    for name, e in true_e.items():
        price = np.full(days, 5.0)
        promo = np.zeros(days, bool)
        for s, d in zip(range(15, days - 10, 30), [0.1, 0.2, 0.3, 0.15, 0.25, 0.1]):
            price[s:s + 7] = 5.0 * (1 - d)
            promo[s:s + 7] = True
        post = np.zeros(days, bool)
        for s in range(15, days - 10, 30):
            post[s + 7:s + 14] = True
        dates = pd.date_range("2025-01-06", periods=days)
        mu = 30 * (price / 5.0) ** e * np.where(promo, 1.1, 1.0) * np.where(post, 0.9, 1.0)
        units = rng.poisson(mu)
        rows.append(pd.DataFrame({
            "product_name": name, "category": "c", "date": dates, "price": price, "units": units,
            "is_promo": promo, "post_promo": post, "dow": dates.day_of_week,
            "trend": np.arange(days) / 7, "log_price": np.log(price),
            "log_units": np.log(np.where(units > 0, units, np.nan)),
        }))
    return pd.concat(rows, ignore_index=True)


def test_pooled_poisson_recovers_elasticity():
    truth = {"a": -0.6, "b": -1.5, "c": -2.5}
    est, _, poi = fit_pooled(_panel(truth))
    pe = est[est.model == "pooled_poisson"].set_index("product_name").elasticity
    for k, v in truth.items():
        assert abs(pe[k] - v) < 0.3, (k, pe[k], v)
    assert abs(np.exp(poi.params["is_promo"]) - 1.1) < 0.06


def test_empirical_bayes_shrinks_noisy_more():
    est = pd.DataFrame({"product_name": list("abcd"), "model": "m",
                        "elasticity": [-1.0, -2.0, -0.2, -3.5], "se": [0.05, 0.05, 1.0, 1.0]})
    cats = pd.DataFrame({"product_name": list("abcd"), "category": "x"})
    eb = empirical_bayes(est, cats).set_index("product_name")
    assert eb.loc["a", "shrink_weight"] > eb.loc["c", "shrink_weight"]
    moved = (eb.elasticity - est.set_index("product_name").elasticity).abs()
    assert moved["c"] > moved["a"] and moved["d"] > moved["b"]
    assert (eb.se <= est.set_index("product_name").se + 1e-12).all()
