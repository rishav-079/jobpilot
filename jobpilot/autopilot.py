"""The daily run: search, rank, look for replies, prepare the dashboard. Works with nobody watching.

Every step is separate: one failure is written to the health report and the rest still runs.
"""
from __future__ import annotations

import copy
import fcntl
import json
import plistlib
import socket
import sqlite3
import subprocess
import sys
import time
import traceback
from datetime import date, datetime
from pathlib import Path

from jobpilot import config as C
from jobpilot.db import DB

LABEL = "com.jobpilot.daily"
PLIST = Path.home() / "Library/LaunchAgents" / f"{LABEL}.plist"
HEALTH = C.HOME / "health.json"
DAILY_SOURCES = ["remotive", "remoteok", "himalayas", "arbeitnow", "weworkremotely", "jobicy", "workingnomads", "hackernews",
                 "wellfound", "greenhouse", "lever", "ashby"]


def wait_for_network(seconds: int = 180) -> bool:
    """A Mac that just woke up needs a moment before Wi-Fi works."""
    end = time.time() + seconds
    while True:
        try:
            socket.create_connection(("1.1.1.1", 443), timeout=5).close()
            return True
        except OSError:
            if time.time() > end:
                return False
            time.sleep(10)


def backup_db(keep: int = 14) -> str:
    src, folder = C.HOME / "jobs.db", C.HOME / "backups" / "daily"
    if not src.exists():
        return "nothing to back up yet"
    folder.mkdir(parents=True, exist_ok=True)
    out = folder / f"jobs-{date.today().isoformat()}.db"
    a, b = sqlite3.connect(src), sqlite3.connect(out)
    try:
        a.backup(b)
    finally:
        a.close(); b.close()
    for old in sorted(folder.glob("jobs-*.db"))[:-keep]:
        old.unlink()
    return out.name


def notify(title: str, text: str) -> None:
    script = 'on run argv\ndisplay notification (item 2 of argv) with title (item 1 of argv)\nend run'
    try:
        subprocess.run(["osascript", "-e", script, title, text], timeout=15, capture_output=True)
    except Exception:
        pass


def run(quiet: bool = False) -> dict:
    C.ensure_home()
    lock = open(C.HOME / ".daily.lock", "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print("The daily run is already going.")
        return {}
    health: dict = {"started": datetime.now().isoformat(timespec="seconds"), "steps": {}, "sources": {}}
    state: dict = {"found": [], "added": 0, "need": []}

    def step(name, fn):
        t = time.time()
        try:
            health["steps"][name] = f"ok: {fn()}"
        except Exception as e:
            health["steps"][name] = f"FAILED: {type(e).__name__}: {str(e)[:160]}"
            traceback.print_exc()
        print(f"{name}: {health['steps'][name]} ({time.time() - t:.0f}s)", flush=True)

    cfg = C.load_config()
    auto = cfg.get("autopilot") or {}
    db = DB()

    def do_search():
        from jobpilot import searcher
        from jobpilot.cli import _resume_skills
        if not wait_for_network():
            raise RuntimeError("no internet")
        skills = _resume_skills(cfg)[1]
        search = copy.deepcopy(cfg["search"])
        search["queries"] = searcher.rotate(search.get("keywords") or [], int(auto.get("keywords_per_day", 10)))
        search["max_age_days"] = min(int(search.get("max_age_days") or 14), int(auto.get("max_age_days", 14)))
        wanted = [s for s in DAILY_SOURCES if searcher.source_on(cfg["sources"].get(s, s in ("workingnomads", "hackernews")))]
        if auto.get("linkedin_public", True):
            wanted.append("linkedin-public")
        state["found"], health["sources"] = searcher.collect(searcher.api_tasks(cfg, wanted, search))
        res = searcher.store(cfg, db, state["found"], skills)
        state["added"] = res["added"]
        searcher.rescore(cfg, db, skills)
        bad = [k for k, v in health["sources"].items() if v.startswith("FAILED")]
        if health["sources"] and len(bad) == len(health["sources"]):
            raise RuntimeError("every source failed")
        return f"{len(state['found'])} seen, {res['added']} new, {len(res['scams'])} scams dropped" + (f"; not working: {', '.join(bad)}" if bad else "")

    def do_replies():
        from jobpilot import replies
        ready = [a for a in replies.accounts(cfg) if replies.connected(a)]
        if not ready:
            return "not connected yet (jobpilot inbox-setup you@gmail.com)"
        for a in ready:
            state["need"] += replies.apply_mails(db, replies.fetch(a))
        return f"{len(state['need'])} need you"

    def do_private():
        from jobpilot import private_hook
        return "; ".join(str(m.daily(cfg, state["found"])) for m in private_hook.load() if hasattr(m, "daily")) or "none"

    def do_submit():
        """Off unless you turn it on. Only complete forms on company career pages, best matches first."""
        if not auto.get("submit", False):
            return "off (JobPilot prepares, you submit)"
        from jobpilot import cli
        cap, floor = int(auto.get("submit_per_day", 5)), float(auto.get("submit_min_score", 75))
        rows = db.query(status=["new", "shortlisted"], source=["greenhouse", "lever", "ashby"], min_score=floor, limit=cap)
        if not rows:
            return "no job scored high enough today"
        cli.main(["apply", *[r["id"] for r in rows], "--auto-submit", "-y"])
        return f"tried {len(rows)}"

    step("backup", backup_db)
    step("search", do_search)
    def do_closed():
        from jobpilot import searcher
        return searcher.drop_closed(db)
    step("closed jobs", do_closed)
    step("replies", do_replies)
    step("private add-ons", do_private)
    step("submit", do_submit)
    health["finished"] = datetime.now().isoformat(timespec="seconds")
    health["added"], health["need_you"] = state["added"], state["need"]
    health["ok"] = not any(v.startswith("FAILED") for v in health["steps"].values())
    HEALTH.write_text(json.dumps(health, indent=1))

    def do_report():
        from jobpilot import dashboard
        out = C.HOME / "report.html"
        out.write_text(dashboard.render(db, cfg))
        return str(out)
    step("report", do_report)
    health["ok"] = not any(v.startswith("FAILED") for v in health["steps"].values())
    HEALTH.write_text(json.dumps(health, indent=1))
    if not quiet:
        if state["need"]:
            notify("JobPilot: a company replied", "; ".join(n["company"] for n in state["need"][:3]))
        elif not health["ok"]:
            notify("JobPilot needs a look", "; ".join(k for k, v in health["steps"].items() if v.startswith("FAILED")))
        else:
            notify("JobPilot", f"{state['added']} new jobs. Open the dashboard: jobpilot ui")
    return health


def last_health() -> dict:
    try:
        return json.loads(HEALTH.read_text())
    except (OSError, ValueError):
        return {}


# ---- schedule (macOS launchd) --------------------------------------------
def plist(hour: int, minute: int) -> dict:
    log = str(C.HOME / "daily.log")
    return {"Label": LABEL, "ProgramArguments": [str(C.PROJECT_DIR / ".venv/bin/python") if (C.PROJECT_DIR / ".venv/bin/python").exists()
                                                 else sys.executable, "-m", "jobpilot", "daily"],
            "WorkingDirectory": str(C.PROJECT_DIR), "StartCalendarInterval": {"Hour": hour, "Minute": minute},
            "StandardOutPath": log, "StandardErrorPath": log, "ProcessType": "Background",
            "EnvironmentVariables": {"PYTHONUNBUFFERED": "1", "JOBPILOT_HOME": str(C.HOME), "JOBPILOT_CONFIG": str(C.CONFIG_PATH)}}


def _launchctl(*args) -> subprocess.CompletedProcess:
    import os
    return subprocess.run(["launchctl", args[0], *[a.replace("GUI", f"gui/{os.getuid()}") for a in args[1:]]], capture_output=True, text=True)


def schedule_on(at: str) -> str:
    if sys.platform != "darwin":
        return f"On this system add a cron line instead: run `{sys.executable} -m jobpilot daily` in {C.PROJECT_DIR} at {at}."
    h, m = (int(x) for x in at.split(":"))
    if not (0 <= h < 24 and 0 <= m < 60):
        raise ValueError("time must be HH:MM")
    PLIST.parent.mkdir(parents=True, exist_ok=True)
    PLIST.write_bytes(plistlib.dumps(plist(h, m)))
    _launchctl("bootout", f"GUI/{LABEL}")
    for _ in range(10):   # bootout finishes in the background
        r = _launchctl("bootstrap", "GUI", str(PLIST))
        if r.returncode == 0:
            return f"JobPilot will run every day at {h:02d}:{m:02d} (or when the Mac next wakes up)."
        time.sleep(1)
    raise RuntimeError(f"macOS refused the schedule: {r.stderr.strip()}")


def schedule_off() -> str:
    _launchctl("bootout", f"GUI/{LABEL}")
    if PLIST.exists():
        PLIST.unlink()
    return "Daily run turned off."


def schedule_status() -> str:
    on = sys.platform == "darwin" and _launchctl("print", f"GUI/{LABEL}").returncode == 0
    h = last_health()
    last = f" Last run {h.get('finished', '?')}: {'all fine' if h.get('ok') else 'had problems'}." if h else " It hasn't run yet."
    return ("Daily run is ON." if on else "Daily run is OFF.") + last
