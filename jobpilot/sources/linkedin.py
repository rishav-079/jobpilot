"""LinkedIn job search via LinkedIn's public (logged-out) job listing pages.

Search does not use your account, so it cannot get your account flagged.
Applying (Easy Apply) happens later in the browser, signed in as you.
"""
from __future__ import annotations

import random
import re
import time
from urllib.parse import urlencode

from bs4 import BeautifulSoup

from jobpilot.models import Job
from jobpilot.sources.base import get, strip_html

SEARCH = "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search"
POSTING = "https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/{id}"


def _search_url(params: dict) -> str:
    return f"{SEARCH}?{urlencode(params)}"


def search(search_cfg: dict, li_cfg: dict) -> list[Job]:
    jobs: dict[str, Job] = {}
    max_age = search_cfg.get("max_age_days") or 7
    locations = li_cfg.get("locations") or search_cfg.get("locations") or [""]
    pages = int(li_cfg.get("pages", 2))
    for kw in search_cfg["keywords"]:
        for loc in locations:
            for page in range(pages):
                params = {"keywords": kw, "start": page * 10, "f_TPR": f"r{int(max_age) * 86400}"}
                if loc and loc.lower() != "remote":
                    params["location"] = loc
                if search_cfg.get("remote_only", True):
                    params["f_WT"] = "2"  # remote
                if li_cfg.get("easy_apply_only", True):
                    params["f_AL"] = "true"
                if li_cfg.get("experience_levels"):  # 1 intern,2 entry,3 associate,4 mid-senior,5 director
                    params["f_E"] = ",".join(str(x) for x in li_cfg["experience_levels"])
                r = get(SEARCH, params=params)
                if r.status_code != 200 or not r.text.strip():
                    break
                cards = BeautifulSoup(r.text, "html.parser").select("div.base-card, li div.job-search-card")
                if not cards:
                    break
                for c in cards:
                    urn = c.get("data-entity-urn", "")
                    m = re.search(r"(\d+)$", urn)
                    link = c.select_one("a.base-card__full-link")
                    if not m and link:
                        m = re.search(r"-(\d+)\?", link.get("href", "") + "?")
                    if not m:
                        continue
                    jid = m.group(1)
                    title = (c.select_one(".base-search-card__title") or link).get_text(strip=True)
                    company = c.select_one(".base-search-card__subtitle")
                    location = c.select_one(".job-search-card__location")
                    posted = c.select_one("time")
                    url = f"https://www.linkedin.com/jobs/view/{jid}/"
                    j = Job(source="linkedin", title=title,
                            company=company.get_text(strip=True) if company else "",
                            url=url, location=location.get_text(strip=True) if location else "",
                            remote=bool(params.get("f_WT")), posted_at=posted.get("datetime", "") if posted else "",
                            ats="linkedin", external_id=jid)
                    jobs[j.id] = j
                time.sleep(random.uniform(1.0, 2.5))

    if li_cfg.get("fetch_descriptions", True):
        for j in list(jobs.values())[: int(li_cfg.get("max_descriptions", 60))]:
            j.description = fetch_description(j.external_id)
            time.sleep(random.uniform(0.8, 2.0))
    return list(jobs.values())


def fetch_description(job_id: str) -> str:
    try:
        r = get(POSTING.format(id=job_id))
    except Exception:
        return ""
    if r.status_code != 200:
        return ""
    soup = BeautifulSoup(r.text, "html.parser")
    node = soup.select_one(".show-more-less-html__markup") or soup.select_one(".description__text")
    return strip_html(str(node)) if node else ""


# ----------------------------------------------------------------------
# Signed-in search (in the JobPilot browser). LinkedIn's public search
# ignores the Remote filter, so remote-only searches must use this.
# ----------------------------------------------------------------------
CARDS_JS = r"""() => {
  const out = [];
  for (const c of document.querySelectorAll('[componentkey^="job-card-component-ref-"][role=button], [data-job-id], [data-occludable-job-id]')) {
    const id = (c.getAttribute('componentkey') || '').replace('job-card-component-ref-', '') || c.dataset.jobId || c.dataset.occludableJobId;
    if (!/^\d+$/.test(id)) continue;
    const lines = c.innerText.split('\n').map(s => s.trim()).filter(s => s && s !== '·');
    out.push({id, lines});
  }
  return out;
}"""
WORKPLACE_RE = re.compile(r"\((Remote|On-site|Hybrid)\)\s*$")


def _parse_card(lines: list[str]) -> tuple[str, str, str, str] | None:
    """-> (title, company, location, workplace) from a result card's text lines."""
    loc_i = next((i for i, l in enumerate(lines) if WORKPLACE_RE.search(l)), None)
    if loc_i is None or loc_i < 2:
        return None
    m = WORKPLACE_RE.search(lines[loc_i])
    head = [l for l in lines[:loc_i] if not l.endswith("(Verified job)")] or lines[:loc_i]
    title, company = (head[0], head[1]) if len(head) >= 2 else (re.sub(r"\s*\(Verified job\)$", "", lines[0]), head[-1])
    return title, company, WORKPLACE_RE.sub("", lines[loc_i]).strip(), m.group(1)


def search_signed_in(browser, search_cfg: dict, li_cfg: dict) -> list[Job]:
    from jobpilot.sources.base import title_matches
    page = browser.page()
    jobs: dict[str, Job] = {}
    max_age = int(search_cfg.get("max_age_days") or 7)
    remote_only = search_cfg.get("remote_only", True)
    locations = li_cfg.get("locations") or search_cfg.get("locations") or [""]
    pages = int(li_cfg.get("pages", 2))
    for kw in search_cfg["keywords"]:
        for loc in locations:
            for pg in range(pages):
                params = {"keywords": kw, "f_TPR": f"r{max_age * 86400}", "start": pg * 25}
                if loc and loc.lower() != "remote":
                    params["location"] = loc
                if remote_only:
                    params["f_WT"] = "2"
                if li_cfg.get("easy_apply_only", True):
                    params["f_AL"] = "true"
                if li_cfg.get("experience_levels"):
                    params["f_E"] = ",".join(str(x) for x in li_cfg["experience_levels"])
                cards: dict[str, list[str]] = {}
                try:
                    page.goto(f"https://www.linkedin.com/jobs/search/?{urlencode(params)}",
                              wait_until="domcontentloaded", timeout=45000)
                    page.wait_for_timeout(5000)
                    for _ in range(6):  # the result list loads lazily as it scrolls
                        for c in page.evaluate(CARDS_JS):
                            cards[c["id"]] = c["lines"]
                        page.mouse.move(300, 500)
                        page.mouse.wheel(0, 2500)
                        page.wait_for_timeout(900)
                except Exception as e:  # one slow/failed page shouldn't lose the whole search
                    print(f"    (skipped '{kw}' / {loc or 'any'}: {type(e).__name__})")
                    break
                if not cards:
                    break
                for jid, lines in cards.items():
                    parsed = _parse_card(lines)
                    if not parsed:
                        continue
                    title, company, location, workplace = parsed
                    if remote_only and workplace != "Remote":
                        continue
                    if not title_matches(title, search_cfg["keywords"]):
                        continue
                    j = Job(source="linkedin", title=title, company=company,
                            url=f"https://www.linkedin.com/jobs/view/{jid}/", location=location or "Remote",
                            remote=workplace == "Remote", ats="linkedin", external_id=jid)
                    jobs[j.id] = j
                if len(cards) < 20:
                    break
                time.sleep(random.uniform(2.0, 4.0))

    if li_cfg.get("fetch_descriptions", True):
        for j in list(jobs.values())[: int(li_cfg.get("max_descriptions", 60))]:
            j.description = fetch_description(j.external_id)
            time.sleep(random.uniform(0.8, 2.0))
    return list(jobs.values())
