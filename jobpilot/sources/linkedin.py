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
from jobpilot.sources.base import get, queries, strip_html, title_matches

SEARCH = "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search"
POSTING = "https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/{id}"


def _search_url(params: dict) -> str:
    return f"{SEARCH}?{urlencode(params)}"


def search(search_cfg: dict, li_cfg: dict) -> list[Job]:
    jobs: dict[str, Job] = {}
    max_age = search_cfg.get("max_age_days") or 7
    locations = li_cfg.get("locations") or search_cfg.get("locations") or [""]
    pages = int(li_cfg.get("pages", 2))
    for kw in queries(search_cfg):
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
                r = get(SEARCH, params=params, tries=1)
                if r.status_code in (429, 999):   # LinkedIn says slow down: stop for today, keep what we have
                    if not jobs:
                        raise RuntimeError("LinkedIn asked JobPilot to slow down; it will try again tomorrow")
                    return _describe(jobs, li_cfg)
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
                    if title_matches(title, search_cfg["keywords"]):   # LinkedIn pads results with unrelated jobs
                        jobs[j.id] = j
                time.sleep(random.uniform(1.0, 2.5))

    return _describe(jobs, li_cfg)


def fetch_description(job_id: str) -> str:
    try:
        r = get(POSTING.format(id=job_id), tries=1)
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
# LinkedIn's newer result cards name only the city, so "Bengaluru" has to be recognised as India.
INDIA_CITY_RE = re.compile(r"\b(bengaluru|bangalore|mumbai|navi mumbai|thane|pune|delhi|gurugram|gurgaon|noida|faridabad|ghaziabad|"
                           r"hyderabad|secunderabad|chennai|coimbatore|kolkata|ahmedabad|surat|vadodara|rajkot|jaipur|indore|bhopal|lucknow|kanpur|"
                           r"chandigarh|mohali|kochi|cochin|thiruvananthapuram|trivandrum|visakhapatnam|nagpur|nashik|mysuru|mysore|mangaluru|"
                           r"bhubaneswar|goa|dehradun|patna|guwahati)\b", re.I)
GEO_IDS = {"india": "102713980", "worldwide": "92000000"}   # the newer search page ignores the location's name
WORKPLACE_RE = re.compile(r"\((Remote|On-site|Hybrid)\)\s*$")


def _describe(jobs: dict[str, Job], li_cfg: dict) -> list[Job]:
    """Add job descriptions, stopping early if LinkedIn stops answering."""
    blanks = 0
    if li_cfg.get("fetch_descriptions", True):
        for j in list(jobs.values())[: int(li_cfg.get("max_descriptions", 60))]:
            j.description = fetch_description(j.external_id)
            blanks = 0 if j.description else blanks + 1
            if blanks >= 3:
                break
            time.sleep(random.uniform(0.8, 2.0))
    return list(jobs.values())


def _parse_card(lines: list[str]) -> tuple[str, str, str, str] | None:
    """-> (title, company, location, workplace) from a result card's text lines."""
    loc_i = next((i for i, l in enumerate(lines) if WORKPLACE_RE.search(l)), None)
    if loc_i is None or loc_i < 2:
        return None
    m = WORKPLACE_RE.search(lines[loc_i])
    head: list[str] = []   # the title is often repeated ("Selected, X", "X (Verified job)", "X"): keep it once
    for l in lines[:loc_i]:
        l = re.sub(r"^Selected, |\s*\(Verified job\)$", "", l).strip()
        if l and l not in head:
            head.append(l)
    if len(head) < 2:
        return None
    title, company = head[0], head[1]
    return title, company, WORKPLACE_RE.sub("", lines[loc_i]).strip(), m.group(1)


def search_signed_in(browser, search_cfg: dict, li_cfg: dict) -> list[Job]:
    from jobpilot.sources.base import title_matches, location_ok
    page = browser.page()
    jobs: dict[str, Job] = {}
    max_age = int(search_cfg.get("max_age_days") or 7)
    remote_only = search_cfg.get("remote_only", True)
    onsite = search_cfg.get("onsite_locations") or []
    locations = li_cfg.get("locations") or search_cfg.get("locations") or [""]
    pages = int(li_cfg.get("pages", 2))
    for kw in queries(search_cfg):
        for loc in locations:
            # in a place where on-site/hybrid is fine, search every workplace type, not just remote
            any_workplace = bool(loc) and location_ok(loc, onsite) and bool(onsite)
            for pg in range(pages):
                params = {"keywords": kw, "f_TPR": f"r{max_age * 86400}", "start": pg * 25}
                if loc and loc.lower() != "remote":
                    params["location"] = loc
                    if loc.lower() in GEO_IDS:
                        params["geoId"] = GEO_IDS[loc.lower()]
                if remote_only and not any_workplace:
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
                    if INDIA_CITY_RE.search(location) and "india" not in location.lower():
                        location += ", India"
                    if remote_only and workplace != "Remote" and not (onsite and location_ok(location, onsite)
                                                                       and location):
                        continue
                    if not title_matches(title, search_cfg["keywords"]):
                        continue
                    j = Job(source="linkedin", title=title, company=company,
                            url=f"https://www.linkedin.com/jobs/view/{jid}/", location=location or "Remote",
                            remote=workplace == "Remote", ats="linkedin", external_id=jid,
                            )
                    if workplace and workplace != "Remote":
                        j.location = f"{location} ({workplace})"
                    jobs[j.id] = j
                if len(cards) < 20:
                    break
                time.sleep(random.uniform(2.0, 4.0))

    return _describe(jobs, li_cfg)
