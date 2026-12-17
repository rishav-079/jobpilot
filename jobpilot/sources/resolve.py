"""Find a job-board listing's original posting on the company's own Greenhouse / Lever / Ashby page.

Boards like Himalayas and We Work Remotely hide the company link behind an account;
looking the job up directly on the company's applicant system avoids that.
"""
from __future__ import annotations

import re
from difflib import SequenceMatcher

from jobpilot.sources.base import get


def _slugs(company: str) -> list[str]:
    base = re.sub(r"\b(inc|llc|ltd|gmbh|limited|corp|co|the|studios?|games|technologies|labs?)\b\.?", "", company.lower())
    words = re.findall(r"[a-z0-9]+", base)
    full = re.findall(r"[a-z0-9]+", company.lower())
    out = []
    for w in (words, full):
        if w:
            out += ["".join(w), "-".join(w)]
    if words:
        out.append(words[0])
    return list(dict.fromkeys(s for s in out if len(s) >= 3))


def _sim(a: str, b: str) -> float:
    norm = lambda s: re.sub(r"[^a-z0-9 ]", " ", s.lower())
    return SequenceMatcher(None, norm(a), norm(b)).ratio()


def find_original(company: str, title: str) -> str | None:
    best, best_s = None, 0.0
    for slug in _slugs(company):
        try:
            r = get(f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs")
            if r.status_code == 200:
                for j in r.json().get("jobs", []):
                    s = _sim(title, j["title"])
                    if s > best_s:
                        best_s = s
                        best = f"https://job-boards.greenhouse.io/embed/job_app?for={slug}&token={j['id']}"
            r = get(f"https://api.lever.co/v0/postings/{slug}?mode=json")
            if r.status_code == 200 and isinstance(r.json(), list):
                for j in r.json():
                    s = _sim(title, j.get("text", ""))
                    if s > best_s:
                        best_s, best = s, j.get("applyUrl") or (j.get("hostedUrl", "") + "/apply")
            r = get(f"https://api.ashbyhq.com/posting-api/job-board/{slug}")
            if r.status_code == 200:
                for j in r.json().get("jobs", []):
                    s = _sim(title, j.get("title", ""))
                    if s > best_s:
                        best_s, best = s, (j.get("jobUrl", "") + "/application")
        except Exception:
            continue
        if best_s >= 0.85:
            break
    return best if best_s >= 0.8 else None
