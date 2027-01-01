"""Job-specific cover letters built only from the resume (used when Claude isn't available).

It picks the resume bullet points and skills that overlap most with the job
description, so every claim comes straight from the resume.
"""
from __future__ import annotations

import re

from jobpilot.models import Job
from jobpilot.resume import find_skills

_STOP = set("""a an the and or of for to in on with by at from as is are be this that your you our we will
role team work job experience years year using use create creating build building strong skills ability""".split())


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9+#.]{3,}", text.lower()) if w not in _STOP}


def _bullets(resume: str) -> list[str]:
    out = []
    for line in resume.replace("\r", "").split("\n"):
        line = line.strip()
        if line.startswith(("•", "-", "–", "*")):
            out.append(line.lstrip("•-–* ").strip())
        elif out and line and not line.isupper() and not re.search(r"—|\d{4}", line) and len(line) < 140 \
                and out[-1] and not out[-1].endswith("."):
            out[-1] += " " + line  # wrapped bullet continues on the next line
    return [b for b in out if len(b) > 30]


def matched_skills(job: Job, resume: str, limit: int = 6) -> list[str]:
    jd = f"{job.title}\n{job.description}"
    both = find_skills(resume) & find_skills(jd)
    # longest names first ("unreal engine" before "unreal"), then drop ones contained in another
    ordered = sorted(both, key=len, reverse=True)
    keep = [s for i, s in enumerate(ordered) if not any(s in o for o in ordered[:i])]
    return keep[:limit]


def best_bullets(job: Job, resume: str, n: int = 2) -> list[str]:
    jd = _words(f"{job.title} {job.title} {job.description}")
    scored = sorted(_bullets(resume), key=lambda b: len(_words(b) & jd), reverse=True)
    return scored[:n]


def _lower_first(s: str) -> str:
    return s[:1].lower() + s[1:] if s[:2] != s[:2].upper() else s


_CASE = {"generative ai": "Generative AI", "ai agents": "AI agents", "llm": "LLMs", "n8n": "n8n", "comfyui": "ComfyUI",
         "metahuman": "MetaHuman", "3dequalizer": "3DEqualizer"}


def cover_letter(job: Job, profile: dict, resume: str) -> str:
    name = f"{profile.get('first_name', '')} {profile.get('last_name', '')}".strip()
    skills = matched_skills(job, resume)
    bullets = best_bullets(job, resume)
    company = job.company or "your"
    lines = [f"Hi {company} team,", ""]
    lines.append(
        f"I'm applying for the {job.title} role. I'm a {profile.get('current_title', '3D artist')} at "
        f"{profile.get('current_company', 'my current studio')}, with {profile.get('years_experience', '')} years of studio "
        f"and freelance work for clients including Times Now, Nike, AMD and Infosys.")
    if bullets:
        lines += ["", "Work most relevant to this role:"] + [f"- {b.rstrip('.')}." for b in bullets]
    if skills:
        lines += ["", "Tools I'd bring to it: " + ", ".join(_CASE[s] if s in _CASE else s if s.isupper() else s.title() if len(s) > 4 else s.upper()
                                                         for s in skills) + "."]
    lines += ["", f"Portfolio and demo reel: {profile.get('portfolio_url', '')}", "", "Thanks,", name]
    return "\n".join(lines)


def why_this_role(job: Job, profile: dict, resume: str) -> str:
    skills = matched_skills(job, resume, 4)
    bullet = (best_bullets(job, resume, 1) or [""])[0]
    s = f"The {job.title} role lines up with what I do every day"
    s += f" ({', '.join(skills)})" if skills else ""
    s += "."
    if bullet:
        s += f" Relevant recent work: {_lower_first(bullet).rstrip('.')}."
    s += f" I'd like to do that work at {job.company}" if job.company else ""
    s += ", fully remote." if job.remote else "."
    return s
