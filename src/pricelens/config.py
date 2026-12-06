"""Configuration loading.

The YAML file is the single source of truth for thresholds, file paths and
simulation settings. Paths in the YAML are relative to the project root.
"""
from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import yaml

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CONFIG = PROJECT_ROOT / "config" / "default.yaml"


class Config:
    """Thin wrapper around the parsed YAML dict.

    ``cfg["elasticity"]["min_days"]`` works like a dict; ``cfg.path("tables_dir")``
    returns an absolute ``Path`` (and creates directories for *_dir keys).
    """

    def __init__(self, data: dict[str, Any], root: Path = PROJECT_ROOT):
        self.data = data
        self.root = Path(root)

    def __getitem__(self, key: str) -> Any:
        return self.data[key]

    def get(self, key: str, default: Any = None) -> Any:
        return self.data.get(key, default)

    def path(self, key: str) -> Path:
        p = Path(self.data["paths"][key])
        p = p if p.is_absolute() else self.root / p
        if key.endswith("_dir"):
            p.mkdir(parents=True, exist_ok=True)
        else:
            p.parent.mkdir(parents=True, exist_ok=True)
        return p

    def with_overrides(self, overrides: dict[str, Any]) -> Config:
        """Return a copy with nested keys overridden (used by tests)."""
        data = copy.deepcopy(self.data)
        _deep_update(data, overrides)
        return Config(data, self.root)


def _deep_update(base: dict, upd: dict) -> None:
    for k, v in upd.items():
        if isinstance(v, dict) and isinstance(base.get(k), dict):
            _deep_update(base[k], v)
        else:
            base[k] = v


def load_config(path: str | Path | None = None, root: str | Path | None = None) -> Config:
    path = Path(path) if path else DEFAULT_CONFIG
    with open(path) as f:
        data = yaml.safe_load(f)
    return Config(data, Path(root) if root else PROJECT_ROOT)
