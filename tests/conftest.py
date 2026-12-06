import pytest

from pricelens.config import load_config


@pytest.fixture(scope="session")
def small_cfg(tmp_path_factory):
    """A small, fast configuration writing everything to a temp directory."""
    tmp = tmp_path_factory.mktemp("pricelens")
    cfg = load_config()
    return cfg.with_overrides({
        "paths": {
            "raw_receipts": str(tmp / "raw_receipts.csv"),
            "product_catalog": str(tmp / "product_catalog.csv"),
            "name_map": str(tmp / "product_name_map.csv"),
            "truth_dir": str(tmp / "truth"),
            "processed_dir": str(tmp / "processed"),
            "tables_dir": str(tmp / "tables"),
            "figures_dir": str(tmp / "figures"),
            "summary": str(tmp / "SUMMARY.md"),
        },
        "simulation": {"days": 140, "n_customers": 500, "anonymous_baskets_per_day": 40},
        "simulation_profit": {"n_draws": 500},
    })


@pytest.fixture(scope="session")
def pipeline_results(small_cfg):
    from pricelens.pipeline import run_pipeline
    from pricelens.simulate import write_simulation
    write_simulation(small_cfg)
    return run_pipeline(small_cfg)
