"""Public remote-job boards with free JSON APIs (no login needed)."""
from __future__ import annotations

from jobpilot.models import Job
from jobpilot.sources.base import get, strip_html, title_matches, too_old


def remotive(search: dict) -> list[Job]:
    jobs: dict[str, Job] = {}
    for kw in search["keywords"]:
        r = get("https://remotive.com/api/remote-jobs", params={"search": kw, "limit": 100})
        if r.status_code != 200:
            continue
        for d in r.json().get("jobs", []):
            if not title_matches(d["title"], search["keywords"]):
                continue
            if too_old(d.get("publication_date"), search.get("max_age_days")):
                continue
            j = Job(source="remotive", title=d["title"], company=d["company_name"], url=d["url"],
                    location=d.get("candidate_required_location", ""), remote=True,
                    description=strip_html(d.get("description", "")), posted_at=d.get("publication_date", ""),
                    salary=d.get("salary", ""), tags=d.get("tags", []), external_id=str(d["id"]))
            jobs[j.id] = j
    return list(jobs.values())


def remoteok(search: dict) -> list[Job]:
    r = get("https://remoteok.com/api")
    if r.status_code != 200:
        return []
    out = []
    for d in r.json()[1:]:  # first element is a legal notice
        title = d.get("position", "")
        if not title_matches(title, search["keywords"], " ".join(d.get("tags", []))):
            continue
        if too_old(d.get("date"), search.get("max_age_days")):
            continue
        sal = ""
        if d.get("salary_min"):
            sal = f"${d['salary_min']:,}-${d.get('salary_max', 0):,}"
        out.append(Job(source="remoteok", title=title, company=d.get("company", ""), url=d.get("url", ""),
                       apply_url=d.get("apply_url") or d.get("url", ""), location=d.get("location", "") or "Remote",
                       remote=True, description=strip_html(d.get("description", "")), posted_at=d.get("date", ""),
                       salary=sal, tags=d.get("tags", []), external_id=str(d.get("id"))))
    return out


def himalayas(search: dict) -> list[Job]:
    out: dict[str, Job] = {}
    for kw in search["keywords"]:
        r = get("https://himalayas.app/jobs/api/search", params={"q": kw, "sort": "recent"})
        if r.status_code != 200:
            continue
        for d in r.json().get("jobs", []):
            if not title_matches(d.get("title", ""), search["keywords"]):
                continue
            if too_old(d.get("pubDate"), search.get("max_age_days")):
                continue
            loc = ", ".join(d.get("locationRestrictions") or []) or "Worldwide"
            sal = ""
            if d.get("minSalary"):
                sal = f"{d.get('currency') or ''} {d['minSalary']}-{d.get('maxSalary') or ''}".strip()
            j = Job(source="himalayas", title=d["title"], company=d.get("companyName", ""),
                    url=d.get("applicationLink") or d.get("guid", ""), location=loc, remote=True,
                    description=strip_html(d.get("description", "")), posted_at=str(d.get("pubDate", "")),
                    salary=sal, tags=d.get("categories", []), external_id=d.get("guid", ""))
            out[j.id] = j
    return list(out.values())


def arbeitnow(search: dict) -> list[Job]:
    out = []
    for page in range(1, 4):
        r = get("https://www.arbeitnow.com/api/job-board-api", params={"page": page})
        if r.status_code != 200:
            break
        data = r.json().get("data", [])
        if not data:
            break
        for d in data:
            if search.get("remote_only", True) and not d.get("remote"):
                continue
            if not title_matches(d.get("title", ""), search["keywords"]):
                continue
            if too_old(d.get("created_at"), search.get("max_age_days")):
                continue
            out.append(Job(source="arbeitnow", title=d["title"], company=d.get("company_name", ""), url=d["url"],
                           location=d.get("location", ""), remote=bool(d.get("remote")),
                           description=strip_html(d.get("description", "")), posted_at=str(d.get("created_at", "")),
                           tags=d.get("tags", []), external_id=d.get("slug", "")))
    return out


def weworkremotely(search: dict) -> list[Job]:
    """We Work Remotely: design + all-other categories (moderated, paid listings)."""
    import html
    import re
    from bs4 import BeautifulSoup
    out: dict[str, Job] = {}
    for cat in ("remote-design-jobs", "all-other-remote-jobs"):
        r = get(f"https://weworkremotely.com/categories/{cat}.rss")
        if r.status_code != 200:
            continue
        for it in BeautifulSoup(r.text, "xml").find_all("item"):
            raw = html.unescape(it.title.get_text(strip=True))
            company, _, title = raw.partition(": ")
            if not title:
                company, title = "", raw
            if not title_matches(title, search["keywords"]):
                continue
            pub = it.pubDate.get_text(strip=True) if it.pubDate else ""
            if too_old(pub, search.get("max_age_days")):
                continue
            link = it.link.get_text(strip=True) if it.link else ""
            region = it.find("region")
            j = Job(source="weworkremotely", title=title, company=company, url=link, apply_url=link,
                    location=region.get_text(strip=True) if region else "Anywhere", remote=True,
                    description=strip_html(it.description.get_text() if it.description else ""),
                    posted_at=pub, external_id=re.sub(r"\W+", "-", link)[-80:])
            out[j.id] = j
    return list(out.values())


def jobicy(search: dict) -> list[Job]:
    out: dict[str, Job] = {}
    for params in ({"tag": "3d"}, {"industry": "design-multimedia"}, {"tag": "animation"}, {"tag": "unreal"}):
        r = get("https://jobicy.com/api/v2/remote-jobs", params={"count": 100, **params})
        if r.status_code != 200:
            continue
        for d in r.json().get("jobs", []):
            title = d.get("jobTitle", "")
            if not title_matches(title, search["keywords"]):
                continue
            if too_old(d.get("pubDate"), search.get("max_age_days")):
                continue
            sal = ""
            if d.get("annualSalaryMin"):
                sal = f"{d.get('salaryCurrency', '')} {d['annualSalaryMin']}-{d.get('annualSalaryMax', '')}"
            j = Job(source="jobicy", title=title, company=d.get("companyName", ""), url=d.get("url", ""),
                    location=d.get("jobGeo", "") or "Anywhere", remote=True,
                    description=strip_html(d.get("jobDescription", "")), posted_at=d.get("pubDate", ""),
                    salary=sal, external_id=str(d.get("id")))
            out[j.id] = j
    return list(out.values())


def wellfound(search: dict) -> list[Job]:
    """Wellfound (AngelList) public remote role pages: /role/r/<role>. Applying needs a Wellfound account."""
    import json
    import re
    out: dict[str, Job] = {}
    slugs = {re.sub(r"[^a-z0-9]+", "-", kw.lower()).strip("-") for kw in search["keywords"]}
    slugs |= {"3d-artist", "3d-animator", "motion-designer", "motion-graphics-designer", "vfx-artist",
              "technical-artist", "3d-designer", "3d-modeler", "animator", "visual-designer"}
    for slug in sorted(slugs):
        r = get(f"https://wellfound.com/role/r/{slug}")
        if r.status_code != 200:
            continue
        m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', r.text, re.S)
        if not m:
            continue
        ap = json.loads(m.group(1)).get("props", {}).get("pageProps", {}).get("apolloState", {}).get("data", {})
        company_of: dict[str, dict] = {}
        for k, v in ap.items():
            if k.startswith("StartupResult"):
                for ref in v.get("highlightedJobListings", []):
                    company_of[ref.get("__ref", "")] = v
        for k, v in ap.items():
            if not k.startswith("JobListingSearchResult") or not v.get("remote"):
                continue
            title = v.get("title", "")
            if not title_matches(title, search["keywords"]):
                continue
            co = company_of.get(k, {})
            locs = v.get("acceptedRemoteLocationNames") or []
            j = Job(source="wellfound", title=title, company=co.get("name", ""),
                    url=f"https://wellfound.com/jobs/{v['id']}-{v.get('slug', '')}",
                    location=", ".join(locs) if locs else "Anywhere", remote=True,
                    description=f"{co.get('highConcept', '')}. {v.get('primaryRoleTitle', '')}. {v.get('jobType', '')}",
                    salary=v.get("compensation", "") or "", external_id=str(v["id"]))
            out[j.id] = j
    return list(out.values())
