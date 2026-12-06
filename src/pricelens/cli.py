"""Command-line interface.

    pricelens simulate             # regenerate synthetic receipts + ground truth
    pricelens run                  # full pipeline (simulates first if no data exists)
    pricelens run --config my.yaml --raw data/raw/receipts.csv --no-plots
"""
from __future__ import annotations

import argparse
import logging
import sys
import time

from .config import load_config


def _cmd_simulate(args) -> int:
    from .simulate import write_simulation
    cfg = load_config(args.config)
    out = write_simulation(cfg)
    print(f"wrote {len(out['raw_receipts']):,} raw receipt lines -> {cfg.path('raw_receipts')}")
    return 0


def _cmd_run(args) -> int:
    from .pipeline import run_pipeline
    from .report import write_summary
    cfg = load_config(args.config)
    if args.raw:
        cfg = cfg.with_overrides({"paths": {"raw_receipts": args.raw}})
    if not cfg.path("raw_receipts").exists():
        if args.raw:
            print(f"error: {args.raw} not found", file=sys.stderr)
            return 1
        print("no receipts found; generating synthetic data first")
        _cmd_simulate(args)
    t = time.time()
    res = run_pipeline(cfg)
    if not args.no_plots:
        from .plots import make_all
        make_all(res, cfg)
    write_summary(cfg, res)
    print(f"done in {time.time() - t:.1f}s -> {cfg.path('tables_dir')} and {cfg.path('summary')}")
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="pricelens", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("-v", "--verbose", action="store_true")
    sub = p.add_subparsers(dest="command", required=True)
    s = sub.add_parser("simulate", help="generate synthetic receipts with known ground truth")
    s.add_argument("--config", default=None)
    s.set_defaults(func=_cmd_simulate)
    r = sub.add_parser("run", help="run the full pipeline")
    r.add_argument("--config", default=None)
    r.add_argument("--raw", default=None, help="path to a raw receipts CSV (overrides config)")
    r.add_argument("--no-plots", action="store_true")
    r.set_defaults(func=_cmd_run)
    args = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO if args.verbose else logging.WARNING,
                        format="%(levelname)s %(name)s: %(message)s")
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
