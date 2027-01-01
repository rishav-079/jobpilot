"""Search every source without letting one broken site stop the rest."""
from __future__ import annotations

import copy
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from typing import Callable

from jobpilot.db import DB, row_to_job
from jobpilot.models import Job, detect_ats
from jobpilot.sources.base import is_excluded, location_ok

BOARDS = ("remotive", "remoteok", "himalayas", "arbeitnow", "weworkremotely", "jobicy", "wellfound", "workingnomads", "hackernews")
ATS = ("greenhouse", "lever", "ashby")


def source_on(v) -> bool:
    if isinstance(v, dict):
        return v.get("enabled", True) and (bool(v.get("companies")) or "companies" not in v)
    return bool(v)


def rotate(keywords: list[str], n: int, day: int | None = None) -> list[str]:
    """A different slice each day, so every keyword gets its turn and no site is hammered."""
    if not n or n >= len(keywords):
        return list(keywords)
    day = date.today().toordinal() if day is None else day
    start = (day * n) % len(keywords)
    return (keywords + keywords)[start:start + n]


def api_tasks(cfg: dict, wanted: list[str], search: dict) -> dict[str, Callable[[], list[Job]]]:
    from jobpilot.sources import ats, linkedin, remote_boards
    src = cfg["sources"]
    tasks: dict[str, Callable[[], list[Job]]] = {}
    for name in wanted:
        if name in BOARDS:
            tasks[name] = lambda f=getattr(remote_boards, name): f(search)
        elif name in ATS:
            v = src.get(name) or {}
            companies = v.get("companies", []) if isinstance(v, dict) else v
            tasks[name] = lambda f=getattr(ats, name), c=companies: f(c, search)
        elif name == "linkedin-public":
            s = copy.deepcopy(search)
            s["remote_only"] = False   # the public pages ignore that filter; your onsite_locations cover India
            li = {**(src.get("linkedin") or {}), "locations": search.get("onsite_locations") or ["India"], "pages": 1,
                  "max_descriptions": 25}
            tasks[name] = lambda: linkedin.search(s, li)
    return tasks


def collect(tasks: dict[str, Callable[[], list[Job]]], report=lambda name, n, err: None) -> tuple[list[Job], dict[str, str]]:
    found: list[Job] = []
    health: dict[str, str] = {}
    with ThreadPoolExecutor(max_workers=6) as pool:
        futures = {name: pool.submit(fn) for name, fn in tasks.items()}
        for name, fut in futures.items():
            try:
                jobs = fut.result()
                found += jobs
                health[name] = f"{len(jobs)} jobs"
                report(name, len(jobs), None)
            except Exception as e:
                health[name] = f"FAILED: {type(e).__name__}: {str(e)[:100]}"
                report(name, 0, e)
    return found, health


def collect_one(name: str, fn: Callable[[], list[Job]], report) -> tuple[list[Job], dict[str, str]]:
    """Same promise as collect(), on this thread (the browser can't be used from another one)."""
    try:
        jobs = fn()
        report(name, len(jobs), None)
        return jobs, {name: f"{len(jobs)} jobs"}
    except Exception as e:
        report(name, 0, e)
        return [], {name: f"FAILED: {e}"}


def store(cfg: dict, db: DB, found: list[Job], skills: set[str]) -> dict:
    """Drop scams and jobs that can't fit, score the rest, find the company's own form, save new ones."""
    from jobpilot.matcher import explain
    from jobpilot.scam import lookalike_domain, red_flags
    s = cfg["search"]
    years = float(cfg.get("profile", {}).get("years_experience") or 1.5)
    kept, scams, why = [], [], {}
    for j in found:
        flags = red_flags(j) + (["look-alike company domain"] if lookalike_domain(j.apply_url or j.url, j.company) else [])
        if flags:
            scams.append((j, flags))
            continue
        if is_excluded(j.title, s.get("exclude_title_keywords")) or not location_ok(j.location, s.get("eligible_locations")):
            continue
        if any(x.lower() in j.company.lower() for x in s.get("exclude_companies") or []):
            continue
        if not db.is_new(j):
            continue
        j.score, why[j.id] = explain(j, skills, s, years)
        kept.append(j)

    board = [j for j in kept if j.source in BOARDS and j.source not in ("hackernews", "arbeitnow", "wellfound")
             and j.score >= float(s.get("min_score") or 0)]
    if board:
        from jobpilot.sources.resolve import find_original

        def original(j):
            try:
                return find_original(j.company, j.title)
            except Exception:
                return None
        with ThreadPoolExecutor(max_workers=6) as pool:
            for j, u in zip(board, pool.map(original, board)):
                if u:
                    j.apply_url, j.ats = u, detect_ats(u)
    added = db.upsert_jobs(kept)
    for j in kept:
        db.update(j.id, why="; ".join(why[j.id]))
    return {"added": added, "scams": scams}


CLOSED = re.compile(r"no longer (accepting|available|open|active)|(job|position|role|posting) (has|is|was)( been)? (closed|filled|expired|removed|no longer)"
                    r"|this job (has )?(expired|closed)|applications? (are |is )?(now )?closed|job not found", re.I)


def drop_closed(db: DB, limit: int = 25) -> str:
    """Open the best saved jobs and skip the ones that closed, so you never fill in a dead form."""
    from bs4 import BeautifulSoup
    from jobpilot.sources.base import get, strip_html
    from jobpilot.sources.linkedin import POSTING
    rows = db.conn.execute("SELECT * FROM jobs WHERE status IN ('new','shortlisted','needs_review') AND source NOT IN ('naukri','hackernews') "
                           "ORDER BY score DESC LIMIT ?", (limit,)).fetchall()

    def look(r):
        li = r["source"] == "linkedin" and r["external_id"]
        try:
            res = get(POSTING.format(id=r["external_id"]) if li else (r["apply_url"] or r["url"]), tries=1, timeout=20)
        except Exception:
            return r, None, ""
        if res.status_code in (404, 410):
            return r, True, ""
        if res.status_code != 200:   # blocked or busy: we don't know, so keep the job
            return r, None, ""
        company = ""
        if li:
            node = BeautifulSoup(res.text, "html.parser").select_one(".topcard__org-name-link, .topcard__flavor")
            company = node.get_text(strip=True) if node else ""
        text = strip_html(re.sub(r"(?is)<(script|style)\b.*?</\1>", " ", res.text))
        return r, bool(CLOSED.search(text)), company
    closed = unknown = 0
    with ThreadPoolExecutor(max_workers=5) as pool:
        for r, shut, company in pool.map(look, rows):
            if company and r["company"] == r["title"] != company:
                db.update(r["id"], company=company)
            if shut:
                db.set_status(r["id"], "skipped", "closed: the job page is gone or says it no longer takes applications")
                closed += 1
            unknown += shut is None
    return f"{len(rows)} checked, {closed} closed and removed" + (f", {unknown} couldn't be checked" if unknown else "")


def rescore(cfg: dict, db: DB, skills: set[str]) -> int:
    """Re-rank everything still waiting, so posts that got old move down."""
    from jobpilot.matcher import explain
    years = float(cfg.get("profile", {}).get("years_experience") or 1.5)
    rows = db.conn.execute("SELECT * FROM jobs WHERE status IN ('new','shortlisted','needs_review','failed')").fetchall()
    for r in rows:
        score, why = explain(row_to_job(r), skills, cfg["search"], years)
        db.conn.execute("UPDATE jobs SET score=?, why=? WHERE id=?", (score, "; ".join(why), r["id"]))
    db.conn.commit()
    return len(rows)
