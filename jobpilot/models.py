from __future__ import annotations

import hashlib
from dataclasses import dataclass, field, asdict
from typing import Optional


def detect_ats(url: str) -> str:
    u = (url or "").lower()
    if "greenhouse.io" in u or "gh_jid=" in u:
        return "greenhouse"
    if "lever.co" in u:
        return "lever"
    if "ashbyhq.com" in u:
        return "ashby"
    if "linkedin.com" in u:
        return "linkedin"
    if "naukri.com" in u:
        return "naukri"
    if "workable.com" in u:
        return "workable"
    if "smartrecruiters.com" in u:
        return "smartrecruiters"
    if "myworkdayjobs.com" in u or "workday" in u:
        return "workday"
    return "generic"


@dataclass
class Job:
    source: str
    title: str
    company: str
    url: str
    apply_url: str = ""
    location: str = ""
    remote: bool = False
    description: str = ""
    posted_at: str = ""
    salary: str = ""
    tags: list[str] = field(default_factory=list)
    ats: str = ""
    external_id: str = ""
    # filled in later
    id: str = ""
    score: float = 0.0
    ai_score: Optional[int] = None
    ai_reason: str = ""
    status: str = "new"

    def __post_init__(self):
        if not self.apply_url:
            self.apply_url = self.url
        if not self.ats:
            self.ats = detect_ats(self.apply_url)
        if not self.id:
            key = f"{self.source}|{self.external_id or self.url}"
            self.id = hashlib.sha1(key.encode()).hexdigest()[:12]

    def dedupe_key(self) -> str:
        norm = lambda s: "".join(ch for ch in (s or "").lower() if ch.isalnum())
        return f"{norm(self.company)}|{norm(self.title)}"

    def to_dict(self) -> dict:
        return asdict(self)
