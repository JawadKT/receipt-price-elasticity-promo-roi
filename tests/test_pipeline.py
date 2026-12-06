"""End-to-end: simulate -> clean -> detect -> model -> simulate profit, on a small dataset."""
import pandas as pd

EXPECTED_TABLES = {
    "data_quality", "promo_events_detected", "permanent_price_changes", "elasticity_estimates",
    "elasticity_all_models", "promo_effects", "period_comparison", "promo_event_outcomes",
    "event_study", "promo_scenarios", "promo_recommendations", "validation_elasticity",
}


def test_all_tables_written(small_cfg, pipeline_results):
    assert EXPECTED_TABLES <= set(pipeline_results.tables)
    for name in EXPECTED_TABLES:
        assert (small_cfg.path("tables_dir") / f"{name}.csv").exists()


def test_panel_is_complete_grid(pipeline_results):
    d = pipeline_results.frames["daily"]
    assert len(d) == d.product_name.nunique() * d.date.nunique()
    assert d.price.notna().all()


def test_detection_matches_truth(pipeline_results):
    v = pipeline_results.tables["validation_detection"].set_index("metric").value
    assert v["promo_day_precision"] > 0.95 and v["promo_day_recall"] > 0.95


def test_selected_model_is_reasonable(pipeline_results):
    v = pipeline_results.tables["validation_elasticity"].set_index("model")
    assert abs(v.loc["pooled_poisson_eb", "bias"]) < 0.25
    assert v.loc["pooled_poisson_eb", "rmse"] < v.loc["naive", "rmse"]


def test_elasticities_negative_and_promos_lift_sales(pipeline_results):
    T = pipeline_results.tables
    assert (T["elasticity_estimates"].elasticity < 0).mean() > 0.9
    assert T["period_comparison"].units_lift_pct.median() > 0


def test_summary(small_cfg, pipeline_results):
    from pricelens.report import write_summary
    text = write_summary(small_cfg, pipeline_results)
    assert "Promotion profitability" in text
    rec = pd.read_csv(small_cfg.path("tables_dir") / "promo_recommendations.csv")
    assert set(rec.columns) >= {"product_name", "recommendation", "prob_profitable"}


def test_cli_run(small_cfg, pipeline_results, tmp_path):
    import yaml

    from pricelens.cli import main
    cfg_file = tmp_path / "cfg.yaml"
    cfg_file.write_text(yaml.safe_dump(small_cfg.data))
    assert main(["run", "--config", str(cfg_file), "--no-plots"]) == 0
    assert main(["run", "--config", str(cfg_file), "--raw", str(tmp_path / "missing.csv")]) == 1
