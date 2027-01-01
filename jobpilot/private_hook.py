"""Loads your own add-ons from private/*.py (never committed). An add-on may define:

daily(cfg, found) -> str      work to do in the daily run; found = every job seen before filtering
section(cfg) -> str           HTML for the dashboard
register(subparsers)          extra commands
"""
from __future__ import annotations

import importlib.util

from jobpilot.config import PROJECT_DIR


def load() -> list:
    mods = []
    folder = PROJECT_DIR / "private"
    for f in sorted(folder.glob("*.py")) if folder.is_dir() else []:
        if f.name.startswith(("_", "test")):
            continue
        spec = importlib.util.spec_from_file_location(f"jobpilot_private_{f.stem}", f)
        mod = importlib.util.module_from_spec(spec)
        try:
            spec.loader.exec_module(mod)
            mods.append(mod)
        except Exception as e:
            print(f"(private add-on {f.name} skipped: {type(e).__name__}: {e})")
    return mods
