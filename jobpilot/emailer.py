"""Apply by email: when a job post says "send your CV to jobs@company.com", write a tailored email,
attach the tailored resume, and send it from your own Gmail.

Sending uses a Gmail *app password* that you create and save yourself (jobpilot email-setup);
JobPilot never sees or stores your normal Google password.
"""
from __future__ import annotations

import os
import re
import smtplib
import ssl
from datetime import datetime
from email.message import EmailMessage
from pathlib import Path
from typing import Optional

from jobpilot.config import HOME
from jobpilot.models import Job

EMAIL_RX = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}")
FREEMAIL = {"gmail.com", "yahoo.com", "yahoo.in", "outlook.com", "hotmail.com", "live.com", "rediffmail.com",
            "protonmail.com", "proton.me", "icloud.com", "aol.com", "gmx.com", "mail.com", "yandex.com", "zoho.com"}
NOT_FOR_CVS = re.compile(r"no-?reply|donotreply|privacy|abuse|support@|help@|press@|media@|legal@|billing@|sales@|"
                         r"unsubscribe|accommodat|example\.|\.(png|jpe?g|gif|svg|webp)$", re.I)
APPLY_HINT = re.compile(r"send|e-?mail|mail|share|apply|forward|cv|resume|résumé|portfolio|reach|contact|write to", re.I)
PASSWORD_FILE = HOME / ".smtp_app_password"


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


def _registrable(host: str) -> str:
    parts = host.lower().split(".")
    if len(parts) >= 3 and parts[-2] in ("co", "com", "org", "net", "ac", "gov") and len(parts[-1]) == 2:
        return ".".join(parts[-3:])
    return ".".join(parts[-2:])


def find_apply_email(job: Job) -> tuple[Optional[str], str]:
    """(address, problem). address is None when there is none or it looks unsafe; problem explains why."""
    text = job.description or ""
    found = []
    for m in EMAIL_RX.finditer(text):
        addr = m.group(0).strip(".").lower()
        if NOT_FOR_CVS.search(addr):
            continue
        ctx = text[max(0, m.start() - 160): m.start()]
        found.append((0 if APPLY_HINT.search(ctx) else 1, addr))
    if not found:
        return None, ""
    found.sort()
    addr = found[0][1]
    domain = addr.split("@", 1)[1]
    company = _norm(job.company)
    site_hosts = {_registrable(h) for h in re.findall(r"https?://([^/\s]+)", f"{job.url} {job.apply_url}")}
    dom_core = _norm(_registrable(domain).split(".")[0])
    if domain in FREEMAIL:
        return None, f"{addr} is a personal (free) mailbox, not a company address: possible scam, not emailed"
    matches_company = len(company) >= 3 and (company[:6] in dom_core or dom_core in company)
    if not matches_company and _registrable(domain) not in site_hosts:
        return None, f"{addr} doesn't match {job.company}: not emailed"
    return addr, ""


def compose(job: Job, profile: dict, body: str, to: str, resume_pdf: Optional[str]) -> EmailMessage:
    name = f"{profile.get('first_name', '')} {profile.get('last_name', '')}".strip()
    msg = EmailMessage()
    msg["From"] = f"{name} <{profile['email']}>"
    msg["To"] = to
    msg["Subject"] = f"Application: {job.title} – {name}"
    msg["Reply-To"] = profile["email"]
    sig = "\n".join(x for x in [
        profile.get("phone_country_code", "") + " " + profile.get("phone", ""),
        profile.get("portfolio_url", "") or profile.get("website", ""),
        profile.get("linkedin_url", "")] if x.strip() and x.strip() not in body)
    if sig:
        body = body.rstrip() + "\n" + sig
    msg.set_content(body)
    if resume_pdf and Path(resume_pdf).exists():
        msg.add_attachment(Path(resume_pdf).read_bytes(), maintype="application", subtype="pdf",
                           filename=Path(resume_pdf).name)
    return msg


def app_password() -> Optional[str]:
    if os.environ.get("JOBPILOT_SMTP_PASSWORD"):
        return os.environ["JOBPILOT_SMTP_PASSWORD"]
    if PASSWORD_FILE.exists():
        return PASSWORD_FILE.read_text().strip() or None
    return None


def save_app_password(pw: str) -> None:
    PASSWORD_FILE.write_text(pw.replace(" ", "").strip())
    os.chmod(PASSWORD_FILE, 0o600)


def send(msg: EmailMessage, cfg: dict) -> None:
    em = cfg.get("email", {}) or {}
    user = em.get("smtp_user") or cfg["profile"]["email"]
    pw = app_password()
    if not pw:
        raise RuntimeError("email sending isn't set up (run: jobpilot email-setup)")
    host, port = em.get("smtp_host", "smtp.gmail.com"), int(em.get("smtp_port", 465))
    with smtplib.SMTP_SSL(host, port, context=ssl.create_default_context(), timeout=30) as s:
        s.login(user, pw)
        s.send_message(msg)


def save_copy(msg: EmailMessage, job: Job, folder: str) -> Path:
    out = HOME / folder / f"{job.id}.eml"
    out.parent.mkdir(parents=True, exist_ok=True)
    msg["Date"] = msg["Date"] or datetime.now().strftime("%a, %d %b %Y %H:%M:%S +0530")
    out.write_bytes(bytes(msg))
    return out
