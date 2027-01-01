"""Generic application-form filler.

Finds every visible field inside a container, works out the question each one asks
(from its label / legend / aria text), answers it from your profile, your custom
answers, rules, or (optionally) Claude, and fills it in. Anything it can't answer
truthfully is reported back as unresolved instead of guessed.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path
from typing import Callable, Optional

from playwright.sync_api import Page, Locator

from jobpilot.models import Job

COLLECT_JS = r"""
(root) => {
  window.__jpN = window.__jpN || 0;
  const doc = root.ownerDocument;
  const clean = s => (s || '').replace(/\s+/g, ' ').trim();
  const txt = el => el ? clean(el.innerText || el.textContent) : '';
  const vis = el => {
    const r = el.getBoundingClientRect(); const st = getComputedStyle(el);
    return (r.width > 0 || r.height > 0) && st.visibility !== 'hidden' && st.display !== 'none';
  };
  const tag = el => { if (!el.dataset.jp) el.dataset.jp = String(++window.__jpN); return el.dataset.jp; };
  const ownLabel = el => {
    if (el.id) {
      const l = doc.querySelector(`label[for="${CSS.escape(el.id)}"]`);
      if (l && txt(l)) return txt(l);
    }
    const lb = el.getAttribute('aria-labelledby');
    if (lb) { const t = clean(lb.split(/\s+/).map(i => txt(doc.getElementById(i))).join(' ')); if (t) return t; }
    if (el.getAttribute('aria-label')) return clean(el.getAttribute('aria-label'));
    const wrap = el.closest('label'); if (wrap && txt(wrap)) return txt(wrap);
    return '';
  };
  const contextLabel = el => {
    const fs = el.closest('fieldset');
    if (fs) { const lg = fs.querySelector('legend'); if (lg && txt(lg)) return txt(lg); }
    // climb only while the container holds no *other* field, so we never borrow a neighbour's label
    const others = p => [...p.querySelectorAll('input:not([type=hidden]), select, textarea')]
      .filter(x => x !== el && !(el.name && x.name === el.name)).length;
    let p = el.parentElement;
    for (let i = 0; i < 6 && p && p !== root.parentElement; i++, p = p.parentElement) {
      if (others(p) > 0) break;
      const l = p.querySelector('label, legend, [class*="label"], [class*="question"], h3, h4, span[class*="title"]');
      if (l && !l.contains(el) && txt(l)) return txt(l);
    }
    return '';
  };
  // Some forms (e.g. Ashby) mark required fields only with a CSS class or a ::after "*" on the label.
  const styledRequired = el => {
    let p = el;
    for (let i = 0; i < 5 && p && p !== root; i++, p = p.parentElement) {
      const lab = p.querySelector(':scope > label, :scope > div > label, :scope > legend');
      if (lab) {
        if (/required/i.test(lab.className)) return true;
        for (const pseudo of ['::after', '::before']) {
          const c = getComputedStyle(lab, pseudo).content || '';
          if (/[*✱]/.test(c)) return true;
        }
        return false;
      }
    }
    return false;
  };
  const isRequired = (el, label) => el.required || el.getAttribute('aria-required') === 'true' ||
      /[*✱]\s*$|[*✱]|\(required\)/i.test(label) || styledRequired(el);
  const out = []; const groups = {};
  for (const el of root.querySelectorAll('input, textarea, select')) {
    const type = (el.getAttribute('type') || el.tagName).toLowerCase();
    if (['hidden', 'submit', 'button', 'image', 'reset', 'search'].includes(type)) continue;
    if (el.disabled || el.readOnly) continue;
    if (type !== 'file' && type !== 'radio' && type !== 'checkbox' && !vis(el)) continue;
    if (type !== 'file' && type !== 'radio' && type !== 'checkbox' &&
        (el.getAttribute('aria-hidden') === 'true' || el.tabIndex < 0)) continue;
    if (type === 'file' && !vis(el) && !vis(el.parentElement || el)) { /* hidden file inputs are still settable */ }
    if (type === 'radio' || type === 'checkbox') {
      const name = el.name || el.id;
      // LinkedIn (2026) puts the *question* in each option's aria-label and the visible "Yes"/"No" in a
      // sibling element, so read the option's own row text when the accessible name is the question.
      const rowText = () => {
        let p = el.parentElement;
        for (let i = 0; i < 4 && p; i++, p = p.parentElement) {
          if (p.querySelectorAll('input[type=radio], input[type=checkbox]').length > 1) break;
          const t = txt(p); if (t && t.length < 80) return t;
        }
        return '';
      };
      const aria = clean(el.getAttribute('aria-label'));
      let optLabel = ownLabel(el);
      if (!optLabel || (aria && optLabel === aria)) optLabel = rowText() || optLabel || el.value;
      const g = groups[type + ':' + name] = groups[type + ':' + name] || {
        kind: type === 'radio' ? 'radio' : 'checkgroup', name,
        label: contextLabel(el) || (aria !== optLabel ? aria : '') || optLabel,
        options: [], required: false, value: '' };
      g.options.push({ label: optLabel, value: el.value, key: tag(el), checked: el.checked, row: rowText() });
      g.required = g.required || isRequired(el, g.label);
      if (el.checked) g.value = optLabel;
      continue;
    }
    let label = ownLabel(el) || contextLabel(el) || el.getAttribute('placeholder') || el.name || '';
    let kind = type;
    if (el.tagName === 'TEXTAREA') kind = 'textarea';
    if (el.tagName === 'SELECT') kind = 'select';
    if (el.getAttribute('role') === 'combobox' && el.tagName === 'INPUT') kind = 'combobox';
    if (el.isContentEditable) kind = 'textarea';
    const f = { key: tag(el), kind, name: el.name || el.id || '', label, required: isRequired(el, label),
                value: el.tagName === 'SELECT' ? txt(el.selectedOptions[0]) : (el.value || ''),
                accept: el.getAttribute('accept') || '', options: [] };
    if (kind === 'select') f.options = [...el.options].map(o => ({ label: txt(o), value: o.value, key: '' }))
                                       .filter(o => o.value !== '' && !/^select|^choose|^--/i.test(o.label));
    if (kind === 'select' && (el.selectedIndex <= 0 || /^select|^choose|^--/i.test(f.value))) f.value = '';
    out.push(f);
  }
  for (const g of Object.values(groups)) {
    // Some forms give every option the question as its hidden label: then the visible text tells them apart.
    if (g.options.length > 1 && new Set(g.options.map(o => o.label)).size === 1 &&
        g.options.every(o => o.row) && new Set(g.options.map(o => o.row)).size === g.options.length) {
      for (const o of g.options) o.label = o.row;
      g.value = (g.options.find(o => o.checked) || { label: '' }).label;
    }
    if (g.kind === 'checkgroup' && g.options.length === 1) {
      g.kind = 'checkbox'; g.key = g.options[0].key;
      g.label = g.options[0].label || g.label; g.value = g.options[0].checked ? 'checked' : '';
      const cb = root.querySelector(`[data-jp="${g.key}"]`);
      g.required = !!cb && (cb.required || cb.getAttribute('aria-required') === 'true' || /\*\s*$/.test(g.label));
    } else { g.key = g.options[0].key; }
    out.push(g);
  }
  return out;
}
"""


@dataclass
class Field:
    key: str
    kind: str
    label: str
    name: str = ""
    required: bool = False
    value: str = ""
    accept: str = ""
    options: list[dict] = field(default_factory=list)

    @property
    def option_labels(self) -> list[str]:
        return [o["label"] for o in self.options if o.get("label")]


@dataclass
class FillReport:
    filled: list[tuple[str, str]] = field(default_factory=list)
    must_check: list[str] = field(default_factory=list)   # remembered answers that your profile can't confirm
    unresolved: list[str] = field(default_factory=list)
    unresolved_required: list[str] = field(default_factory=list)


def _yn(v) -> str:
    if isinstance(v, str):
        return v
    return "Yes" if v else "No"


class Answerer:
    """Maps a question to an answer using config, rules, then AI."""

    def __init__(self, cfg: dict, ai=None, job: Optional[Job] = None,
                 cover_letter: Callable[[], Optional[str]] = lambda: None):
        self.cfg = cfg
        self.p = cfg.get("profile", {})
        self.ai = ai
        self.job = job
        self.cover_letter = cover_letter
        # answers you gave for one job only come first and are never used for another job
        only_here = (cfg.get("job_answers") or {}).get(job.id) if job else None
        self.custom = {**(only_here or {}), **(cfg.get("answers") or {})}

    def _get(self, key, default=""):
        v = self.p.get(key)
        return default if v in (None, "") else v

    FOREIGN_RX = (r"\b(united states|u\.?s\.?a?\.?|america|canada|united kingdom|u\.?k\.?|britain|england|"
                  r"europe(an)?|e\.?u\.?|eea|germany|france|italy|spain|netherlands|ireland|australia|singapore|uae)\b")

    ABROAD_RX = FOREIGN_RX[:-3] + (r"|united arab emirates|dubai|abu dhabi|qatar|doha|saudi|riyadh|oman|muscat|kuwait|bahrain|malaysia|"
                                   r"indonesia|philippines|vietnam|japan|china|hong kong|nepal|bangladesh|sri lanka|pakistan|"
                                   r"africa|nigeria|kenya|new zealand|poland|brazil|mexico)\b")
    INDIAN_PLACES_RX = (r"\b(mumbai|navi mumbai|thane|pune|nagpur|nashik|bengaluru|bangalore|mysuru|mysore|mangalore|hyderabad|secunderabad|"
                        r"chennai|coimbatore|madurai|kochi|cochin|thrissur|kozhikode|trivandrum|thiruvananthapuram|delhi|ncr|noida|"
                        r"gurgaon|gurugram|faridabad|ghaziabad|chandigarh|mohali|zirakpur|panchkula|ludhiana|jalandhar|amritsar|jaipur|"
                        r"jodhpur|udaipur|kota|ahmedabad|surat|vadodara|baroda|rajkot|gandhinagar|indore|bhopal|raipur|lucknow|kanpur|"
                        r"varanasi|agra|dehradun|patna|ranchi|kolkata|howrah|bhubaneswar|guwahati|visakhapatnam|vijayawada|goa|"
                        r"maharashtra|karnataka|telangana|tamil nadu|kerala|haryana|punjab|rajasthan|gujarat|madhya pradesh|"
                        r"uttar pradesh|uttarakhand|bihar|jharkhand|west bengal|odisha|assam|andhra pradesh|chhattisgarh)\b")

    def _foreign_job(self, question: str = "") -> bool:
        """Job or question about a country other than yours: work-permit questions are left for you."""
        if re.search(self.FOREIGN_RX, question):
            return True
        if not self.job:
            return False
        loc = f"{self.job.location} {self.job.title}".lower()
        home = str(self.p.get("country", "India")).lower()
        if home in loc:
            return False
        where = (self.job.location or "").lower()
        if home == "india" and not re.search(self.ABROAD_RX, where):   # "Mumbai" alone is an Indian job too
            if re.search(self.INDIAN_PLACES_RX, where) or "naukri" in f"{self.job.source} {self.job.url}".lower():
                return False
        return not re.fullmatch(r"\W*(remote|anywhere|worldwide|global|apac|asia)?\W*(remote|anywhere|worldwide|global)?\W*", loc.replace(self.job.title.lower(), ""))

    def rule_answer(self, q: str, kind: str) -> Optional[str]:
        p = self._get
        ql = q.lower()
        full = f"{p('first_name')} {p('last_name')}".strip()
        start = (date.today() + timedelta(days=int(p("notice_period_days", 30) or 0))).isoformat()
        skill_years = {k.lower(): v for k, v in (self.p.get("skill_years") or {}).items()}

        # "How many years of experience do you have with X?"
        # Greedy match takes the LAST "with/in/using", so "...experience do you have working with Omniverse"
        # gives subject "omniverse", not "professional experience ...".
        m = re.search(r"(?:years?|yrs)\b.*(?:experience|exp|worked|working|used|using)\b.*\b(?:with|in|using)\s+(.+?)\??$", ql)
        if m and kind in ("number", "text", "select", "radio", "combobox"):
            subj = m.group(1).strip(" ?.:*")
            hits = [yrs for sk, yrs in skill_years.items() if re.search(rf"\b{re.escape(sk)}\b", subj)]
            if hits:
                return str(max(hits))
            domain = self.p.get("experience_domains") or []
            if re.fullmatch(r"(total|overall|professional|work|relevant|industry|the industry|this field)( experience)?", subj) \
                    or any(re.search(rf"\b{re.escape(d.lower())}\b", subj) for d in domain):
                return str(p("years_experience", ""))
            return None  # unknown skill: don't overclaim, let AI/human decide

        rules: list[tuple[str, object]] = [
            (r"first\s*name|given name|forename", p("first_name")),
            (r"last\s*name|surname|family name", p("last_name")),
            (r"middle name", ""),
            (r"preferred name", p("preferred_name", p("first_name"))),
            (r"full name|your name|^name\b|legal name|candidate name", full),
            (r"e-?mail", p("email")),
            (r"country code|phone code|dialing code", p("phone_country_code", "+91")),
            (r"phone|mobile|contact number|cell", p("phone")),
            (r"linkedin", p("linkedin_url")),
            (r"github", p("github_url")),
            (r"portfolio|personal (web)?site|website|show ?reel|demo ?reel|\breel\b|behance|dribbble|artstation|tik ?tok|vimeo|youtube"
             r"|work samples?|samples? of (your )?work|link to (your )?(work|projects?)|online (presence|profile)|social (media|link)",
             p("portfolio_url")),
            (r"twitter|x\.com", p("twitter_url")),
            (r"current (company|employer|organi[sz]ation)|most recent (company|employer)|company name|where are you (currently )?employed|currently employed|last employed", p("current_company")),
            (r"current (job )?(title|role|designation|position)|job title|designation", p("current_title")),
            (r"total (years|experience)|years of (professional |work |relevant |total )?experience( do you have)?\??$|experience \(years\)|work experience", p("years_experience")),
            (r"how soon .{0,20}(join|start)|(when|by when) (can|could) you (join|start)", self._notice("number" if kind == "number" else "select")),
            (r"notice period|joining time", self._notice(kind)),
            (r"current (ctc|salary|compensation|annual)|(current|last drawn|present).{0,30}(salary|ctc|compensation|pay\b)|present salary|^c?\.? ?ctc\b|(what is|what's) your (monthly|annual|yearly)? ?(salary|ctc)\b(?! expect)", self._salary("current", q, kind)),
            (r"^e\.? ?ctc\b|expected (monthly |annual |yearly )?(ctc|salary|compensation)|(ctc|salary|compensation|pay) expectations?|desired (salary|compensation|pay)|compensation expectation|salary requirement|pay expectation",
             self._salary("expected", q, kind)),
            (r"sponsor|visa", None if self._foreign_job(ql) else _yn(p("requires_sponsorship", False))),
            (r"authori[sz]ed to work|legally (authori[sz]ed|eligible|able)|right to work|work permit|eligible to work",
             None if self._foreign_job(ql) else _yn(p("work_authorized", True))),
            (r"relocat", _yn(p("willing_to_relocate", False))),
            (r"remote|work from home|wfh|distributed team", "Yes"),
            (r"time ?zone", p("timezone")),
            (r"hybrid|on-?site|in office|commut(e|ing)", _yn(p("open_to_onsite", False))),
            (r"gender|sex\b", p("gender", "Decline to self-identify")),
            (r"pronoun", p("pronouns", "")),
            (r"race|ethnic", p("ethnicity", "Decline to self-identify")),
            (r"veteran", p("veteran_status", "I am not a protected veteran")),
            (r"disabilit", p("disability_status", "I do not wish to answer")),
            (r"hispanic|latino", p("hispanic_latino", "Decline to self-identify")),
            (r"how did you (hear|find|learn)|where did you (hear|find)|source of application|referr?al source",
             p("heard_about", (self.job.source.title() if self.job else "Job board"))),
            (r"referr(ed|al)|employee referral|who referred", p("referred_by", "")),
            (r"(earliest|available|availability).{0,20}start|start date|when can you start|date available", start),
            (r"\bcity\b", p("city")),
            # no city on the resume: "location" questions get the city if set, otherwise the country (India)
            (r"current location|where are you (located|based)|^location\b|your location|location\s*\*?$", p("city") or p("country")),
            (r"\bstate\b|province|region", p("state")),
            (r"country", p("country")),
            (r"zip|postal|pin ?code", p("postal_code")),
            (r"address", p("address")),
            (r"university|school|college|institution", p("university")),
            (r"degree|qualification|highest education|education level", p("highest_education")),
            (r"graduat(ion|ed) (year|date)|year of (graduation|passing)", p("graduation_year")),
            (r"major|field of study|discipline|specialization", p("field_of_study")),
            (r"english|language proficiency|fluent", p("english_level", "Professional working proficiency")),
            (r"date of birth|\bdob\b|birth date", p("date_of_birth")),
            (r"age\b.*18|18 years|over 18|at least 18", "Yes"),
            (r"background check|drug (test|screen)", "Yes"),
            (r"certify|accurate|acknowledge|i understand|confirm", "Yes"),
            (r"salary currency|currency", p("salary_currency", "INR")),
        ]
        for pat, val in rules:
            if re.search(pat, ql):
                return None if val in (None, "") else str(val)
        if re.search(r"cover letter", ql) and kind == "textarea":
            return self.cover_letter()
        if re.search(r"why (do you want|are you interested|this (role|company|position|job))|motivat|what (excites|interests) you|why .* (join|us)\b", ql) \
                and kind in ("textarea", "text") and self.job:
            from jobpilot.resume import resume_text
            from jobpilot.tailor import why_this_role
            rpath = self.cfg.get("resume_pdf")
            return why_this_role(self.job, self.p, resume_text(rpath) if rpath else "")
        return None

    def _salary(self, which: str, q: str, kind: str) -> Optional[str]:
        """INR figures for Indian forms; for foreign jobs a text answer in INR with a USD equivalent."""
        val = self.p.get("current_ctc" if which == "current" else "expected_ctc")
        ql = q.lower()
        paid_abroad = self._foreign_job(q) or bool(re.search(r"\busd\b|\$|dollar|\beur\b|€|gbp|£", f"{ql} {(self.job.salary if self.job else '').lower()}"))
        if which == "expected" and paid_abroad and self.p.get("expected_ctc_abroad"):
            val = self.p["expected_ctc_abroad"]   # never quote an Indian salary to a company that pays in dollars
        if not val:
            return None
        inr = int(val)
        lpa = inr / 100000
        rate = float((self.cfg.get("search") or {}).get("usd_inr") or 92)
        top = round(lpa) + 1 if which == "expected" else None
        if re.search(r"month", ql):   # asked per month: never give the yearly figure
            if re.search(r"in.?hand|take.?home|net\b", ql) or paid_abroad:
                return None
            return str(round(inr / 12)) if kind == "number" or re.search(r"number|digits|figure", ql) else f"{round(inr / 12)} per month"   # short: some boxes allow only 20 characters
        if re.search(r"lakh|lpa|\blacs?\b", ql):
            return f"{lpa:g}"
        usd_q = re.search(r"\busd\b|\$|dollar|\beur\b|€|gbp|£", ql)
        usd = round(inr / rate / 1000) * 1000
        if usd_q and re.search(r"\busd\b|\$|dollar", ql):
            return str(usd)                       # e.g. "current ctc in USD": never send rupees as dollars
        if re.search(r"inr|₹|rupee|ctc", ql) or (not usd_q and not paid_abroad):
            return str(inr)
        if kind == "number":
            return str(usd) if re.search(r"usd|\$|dollar", ql) else None
        if which == "current":
            return f"INR {lpa:g} LPA per year (about USD {usd:,})"
        return f"INR {lpa:g}-{top} LPA per year (about USD {usd:,}-{round(top * 100000 / rate / 1000) * 1000:,}), open to discussion"

    def _notice(self, kind: str) -> str:
        days = self.p.get("notice_period_days")
        if days in (None, ""):
            return ""
        days = int(days)
        if kind in ("number", "text", "input"):
            return str(days)            # typed boxes: many only accept digits ("30 days" fails as invalid input)
        if days == 0:
            return "Immediate"
        return f"{days} days"           # dropdowns/radios: matched against options like "30 days" / "1 month"

    # Legal choices are never made for you, whatever the config says.
    TERMS_RX = re.compile(r"\bterms (and|&|of)|privacy|consent|\bi agree|(do|by).{0,12}you agree", re.I)   # you read and accept these yourself
    LEGAL_RX = re.compile(r"arbitrat|jury|class action|non-?compete|non-?solicit|(sign|agree to).{0,30}(nda|non-?disclosure)"
                          r"|ai (usage |use )?(policy|guidelines)|use of ai\b|bond period|service bond", re.I)
    IMMEDIATE_RX = re.compile(r"(start|join|available|joiner).{0,25}immediate|immediate.{0,25}(start|join|availab)|immediately available", re.I)

    def answer(self, f: Field) -> Optional[str]:
        q = f.label or f.name
        if not q or self.LEGAL_RX.search(q) or (f.kind in ("radio", "checkgroup", "select") and self.TERMS_RX.search(q)):
            return None
        ans = self._answer(f, q)
        opts = {re.sub(r"\W", "", o.lower()) for o in f.option_labels}
        if ans and opts and opts <= {"yes", "no"} and ans.strip().lower() not in ("yes", "no"):
            # "Do you have a portfolio you can share?" has only Yes/No, so a link is a yes. Anything else is left for you.
            return "Yes" if re.match(r"https?://", ans) and re.search(r"have|attach|share|link|provide", q, re.I) else None
        return ans

    def _answer(self, f: Field, q: str) -> Optional[str]:
        days = self.p.get("notice_period_days")
        if self.IMMEDIATE_RX.search(q) and days not in (None, ""):
            if f.option_labels or f.kind in ("radio", "select", "combobox"):
                return "Yes" if int(days) <= 7 else "No"
            return "Yes" if int(days) <= 7 else f"No, I have a {int(days)}-day notice period"
        for pat, val in self.custom.items():
            try:
                if re.search(pat, q, re.I):
                    return str(val)
            except re.error:
                if pat.lower() in q.lower():
                    return str(val)
        ans = self.rule_answer(q, f.kind)
        if ans is None and self.ai is not None and getattr(self.ai, "enabled", False):
            ans = self.ai.answer(q, f.kind, f.option_labels, self.job)
        return ans


# ----------------------------------------------------------------------
def pick_option(answer: str, options: list[str]) -> Optional[str]:
    if not options or answer is None:
        return None
    a = answer.strip().lower()
    low = [o.lower().strip() for o in options]
    for o, l in zip(options, low):
        if l == a:
            return o
    if a in ("yes", "no"):
        for o, l in zip(options, low):
            if l.startswith(a) or re.match(rf"^{a}\b", l):
                return o
    if re.search(r"decline|prefer not|don.?t wish|not wish|do not want", a):
        for o, l in zip(options, low):
            if re.search(r"decline|prefer not|don.?t wish|not wish|do not want|not to (say|answer|disclose)", l):
                return o
    num = re.match(r"^\s*(\d+(?:\.\d+)?)", a)
    if num:
        n = float(num.group(1))
        for o, l in zip(options, low):
            nums = [float(x) for x in re.findall(r"\d+(?:\.\d+)?", l)]
            if len(nums) >= 2 and nums[0] <= n <= nums[1]:
                return o
            if len(nums) == 1 and ("+" in l or "more" in l or "above" in l) and n >= nums[0]:
                return o
            if len(nums) == 1 and ("less" in l or "under" in l or "below" in l) and n < nums[0]:
                return o
            if len(nums) == 1 and nums[0] == n:
                return o
    for o, l in zip(options, low):
        if a and (a in l or l in a):
            return o
    return None


def _loc(page: Page, key: str) -> Locator:
    return page.locator(f'[data-jp="{key}"]')


def collect(page: Page, root: str = "body") -> list[Field]:
    roots = page.locator(root)
    if not roots.count():
        return []
    raw = roots.first.evaluate(COLLECT_JS)
    return [Field(**{k: r.get(k, d) for k, d in (("key", ""), ("kind", "text"), ("label", ""), ("name", ""),
                                                  ("required", False), ("value", ""), ("accept", ""),
                                                  ("options", []))}) for r in raw]


def captcha_present(page: Page) -> bool:
    sel = ('iframe[src*="recaptcha/api2/bframe"], iframe[src*="hcaptcha.com"][title*="challenge"], '
           'iframe[src*="challenges.cloudflare.com"], #captcha, .g-recaptcha:not([data-size="invisible"])')
    try:
        for i in range(page.locator(sel).count()):
            if page.locator(sel).nth(i).is_visible():
                return True
    except Exception:
        pass
    return False


class Filler:
    def __init__(self, answerer: Answerer, resume_path: str, cover_letter_path: Callable[[], Optional[str]]):
        self.answerer = answerer
        self.resume_path = resume_path
        self.cover_letter_path = cover_letter_path
        self.resume_attached = False
        self.sending = False   # True when JobPilot will press Submit itself: old answers a site remembered are then checked

    CONTACT_RX = re.compile(r"e-?mail|phone|mobile|country code|first name|last name|full name|^name|city|location|resume|\bcv\b", re.I)

    def with_ai_portfolio(self, ans: str, one_link: bool = False) -> str:
        """AI roles see the AI portfolio first, next to the main one."""
        prof, title = self.answerer.p, (self.answerer.job.title if self.answerer.job else "")
        if ans == prof.get("portfolio_url") and prof.get("ai_portfolio_url") and re.search(r"\bai\b|genai|generative|creative tech|automation", title, re.I):
            return prof["ai_portfolio_url"] if one_link else f"AI work: {prof['ai_portfolio_url']}  3D work: {ans}"
        return ans

    def _check_remembered(self, page: Page, f: Field):
        """A site filled in an answer from an earlier application. Keep it only if it matches your profile."""
        ans = self.answerer.answer(f)
        if f.kind in ("radio", "checkgroup", "select"):
            want = pick_option(ans, f.option_labels) if ans else None
            if want == f.value:
                return None
            if want and f.kind != "select":
                self._click_choice(page, next(o["key"] for o in f.options if o["label"] == want))
                return True
            if want:   # correct an old dropdown answer, and only count it once the page shows the new one
                box = _loc(page, f.key)
                box.select_option(label=want)
                return box.evaluate("e => e.options[e.selectedIndex].text.trim()") == want
            return False
        if ans and f.kind in ("input", "text", "textarea", "url"):   # the same text a first fill would give, so it isn't undone here
            ans = self.with_ai_portfolio(ans, one_link=_loc(page, f.key).get_attribute("type") == "url")
        if ans and ans.strip() == f.value.strip():
            return None
        if ans and f.kind in ("input", "text", "number", "textarea", "url"):
            _loc(page, f.key).fill(ans)
            return True
        return False

    def fill(self, page: Page, root: str = "body") -> FillReport:
        rep = FillReport()
        fields = collect(page, root)
        for f in fields:
            label = f.label or f.name or f.kind
            try:
                if self.sending and f.value and f.kind not in ("file", "checkbox") and not self.CONTACT_RX.search(f.label or f.name):
                    done = self._check_remembered(page, f)
                    if done is False:
                        rep.must_check.append(f"{label} (the site filled in: {f.value})")
                else:
                    done = self._fill_one(page, f)
            except Exception as e:  # keep going; one odd widget shouldn't stop the form
                done = False
                label += f" (error: {type(e).__name__})"
            if done is True:
                rep.filled.append((label, f.kind))
            elif done is False:
                rep.unresolved.append(label)
                if f.required or Answerer.TERMS_RX.search(label) or Answerer.LEGAL_RX.search(label):   # stops auto-submit
                    rep.unresolved_required.append(label)
                if Answerer.TERMS_RX.search(label) or Answerer.LEGAL_RX.search(label):
                    rep.must_check.append(label)
        if any(f.kind == "file" for f in fields) and not self.resume_attached:   # never send an application without the resume
            rep.unresolved.append("Resume (not attached)")
            rep.unresolved_required.append("Resume (not attached)")
        return rep

    def _fill_one(self, page: Page, f: Field):
        """True = filled, None = nothing to do, False = couldn't answer."""
        if f.kind == "file":
            if f.value:
                self.resume_attached = True
                return None
            q = (f.label + " " + f.name).lower()
            if re.search(r"autofill|auto-fill|parse", q):
                return None
            if re.search(r"cover", q):
                path = self.cover_letter_path()
                if not path:
                    return None if not f.required else False
                if f.accept and ".txt" not in f.accept and "text" not in f.accept:
                    return None if not f.required else False
            elif re.search(r"resume|\bcv\b|attach|upload|document|(choose|select|browse).{0,12}file", q) or not q.strip():
                path = self.resume_path
            else:
                return None if not f.required else False
            _loc(page, f.key).set_input_files(path)
            page.wait_for_timeout(800)
            if path == self.resume_path:
                self.resume_attached = True
            return True

        if f.kind in ("radio", "checkgroup"):
            ans = self.answerer.answer(f)
            if f.value:
                # Sites remember answers from older applications. Keep them, except ones that would be untrue now.
                want = pick_option(ans, f.option_labels) if ans else None
                if not want or want == f.value or not re.search(r"immediate|notice|sponsor|visa", f.label, re.I):
                    return None
            opt = pick_option(ans, f.option_labels) if ans else None
            if opt is None and ans and self.answerer.ai and self.answerer.ai.enabled:
                opt = pick_option(self.answerer.ai.answer(f.label, "select", f.option_labels, self.answerer.job) or "",
                                  f.option_labels)
            if opt is None:
                return None if not f.required else False
            key = next(o["key"] for o in f.options if o["label"] == opt)
            self._click_choice(page, key)
            return True

        if f.kind == "checkbox":
            if f.value:
                return None
            ql = f.label.lower()
            if Answerer.LEGAL_RX.search(ql) or Answerer.TERMS_RX.search(ql):
                return False   # only you can accept terms
            if f.required or re.search(r"agree|consent|acknowledge|terms|privacy|certify|confirm", ql):
                if re.search(r"follow|newsletter|marketing|subscribe|updates about", ql) and not f.required:
                    return None
                self._click_choice(page, f.key)
                return True
            return None

        # text-like / select / combobox
        if f.value.strip():
            # Sites (LinkedIn) pre-fill answers remembered from earlier attempts. Keep them, except salary and
            # notice-period answers, which are corrected to what your profile says now.
            if f.kind == "select" or not re.search(r"ctc|salary|compensation|notice", f.label or "", re.I):
                return None
            ans = self.answerer.answer(f)
            if not ans or ans.strip() == f.value.strip():
                return None
            _loc(page, f.key).fill("")
            f.value = ""
        ans = self.answerer.answer(f)
        if ans is None or ans == "":
            return None if not f.required else False
        el = _loc(page, f.key)
        if f.kind in ("input", "textarea", "text", "url"):
            ans = self.with_ai_portfolio(ans, one_link=(el.get_attribute("type") or "text") == "url")
        if f.kind == "select":
            opt = pick_option(ans, f.option_labels)
            if opt is None and self.answerer.ai and self.answerer.ai.enabled:
                opt = pick_option(self.answerer.ai.answer(f.label, "select", f.option_labels, self.answerer.job) or "",
                                  f.option_labels)
            if opt is None:
                return None if not f.required else False
            el.select_option(label=opt)
            return True
        typeahead = f.kind in ("text", "input", "search") and (el.get_attribute("aria-autocomplete") or
                                          re.search(r"\b(city|location)\b", f.label or "", re.I))
        if f.kind == "combobox" or typeahead:
            el.click()
            el.fill("")
            el.type(ans, delay=40)  # typing (not fill) triggers async suggestion lists
            page.wait_for_timeout(2000)
            exact = page.locator('[role="option"]').filter(has_text=re.compile(rf"^\s*{re.escape(ans[:40])}\s*$", re.I))
            option = exact if exact.count() else page.locator('[role="option"]').filter(
                has_text=re.compile(re.escape(ans[:30]), re.I))
            if option.count():
                option.first.click()
            elif f.kind == "combobox":
                el.press("ArrowDown")
                el.press("Enter")
            return True
        numeric_id = re.search(r"numeric", (el.get_attribute("id") or "") + (el.get_attribute("name") or ""), re.I)
        if f.kind == "number" or numeric_id:   # LinkedIn's number questions are text boxes with "numeric" in the id
            m = re.search(r"\d+(?:\.\d+)?", ans)
            if not m:
                return None if not f.required else False
            ans = m.group(0)
            step = el.get_attribute("step") or "1"
            if "." in ans and step != "any" and "." not in step:
                ans = str(int(float(ans)))  # whole-number field: round down, never overstate
        el.fill(ans)
        if f.kind != "number" and not numeric_id:
            # Some number questions are plain text boxes that reject words ("30 days", "No") as invalid input.
            try:
                el.evaluate("e => e.blur()")
                page.wait_for_timeout(300)
                if el.get_attribute("aria-invalid") == "true":
                    m = re.search(r"\d+(?:\.\d+)?", ans)
                    if m:
                        el.fill(m.group(0))
                    elif re.fullmatch(r"\s*(no|none|n/?a)\s*", ans, re.I):
                        el.fill("0")
            except Exception:
                pass
        return True

    @staticmethod
    def _click_choice(page: Page, key: str):
        el = _loc(page, key)
        try:
            el.check(timeout=3000)
        except Exception:
            el_id = el.get_attribute("id")
            if el_id:
                page.locator(f'label[for="{el_id}"]').first.click()
            else:
                el.click(force=True)


def write_cover_letter_file(text: str, path: Path) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return str(path)
