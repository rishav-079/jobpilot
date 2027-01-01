"""Naukri search. Naukri blocks plain HTTP clients, so this loads the real search
page in the browser and reads the JSON the page itself fetches."""
from __future__ import annotations

import random
import re
from urllib.parse import quote

from jobpilot.models import Job
from jobpilot.sources.base import queries, strip_html


def _slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")


def search(browser, search_cfg: dict, nk_cfg: dict) -> list[Job]:
    page = browser.page()
    captured: list[dict] = []

    def on_response(resp):
        if "/jobapi/v3/search" in resp.url and resp.status == 200:
            try:
                captured.append(resp.json())
            except Exception:
                pass

    page.on("response", on_response)
    jobs: dict[str, Job] = {}
    pages = int(nk_cfg.get("pages", 2))
    onsite = bool(nk_cfg.get("onsite"))   # office jobs across India as well as remote ones
    wfh = not onsite and bool(search_cfg.get("remote_only", True) or nk_cfg.get("work_from_home", True))
    try:
        for kw in queries(search_cfg):
            for loc in (nk_cfg.get("locations") or [""]):
                for p in range(1, pages + 1):
                    slug = f"{_slug(kw)}-jobs" + (f"-in-{_slug(loc)}" if loc else "") + (f"-{p}" if p > 1 else "")
                    url = f"https://www.naukri.com/{slug}?k={quote(kw)}"
                    if loc:
                        url += f"&l={quote(loc)}"
                    if wfh:
                        url += "&wfhType=2"  # 2 = remote / work from home
                    if nk_cfg.get("experience") is not None:
                        url += f"&experience={int(nk_cfg['experience'])}"
                    if search_cfg.get("max_age_days"):
                        url += f"&jobAge={min(int(search_cfg['max_age_days']), 30)}"
                    captured.clear()
                    page.goto(url, wait_until="domcontentloaded")
                    page.wait_for_timeout(int(random.uniform(3500, 6000)))
                    found = 0
                    for payload in captured:
                        for d in payload.get("jobDetails", []):
                            j = _to_job(d, wfh) if (wfh or onsite or re.search(r"remote|work from home|wfh", str(d), re.I)) else None
                            if j:
                                jobs[j.id] = j
                                found += 1
                    if not found:
                        break
    finally:
        page.remove_listener("response", on_response)
    return list(jobs.values())


def _to_job(d: dict, wfh: bool = True) -> Job | None:
    jd = d.get("jdURL") or ""
    if not jd:
        return None
    url = jd if jd.startswith("http") else f"https://www.naukri.com{jd}"
    ph = {p.get("type"): p.get("label", "") for p in d.get("placeholders", [])}
    loc = ph.get("location", "")
    return Job(source="naukri", title=d.get("title", ""), company=d.get("companyName", ""), url=url,
               location=loc, remote=wfh or bool(re.search(r"remote|work from home|hybrid", loc, re.I)),
               description=strip_html(d.get("jobDescription", "")) + f"\nSkills: {d.get('tagsAndSkills', '')}"
               + f"\nExperience: {ph.get('experience', '')}",
               posted_at=str(d.get("createdDate", "")), salary=ph.get("salary", ""),
               tags=[t.strip() for t in (d.get("tagsAndSkills") or "").split(",") if t.strip()],
               ats="naukri", external_id=str(d.get("jobId", "")))
