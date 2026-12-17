from __future__ import annotations

import os
import shutil
from pathlib import Path

import yaml

PROJECT_DIR = Path(__file__).resolve().parent.parent
HOME = Path(os.environ.get("JOBPILOT_HOME", PROJECT_DIR / "data"))
CONFIG_PATH = Path(os.environ.get("JOBPILOT_CONFIG", PROJECT_DIR / "config.yaml"))
EXAMPLE_CONFIG = PROJECT_DIR / "config.example.yaml"


class ConfigError(Exception):
    pass


def ensure_home() -> Path:
    HOME.mkdir(parents=True, exist_ok=True)
    (HOME / "cover_letters").mkdir(exist_ok=True)
    (HOME / "screenshots").mkdir(exist_ok=True)
    return HOME


def init_config(force: bool = False) -> Path:
    if CONFIG_PATH.exists() and not force:
        return CONFIG_PATH
    shutil.copy(EXAMPLE_CONFIG, CONFIG_PATH)
    return CONFIG_PATH


def load_config() -> dict:
    if not CONFIG_PATH.exists():
        raise ConfigError(f"No config found at {CONFIG_PATH}. Run: jobpilot init")
    with open(CONFIG_PATH) as f:
        cfg = yaml.safe_load(f) or {}
    cfg.setdefault("profile", {})
    cfg.setdefault("search", {})
    cfg.setdefault("sources", {})
    cfg.setdefault("apply", {})
    cfg.setdefault("answers", {})
    cfg.setdefault("ai", {})
    resume = cfg.get("resume_pdf") or ""
    if resume:
        rp = Path(os.path.expanduser(resume))
        cfg["resume_pdf"] = str(rp if rp.is_absolute() else (PROJECT_DIR / rp).resolve())
    else:
        cfg["resume_pdf"] = ""
    return cfg


def profile_problems(cfg: dict) -> list[str]:
    """Things that must be filled in before applying."""
    p = cfg.get("profile", {})
    probs = []
    for key in ("first_name", "last_name", "email", "phone"):
        if not str(p.get(key) or "").strip():
            probs.append(f"profile.{key} is empty")
    if not cfg.get("resume_pdf") or not Path(cfg["resume_pdf"]).exists():
        probs.append("resume_pdf is missing or the file does not exist")
    if not (cfg.get("search", {}).get("keywords")):
        probs.append("search.keywords is empty")
    return probs


def profile_warnings(cfg: dict) -> list[str]:
    """Optional fields many forms ask for; left blank they become questions for you."""
    p = cfg.get("profile", {})
    keys = ["city", "linkedin_url", "notice_period_days", "current_ctc", "expected_ctc"]
    return [f"profile.{k} is empty (forms that ask for it will wait for you)" for k in keys
            if str(p.get(k) or "").strip() == ""]
