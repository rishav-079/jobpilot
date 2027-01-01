"""Spot company replies in your inbox, so an interview invitation is never missed.

Reads mail over Gmail IMAP in read-only mode: nothing is marked read, moved, sent or deleted.
Needs a Gmail *app password* per account (jobpilot inbox-setup you@gmail.com).
"""
from __future__ import annotations

import email
import email.policy
import imaplib
import os
import re
from datetime import date, timedelta
from email.utils import parseaddr, parsedate_to_datetime
from pathlib import Path

from jobpilot.config import HOME

RULES = [   # first match wins; checked on subject + sender + start of the message
    ("offer", r"offer letter|pleased to offer|job offer for"),
    ("rejected", r"unfortunately|not (be )?moving forward|other candidates|regret to|not (been )?selected|position has been filled"
                 r"|your update from .+"),
    ("interview", r"schedule (an|your|a)( first)? (interview|call)|interview (invitation|scheduled|slot)|invite you (to|for) (an|a)"
                  r"|was accepted|(book|pick|choose) a (time|slot)|calendly\.com|shortlisted for|your availab|next (round|step).{0,40}(interview|call|assessment)"
                  r"|assessment (link|test)|take-?home"),
    ("viewed", r"application was viewed"),
]
RULES = [(k, re.compile(rx, re.I)) for k, rx in RULES]
# Mass mail that copies recruiter wording. Job-board blasts and credit-card "applications" are not replies to you.
JUNK = re.compile(r"credit card|loan|insurance|shine\.com|gioconnect|upskill|skillmentor|newsletter|substack|jobalerts|digest@", re.I)


def classify(sender: str, subject: str, body: str = "") -> str | None:
    if JUNK.search(f"{sender} {subject}"):
        return None
    text = f"{subject}\n{body[:1500]}"
    return next((k for k, rx in RULES if rx.search(text)), None)


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


def match_job(rows, sender: str, subject: str, body: str = ""):
    """The application a mail belongs to: company named in the subject or sender, else in the message."""
    ranked = sorted((r for r in rows if len(_norm(r["company"])) >= 4 and _norm(r["company"]) != _norm(r["title"])),
                    key=lambda r: -len(_norm(r["company"])))
    for text in (_norm(f"{subject} {sender}"), _norm(body[:3000])):
        for r in ranked:
            if _norm(r["company"]) in text:
                return r
    return None


def _pw_file(account: str) -> Path:
    return HOME / f".imap_{_norm(account)}"


def save_password(account: str, pw: str) -> None:
    f = _pw_file(account)
    f.touch(mode=0o600)
    f.write_text(pw.replace(" ", "").strip())
    os.chmod(f, 0o600)


def accounts(cfg: dict) -> list[str]:
    return [a for a in (cfg.get("email", {}) or {}).get("inboxes") or [] if a]


def connected(account: str) -> bool:
    return _pw_file(account).exists()


def fetch(account: str, days: int = 21, limit: int = 300) -> list[dict]:
    out = []
    box = imaplib.IMAP4_SSL("imap.gmail.com", 993, timeout=40)
    try:
        box.login(account, _pw_file(account).read_text().strip())
        box.select("INBOX", readonly=True)
        since = (date.today() - timedelta(days=days)).strftime("%d-%b-%Y")
        q = '"(application OR interview OR applying OR applied OR shortlisted OR assessment OR \\"your update\\")"'
        _, data = box.search(None, "SINCE", since, "X-GM-RAW", q)
        for num in data[0].split()[-limit:]:
            _, parts = box.fetch(num, "(BODY.PEEK[]<0.60000>)")
            msg = email.message_from_bytes(parts[0][1], policy=email.policy.default)
            try:
                part = msg.get_body(preferencelist=("plain", "html"))
                body = re.sub(r"<[^>]+>", " ", part.get_content()) if part else ""
            except Exception:
                body = ""
            name, addr = parseaddr(str(msg.get("From", "")))
            try:
                when = parsedate_to_datetime(str(msg["Date"])).astimezone().isoformat(timespec="seconds")
            except Exception:
                when = ""
            out.append({"sender": f"{name} <{addr}>", "subject": str(msg.get("Subject", "")), "body": body, "date": when})
    finally:
        try:
            box.logout()
        except Exception:
            pass
    return out


def apply_mails(db, mails: list[dict]) -> list[dict]:
    """Record outcomes for matched applications. Returns replies that need you (interviews and offers)."""
    rows = db.conn.execute("SELECT * FROM jobs WHERE status='applied'").fetchall()
    need = []
    for m in sorted(mails, key=lambda m: m["date"]):
        kind = classify(m["sender"], m["subject"], m["body"])
        if not kind:
            continue
        job = match_job(rows, m["sender"], m["subject"], m["body"])
        if job:
            db.set_outcome(job["id"], kind, m["date"])
        if kind in ("interview", "offer"):
            need.append({"kind": kind, "company": job["company"] if job else m["sender"], "subject": m["subject"], "date": m["date"][:10]})
    return need
