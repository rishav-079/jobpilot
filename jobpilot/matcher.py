"""Fast local relevance score (0-100) of a job against the resume. No API calls."""
from __future__ import annotations

import re
from datetime import datetime, timezone

from jobpilot.models import Job
from jobpilot.pay import USD_INR, job_pay
from jobpilot.resume import find_skills
from jobpilot.sources.base import title_matches, is_excluded, parse_date

ABROAD = (r"(?:the )?(?:u\.?s\.?a?\b\.?|united states|america|canada|u\.?k\b\.?|united kingdom|europe|e\.?u\b\.?|germany|france|"
          r"australia|latin america|latam|brazil|north america)")
LOCKED = re.compile(rf"(?:must|need to|required to|should) (?:be |currently )?(?:based|located|living|reside|live|residing)\s*(?:in|within) {ABROAD}"
                    rf"|(?:only|open to) (?:candidates|applicants|residents)[^.]{{0,30}}\b(?:in|from|of) {ABROAD}"
                    rf"|authori[sz]ed to work in {ABROAD}|{ABROAD}[- ](?:only|based (?:candidates|applicants))"
                    r"|(?:no|not|unable to|cannot|can't|don't|do not)[^.]{0,30}(?:visa sponsorship|sponsor)", re.I)
OPEN_LOC = re.compile(r"india|worldwide|anywhere|global|asia|apac|^\W*remote\W*$|^\W*$", re.I)
YEARS = re.compile(r"(\d{1,2})\s*(?:\+|plus)?\s*(?:(?:-|–|—|to)\s*(\d{1,2}))?\s*\+?\s*(?:years?|yrs?)\b(?=[^.\n]{0,60}(?:experience|exp\b))"
                   r"|experience\s*:?\s*(\d{1,2})\s*(?:\+|(?:-|–|—|to)\s*\d{1,2})?\s*\+?\s*(?:years?|yrs?)"
                   # "Minimum 3+ years creating composites": the word "experience" isn't always there
                   r"|\b(?:minimum|min\.?|at least)\s+(?:of\s+)?(\d{1,2})\s*\+?\s*(?:years?|yrs?)\b(?!\s*(?:old|of age|degree|diploma|college))", re.I)

# The company talking about itself ("With over 15 years of experience, Acme is...", "we bring 20 years"), not about you
COMPANY_AGE = re.compile(r"\b[Ww]ith\s+(?:(?:over|more than|nearly|almost)\s+)?\d{1,2}\s*\+?\s*years?\b[^.\n,]{0,50},\s*(?:we\b|our\b|[A-Z][\w&.'-]*(?:\s+[\w&.'-]+){0,5}?\s+(?:is|are|has|have|offers?|provides?|delivers?|helps?)\b)"
                         r"|\b(?:[Ww]e|[Oo]ur (?:team|company|agency|studio|founders?))\s+(?:have|has|brings?)\b[^.\n]{0,25}?\d{1,2}\s*\+?\s*years?\b[^.\n]{0,30}")


def years_required(text: str) -> int | None:
    text = COMPANY_AGE.sub(" ", text or "")
    # One post, several levels ("Junior: 1 to 2 years. Senior: 4 to 5 years."): the lowest level is the one to apply for.
    levels = [ln for ln in (text or "").splitlines() if re.search(r"\b(junior|senior|mid.?level|position \d|role \d)\b", ln, re.I) and YEARS.search(ln)]
    if len(levels) > 1 and any(re.search(r"junior", ln, re.I) for ln in levels):
        text = next(ln for ln in levels if re.search(r"junior", ln, re.I))
    vals = [int(m.group(1) or m.group(3) or m.group(4)) for m in YEARS.finditer(text or "")]
    vals = [v for v in vals if v <= 20]
    return max(vals) if vals else None


def explain(job: Job, resume_skills: set[str], search: dict, years: float = 1.5) -> tuple[float, list[str]]:
    """(score, plain-language reasons). Fit to your skills first, then pay, freshness and whether they can hire you."""
    if is_excluded(job.title, search.get("exclude_title_keywords")):
        return 0.0, ["seniority you ruled out"]
    blob = f"{job.description} {' '.join(job.tags)}"
    if any(x.lower() in blob.lower() for x in search.get("exclude_description_keywords") or []):
        return 0.0, ["contains a word you ruled out"]
    why: list[str] = []
    base = 40.0 if title_matches(job.title, search.get("keywords", [])) else 0.0
    job_skills = find_skills(f"{job.title} {blob}", search.get("skills"))
    if job_skills:
        both = job_skills & resume_skills
        base += 45 * len(both) / len(job_skills)
        if both:
            why.append("your skills: " + ", ".join(sorted(both)[:4]))
    else:
        base += 20  # no description to judge from: stay neutral
    if job.remote:
        base += 10
    bonus = sum(5 for kw in search.get("bonus_keywords") or []
                if re.search(rf"\b{re.escape(kw.lower())}\b", f"{job.title} {blob}".lower()))
    score = 0.8 * min(base + bonus, 100)

    pay = job_pay(job, float(search.get("usd_inr") or USD_INR))
    target, floor = float(search.get("target_lpa") or 0), float(search.get("min_lpa") or 0)
    if pay:
        label = f"₹{pay[0]:g}–{pay[1]:g} LPA" if pay[0] != pay[1] else f"₹{pay[1]:g} LPA"
        if re.search(r"/\s*(hr|hour)|per hour|hourly", f"{job.title} {job.salary} {job.description}", re.I):
            label += " if you worked full-time hours"
        if target and pay[1] >= target:
            score += 14; why.append(f"pays {label}, reaches your target")
        elif floor and pay[1] < floor:
            score -= 25; why.append(f"low pay: {label}")
        else:
            score += 5; why.append(f"pays {label}")
    d = parse_date(job.posted_at)
    if d:
        age = (datetime.now(timezone.utc) - d).days
        if age <= 3:
            score += 8; why.append("posted in the last 3 days")
        elif age <= 7:
            score += 4
        elif age > 21:
            score -= 10; why.append(f"posted {age} days ago")
    need = years_required(blob)
    if need is not None and need > years + 1:
        score -= 12 if need <= years + 2 else 28
        why.append(f"asks for {need}+ years")
    if (job.location and not OPEN_LOC.search(job.location)) or LOCKED.search(blob):
        score -= 28; why.append("probably can't hire from India")
    if re.search(r"immediate(ly)? join|join(ing)? immediately", f"{job.title} {blob}", re.I):
        score -= 5; why.append("wants immediate joiners")
    elif re.search(r"urgent(ly)? hiring|hiring urgently|actively hiring|start asap", blob, re.I):
        score += 4; why.append("hiring urgently")
    return round(max(0.0, min(score, 100.0)), 1), why


def score_job(job: Job, resume_skills: set[str], search: dict, years: float = 1.5) -> float:
    return explain(job, resume_skills, search, years)[0]
