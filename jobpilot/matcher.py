"""Fast local relevance score (0-100) of a job against the resume. No API calls."""
from __future__ import annotations

import re

from jobpilot.models import Job
from jobpilot.resume import find_skills
from jobpilot.sources.base import title_matches, is_excluded


def score_job(job: Job, resume_skills: set[str], search: dict) -> float:
    if is_excluded(job.title, search.get("exclude_title_keywords")):
        return 0.0
    blob = f"{job.description} {' '.join(job.tags)}"
    if any(x.lower() in blob.lower() for x in search.get("exclude_description_keywords") or []):
        return 0.0
    score = 0.0
    if title_matches(job.title, search.get("keywords", [])):
        score += 40
    job_skills = find_skills(f"{job.title} {blob}", search.get("skills"))
    if job_skills:
        overlap = len(job_skills & resume_skills) / len(job_skills)
        score += 45 * overlap
    else:
        score += 20  # no description to judge from: stay neutral
    if job.remote:
        score += 10
    for kw in search.get("bonus_keywords") or []:
        if re.search(rf"\b{re.escape(kw.lower())}\b", f"{job.title} {blob}".lower()):
            score += 5
    return round(min(score, 100.0), 1)
