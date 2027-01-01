from __future__ import annotations

import html
import re
import time
from datetime import datetime, timezone, timedelta
from typing import Iterable

import requests

UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")

_session = requests.Session()
_session.headers.update({"User-Agent": UA, "Accept-Language": "en-US,en;q=0.9"})


def get(url: str, params: dict | None = None, timeout: int = 25, tries: int = 3, **kw) -> requests.Response:
    for attempt in range(tries):
        try:
            r = _session.get(url, params=params, timeout=timeout, **kw)
            if r.status_code == 429 and attempt < tries - 1:
                time.sleep(5 * (attempt + 1))
                continue
            return r
        except requests.RequestException:
            if attempt == tries - 1:
                raise
            time.sleep(2)
    return r


def strip_html(s: str) -> str:
    if not s:
        return ""
    s = re.sub(r"(?i)<br\s*/?>|</?p(?:\s[^>]*)?>|</li>|</h\d>", "\n", s)
    s = re.sub(r"<[^>]+>", " ", s)
    s = html.unescape(s)
    s = re.sub(r"[ \t\xa0]+", " ", s)
    s = re.sub(r"\n\s*\n+", "\n\n", s)
    return s.strip()


def title_matches(title: str, keywords: Iterable[str], extra: str = "") -> bool:
    """True if every word of at least one keyword phrase appears in the title (or extra text)."""
    hay = f"{title} {extra}".lower()
    for kw in keywords:
        words = [w for w in re.split(r"\W+", kw.lower()) if w]
        if words and all(re.search(rf"\b{re.escape(w)}" + (r"\b" if len(w) <= 3 else ""), hay) for w in words):
            return True
    return False


def queries(search: dict) -> list[str]:
    """Phrases to type into search boxes. The daily run uses a rotating slice so no site gets hundreds of requests."""
    return search.get("queries") or search.get("keywords") or []


def is_excluded(title: str, exclude: Iterable[str]) -> bool:
    t = title.lower()
    return any(x.lower() in t for x in exclude or [])


def parse_date(value) -> datetime | None:
    if value in (None, ""):
        return None
    try:
        if isinstance(value, (int, float)) or str(value).isdigit():
            v = float(value)
            if v > 1e12:
                v /= 1000
            return datetime.fromtimestamp(v, tz=timezone.utc)
        s = str(value).strip()
        if re.match(r"[A-Z][a-z]{2}, ", s):   # RSS feeds: "Mon, 28 Dec 2026 10:00:00 +0000"
            from email.utils import parsedate_to_datetime
            d = parsedate_to_datetime(s)
        else:
            d = datetime.fromisoformat(s.replace("Z", "+00:00"))
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except (ValueError, OSError, TypeError, OverflowError):
        return None


def too_old(value, max_age_days: int | None) -> bool:
    if not max_age_days:
        return False
    d = parse_date(value)
    if not d:
        return False
    return d < datetime.now(timezone.utc) - timedelta(days=max_age_days)


REMOTE_RE = re.compile(r"\b(remote|work from home|wfh|anywhere|distributed)\b", re.I)


def looks_remote(*texts: str) -> bool:
    return any(REMOTE_RE.search(t or "") for t in texts)


def location_ok(location: str, eligible) -> bool:
    """True if a remote job's location is one you can work from (or unrestricted)."""
    if not eligible:
        return True
    loc = (location or "").strip().lower()
    if not loc or loc in ("remote", "anywhere", "worldwide", "global"):
        return True
    return any(re.search(rf"\b{re.escape(e.lower())}\b", loc) for e in eligible)
