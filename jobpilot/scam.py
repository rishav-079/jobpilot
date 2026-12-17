"""Red flags for fake job postings.

Based on the patterns ArtStation, FlexJobs, We Work Remotely and others warn
about: hiring moved to chat apps, asking the applicant to pay, personal email
addresses, "task" jobs and too-good-to-be-true pay. A job with any red flag is
dropped from search results and listed so you can see why.
"""
from __future__ import annotations

import re

from jobpilot.models import Job

FLAGS: list[tuple[str, str]] = [
    (r"\b(contact|message|reach|text|dm|ping|interview|apply|join|add|connect|chat)\b.{0,40}\b(telegram|whats\s?app|signal|wechat|wickr|kik)\b"
     r"|\b(telegram|whats\s?app|signal|wechat)\b.{0,25}(@\w|\+\d|\bnumber\b|\bgroup\b|\bid\b|\bhandle\b|\blink\b)",
     "hiring through a chat app"),
    (r"\b(registration|training|onboarding|processing|application|joining|security|certification|starter)[ -]?(fee|deposit|charge)s?\b",
     "asks you to pay a fee"),
    (r"\b(refundable|security) deposit\b|\bpay (for|us) (the )?(training|equipment|software|kit|laptop|course)\b",
     "asks you to pay for something"),
    (r"\b(send|deposit|cash) (a |the )?(check|cheque)\b|\bcashier'?s check\b|\breship(ping)?\b|\bpackage forwarding\b",
     "check/reshipping scheme"),
    (r"\b[\w.+-]+@(gmail|yahoo|hotmail|outlook|aol|proton(mail)?|icloud|ymail|rediffmail)\.(com|me|in)\b",
     "personal email address as contact"),
    (r"\b(like|rate|review) (videos|products|apps|hotels)\b|\boptimi[sz]e (apps|products)\b|\btasks? per day\b|\bdaily (payout|payment|salary)\b",
     "\"task\" job pattern"),
    (r"\bearn (up to )?[$₹€£]\s?\d[\d,]*\s?(per|a|/)\s?(day|hour)\b.{0,60}\bno experience\b|\bno experience (needed|required)\b.{0,80}\bearn\b",
     "easy-money promise"),
    (r"\b(crypto|usdt|bitcoin) (payment|salary|wallet)\b|\bpaid in (crypto|usdt|bitcoin)\b", "pay in crypto"),
    (r"\b(bank account|ssn|aadhaar|pan card|passport) (details|number|copy)\b.{0,40}\b(before|to apply|interview)\b",
     "asks for ID or bank details up front"),
]
_COMPILED = [(re.compile(p, re.I | re.S), why) for p, why in FLAGS]


def red_flags(job: Job) -> list[str]:
    text = f"{job.title}\n{job.company}\n{job.description}"
    return [why for rx, why in _COMPILED if rx.search(text)]


def lookalike_domain(url: str, company: str) -> bool:
    """Apply link on a domain that imitates the company with hyphens/extra words (e.g. epic-games-careers.com)."""
    m = re.match(r"https?://([^/]+)", url or "")
    if not m or not company:
        return False
    host = m.group(1).lower()
    name = re.sub(r"[^a-z0-9]", "", company.lower())
    if len(name) < 4 or name not in re.sub(r"[^a-z0-9]", "", host):
        return False
    return bool(re.search(r"-(careers?|jobs|hiring|recruit(ment|ing)?|hr)\b|(careers?|jobs|hiring|hr)-", host))
