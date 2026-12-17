"""Company career pages hosted on Greenhouse, Lever and Ashby (public job-board APIs)."""
from __future__ import annotations

from jobpilot.models import Job
from jobpilot.sources.base import get, strip_html, title_matches, too_old, looks_remote


def _keep(title: str, location: str, search: dict, remote_flag: bool | None = None) -> bool:
    if not title_matches(title, search["keywords"]):
        return False
    if search.get("remote_only", True):
        if remote_flag is False:
            return False
        if remote_flag is None and not looks_remote(location, title):
            return False
    return True


def greenhouse(companies: list[str], search: dict) -> list[Job]:
    out = []
    for co in companies:
        r = get(f"https://boards-api.greenhouse.io/v1/boards/{co}/jobs", params={"content": "true"})
        if r.status_code != 200:
            continue
        for d in r.json().get("jobs", []):
            loc = (d.get("location") or {}).get("name", "")
            if not _keep(d["title"], loc, search):
                continue
            if too_old(d.get("updated_at"), search.get("max_age_days")):
                continue
            hosted = f"https://job-boards.greenhouse.io/embed/job_app?for={co}&token={d['id']}"  # standard form, even if the
            out.append(Job(source="greenhouse", title=d["title"], company=co, url=d["absolute_url"],  # company embeds it
                           apply_url=hosted,
                           location=loc, remote=looks_remote(loc, d["title"]),
                           description=strip_html(strip_html(d.get("content", ""))),  # content is double-escaped
                           posted_at=d.get("updated_at", ""), ats="greenhouse", external_id=str(d["id"])))
    return out


def lever(companies: list[str], search: dict) -> list[Job]:
    out = []
    for co in companies:
        r = get(f"https://api.lever.co/v0/postings/{co}", params={"mode": "json"})
        if r.status_code != 200:
            continue
        for d in r.json():
            cats = d.get("categories") or {}
            loc = cats.get("location", "") or ", ".join(cats.get("allLocations") or [])
            wp = d.get("workplaceType")  # 'remote' | 'hybrid' | 'onsite' | 'unspecified'
            remote_flag = True if wp == "remote" else (False if wp in ("onsite", "hybrid") else None)
            if not _keep(d["text"], loc, search, remote_flag):
                continue
            if too_old(d.get("createdAt"), search.get("max_age_days")):
                continue
            desc = d.get("descriptionPlain", "") + "\n" + "\n".join(
                f"{l.get('text')}:\n{strip_html(l.get('content', ''))}" for l in d.get("lists", []))
            out.append(Job(source="lever", title=d["text"], company=co, url=d["hostedUrl"],
                           apply_url=d.get("applyUrl") or d["hostedUrl"].rstrip("/") + "/apply",
                           location=loc, remote=remote_flag is True or looks_remote(loc),
                           description=desc.strip(), posted_at=str(d.get("createdAt", "")), ats="lever",
                           external_id=d["id"]))
    return out


def ashby(companies: list[str], search: dict) -> list[Job]:
    out = []
    for co in companies:
        r = get(f"https://api.ashbyhq.com/posting-api/job-board/{co}", params={"includeCompensation": "true"})
        if r.status_code != 200:
            continue
        for d in r.json().get("jobs", []):
            if not d.get("isListed", True):
                continue
            loc = d.get("location", "")
            remote_flag = True if d.get("isRemote") or d.get("workplaceType") == "Remote" else None
            if d.get("workplaceType") in ("OnSite", "Hybrid") and not d.get("isRemote"):
                remote_flag = False
            if not _keep(d["title"], loc, search, remote_flag):
                continue
            if too_old(d.get("publishedAt"), search.get("max_age_days")):
                continue
            comp = (d.get("compensation") or {}).get("compensationTierSummary", "")
            out.append(Job(source="ashby", title=d["title"], company=co, url=d["jobUrl"],
                           apply_url=d.get("applyUrl") or d["jobUrl"].rstrip("/") + "/application",
                           location=loc, remote=bool(remote_flag), description=d.get("descriptionPlain", ""),
                           posted_at=d.get("publishedAt", ""), salary=comp or "", ats="ashby", external_id=d["id"]))
    return out
