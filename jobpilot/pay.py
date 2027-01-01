"""Read pay out of a job post and turn it into one number: lakhs of rupees per year (LPA)."""
from __future__ import annotations

import re
from typing import Optional

USD_INR = 92.0   # default; set search.usd_inr in config.yaml
_CUR = r"(?P<cur>₹|\brs\.?|\binr|us\$|\$|\busd|€|\beur|£|\bgbp)"
_NUM = r"(\d[\d,]*(?:\.\d+)?)\s*(k|lakhs?|lacs?|lpa|l|cr(?:ores?)?)?\b"
_NOT_BIG = r"(?!\s*(?:m|mn|mm|million|b|bn|billion)\b)"
RANGE = re.compile(rf"{_CUR}\s*{_NUM}{_NOT_BIG}(?:\s*(?:-|–|—|to)\s*(?:₹|rs\.?|inr|us\$|\$|usd|€|eur|£|gbp)?\s*{_NUM}{_NOT_BIG})?(?P<tail>.{{0,28}})", re.I | re.S)
LPA = re.compile(r"(\d+(?:\.\d+)?)\s*(?:(?:-|–|—|to)\s*(\d+(?:\.\d+)?))?\s*(?:lpa\b|lakhs?\b|lacs?\b)", re.I)
PAY_WORDS = re.compile(r"salary|compensation|\bpay\b|\bctc\b|stipend|remuneration|\brate\b|base range|budget|offer", re.I)
PERIODS = [(r"hour|\bhr\b|/\s*h\b", 2080), (r"\bday\b|daily", 240), (r"week", 52), (r"month|\bmo\b|\bpm\b|p\.m", 12),
           (r"year|annum|annual|\byr\b|\bpa\b|p\.a", 1)]


def _val(num: str, unit: str | None) -> float:
    v, u = float(num.replace(",", "")), (unit or "").lower()
    if u == "k":
        return v * 1_000
    if u.startswith("cr"):
        return v * 10_000_000
    if u.startswith("l"):
        return v * 100_000
    return v


def to_lpa(text: str, usd_inr: float = USD_INR, trusted: bool = True) -> Optional[tuple[float, float]]:
    """(low, high) in LPA, or None. trusted=False (a whole job description) needs a pay word or a period nearby."""
    text = text or ""
    fx = {"₹": 1, "rs": 1, "rs.": 1, "inr": 1, "$": usd_inr, "us$": usd_inr, "usd": usd_inr,
          "€": usd_inr * 1.08, "eur": usd_inr * 1.08, "£": usd_inr * 1.27, "gbp": usd_inr * 1.27}
    for m in RANGE.finditer(text):
        rate = fx.get(m["cur"].lower(), 1)
        u1, u2 = m.group(3), m.group(5)
        lo = _val(m.group(2), u1 or (u2 if m.group(4) else None))
        hi = _val(m.group(4), u2 or u1) if m.group(4) else lo
        if hi < lo:
            continue
        per = next((n for rx, n in PERIODS if re.search(rx, m["tail"], re.I)), None)
        if not trusted and not per and not PAY_WORDS.search(text[max(0, m.start() - 80): m.start()]):
            continue
        if per is None:
            if rate == 1:
                per = 1 if hi >= 200_000 else (12 if hi >= 8_000 else None)
            else:
                per = 1 if hi >= 12_000 else (2080 if 5 <= hi <= 250 else None)
        if per is None:
            continue
        a, b = lo * per * rate / 100_000, hi * per * rate / 100_000
        if 0.5 <= b <= 1500:
            return round(a, 1), round(b, 1)
    for m in LPA.finditer(text):
        a = float(m.group(1)); b = float(m.group(2) or a)
        if a <= b and 0.5 <= b <= 300 and (trusted or re.search(r"lpa", m.group(0), re.I)
                                           or PAY_WORDS.search(text[max(0, m.start() - 80): m.start()])):
            return a, b
    return None


def job_pay(job, usd_inr: float = USD_INR) -> Optional[tuple[float, float]]:
    return to_lpa(job.salary, usd_inr) or to_lpa(job.description, usd_inr, trusted=False)
