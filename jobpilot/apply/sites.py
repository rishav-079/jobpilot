"""Site-specific application flows. Each returns (status, note).

status: applied | needs_review | skipped | failed | external
"""
from __future__ import annotations

import re

from playwright.sync_api import Page, TimeoutError as PWTimeout

from jobpilot.apply.formfill import Filler, FillReport, captcha_present
from jobpilot.models import Job

SUCCESS_RE = re.compile(
    r"thank(s| you) for (applying|your (application|interest))|application (has been |was )?(submitted|received|sent)"
    r"|your response has been recorded|we('ve| have) received your application|successfully (applied|submitted)|you applied|applied successfully",
    re.I)


class SiteDown(Exception):
    """The whole site is unavailable: stop the run, keep the jobs queued."""


UNATTENDED = False  # set by `apply --auto-submit`: never wait for the user
WATCH = None        # set when there is no terminal: a browser context to watch until you submit
WATCH_MINUTES = 30


def _submitted_pages(ctx) -> set[str]:
    done = set()
    for p in list(ctx.pages):
        try:
            if SUCCESS_RE.search(p.inner_text("body", timeout=2000)):
                done.add(p.url)
        except Exception:
            pass
    return done


def watch_for_submit(ctx, minutes: float = WATCH_MINUTES) -> bool:
    """True once a confirmation page appears in the window; False if you close it or time runs out."""
    import time
    before = _submitted_pages(ctx)   # some forms say "thank you for your interest" before you submit
    end = time.time() + minutes * 60
    while time.time() < end:
        try:
            if not ctx.pages:
                return False
            ctx.pages[-1].wait_for_timeout(2000)
        except Exception:
            return False
        if _submitted_pages(ctx) - before:
            return True
    return False


def save_answers(page: Page, root: str, job: Job, step: int = 0) -> None:
    """Keep a copy of every answer given in your name: data/answers/<job id>.json"""
    import json
    from jobpilot.apply.formfill import _loc, collect
    from jobpilot.config import HOME
    try:
        f = HOME / "answers" / f"{job.id}.json"
        f.parent.mkdir(parents=True, exist_ok=True)
        old = json.loads(f.read_text()) if step and f.exists() else {"job": job.title, "company": job.company, "url": job.url, "answers": {}}
        for x in collect(page, root):
            if x.kind == "checkbox":
                old["answers"][x.label or x.name] = "ticked" if x.value else "not ticked"
            elif x.kind == "select":   # a first option counts as "not chosen yet" when filling, but it is what gets sent
                shown = _loc(page, x.key).evaluate("e => e.selectedOptions && e.selectedOptions[0] ? e.selectedOptions[0].text.trim() : ''")
                if shown:
                    old["answers"][x.label or x.name] = shown
            elif x.value:
                old["answers"][x.label or x.name] = x.value
        f.write_text(json.dumps(old, indent=1, ensure_ascii=False))
    except Exception:
        pass


def linkedin_description(page: Page, job: Job) -> str:
    """The job text from its own page, so the resume can be matched to it."""
    page.goto(job.url, wait_until="domcontentloaded")
    page.wait_for_timeout(3500)
    text = page.locator("main").first.inner_text() if page.locator("main").count() else ""
    m = re.search(r"\nAbout the job\s*\n(.+?)(?=\n(?:Similar jobs|More jobs|People also viewed|About the company|Job search faster|Set alert)|\Z)", text, re.S)
    return m.group(1).strip()[:12000] if m else ""


def unfollow(page: Page, root: str) -> None:
    """Untick LinkedIn's "Follow this company" box: applying shouldn't change who you follow."""
    from jobpilot.apply.formfill import _loc, collect
    for x in collect(page, root):
        if x.kind == "checkbox" and x.value and re.search(r"^follow .+ stay up to date", x.label, re.I):
            box = _loc(page, x.key)
            try:
                box.uncheck(timeout=2000)
            except Exception:
                try:
                    box.evaluate("e => ((e.id && document.querySelector(`label[for=\"${CSS.escape(e.id)}\"]`)) || e.closest('label') || e).click()")
                except Exception:
                    pass


def whole_numbers(page: Page, root: str) -> bool:
    """Some boxes refuse 1.5 years. Give the full years only: always rounded down, never up."""
    from jobpilot.apply.formfill import _loc, collect
    if not re.search(r"invalid input|whole number|valid number|must be (a |an )?(integer|number)", page.locator(root).first.inner_text(), re.I):
        return False
    changed = False
    for x in collect(page, root):
        m = re.fullmatch(r"(\d+)\.\d+", x.value.strip()) if x.kind in ("input", "text", "number") else None
        if m and re.search(r"years?|experience", x.label, re.I):
            _loc(page, x.key).fill(m.group(1))
            changed = True
        pay = re.fullmatch(r"(\d+) per month", x.value.strip()) if x.kind in ("input", "text", "number") else None
        if pay:   # the box takes digits only
            _loc(page, x.key).fill(pay.group(1))
            changed = True
    if changed:
        page.wait_for_timeout(400)
    return changed


def linkedin_resume(page: Page, modal: str, path: str) -> bool | None:
    """Attach this job's resume on LinkedIn's resume page. None = this isn't the resume page.
    LinkedIn pre-selects whichever resume you used last, which may be one written for another company."""
    import os
    root, name = page.locator(modal).first, os.path.basename(path)
    upload = root.locator("button, label").filter(has_text=re.compile(r"^\s*upload resume\s*$", re.I))
    if not upload.count():
        return None

    def chosen() -> bool:
        return bool(root.evaluate("""(m, name) => [...m.querySelectorAll('input[type=radio]:checked, [role=radio][aria-checked=true]')].some(r => {
            let e = r; for (let i = 0; i < 8 && e && e !== m; i++, e = e.parentElement) {
                if (/\\.(pdf|docx?)/i.test(e.innerText || '')) return e.innerText.includes(name) && (e.innerText.match(/\\.(pdf|docx?)/gi) || []).length === 1;
            } return false; })""", name))
    if chosen():
        return True
    try:
        with page.expect_file_chooser(timeout=6000) as fc:
            upload.first.click()
        fc.value.set_files(path)
    except PWTimeout:
        return False
    for _ in range(12):
        page.wait_for_timeout(1000)
        if chosen():
            return True
    return False


def bad_fit(job: Job, filler: Filler) -> str:
    """What the full job text says that a search result doesn't. Checked before anything is sent for you."""
    from jobpilot.pay import job_pay
    cfg = filler.answerer.cfg
    pay, floor = job_pay(job), (cfg.get("search") or {}).get("min_lpa")
    if pay and floor and pay[1] < float(floor):
        return f"pays at most ₹{pay[1]:g} LPA"
    days = (cfg.get("profile") or {}).get("notice_period_days")
    if int(days or 0) > 7 and re.search(r"immediate joiners? only|only immediate joiners?|immediate(ly)? join(er|ing)s?\W{0,3}(required|needed|mandatory|must)", f"{job.title} {job.description}", re.I):
        return "wants people who can join immediately"
    return ""


def too_senior(page: Page, filler: Filler) -> str:
    """Read the job page before sending: don't apply to roles far above your experience."""
    from jobpilot.matcher import years_required
    text = page.locator("main").first.inner_text() if page.locator("main").count() else page.inner_text("body")
    text = re.split(r"\n(?:About the company|Similar jobs|More jobs|People also viewed|Job search faster)", text)[0]
    need, have = years_required(text), float(filler.answerer.cfg.get("profile", {}).get("years_experience") or 0)
    return f"asks for {need}+ years" if need and need > have + 1 else ""


def ask_human(job: Job, rep: FillReport | None, reason: str) -> tuple[str, str]:
    """Hand the browser to the user to finish/submit, then record what they did.

    In unattended mode it doesn't wait: the job is marked needs_review (with the reason
    and any unanswered questions) and the run moves on.
    """
    print(f"\n  ⏸  {reason}")
    if rep and rep.unresolved:
        print("     Fields I left for you: " + "; ".join(rep.unresolved[:12]))
    if UNATTENDED:
        left = f" | unanswered: {'; '.join(rep.unresolved[:8])}" if rep and rep.unresolved else ""
        print("     → not sent; marked for review, moving on.")
        return "needs_review", reason + left
    print("     Finish the form in the browser window and click Submit yourself.")
    if WATCH is not None:
        if rep and rep.filled:
            print("     Filled in: " + "; ".join(str(x) for x in rep.filled))
        try:   # a picture of the filled form, so you can look back at what was ready to send
            from .. import config as C
            WATCH.pages[-1].screenshot(path=str(C.HOME / "screenshots" / f"{job.id}-ready.png"))
        except Exception:
            pass
        print("     Waiting for you to submit in the Chrome window.")
        if watch_for_submit(WATCH):
            return "applied", "submitted by you; confirmation page seen"
        return "needs_review", reason + " | no confirmation page seen"
    while True:
        a = input("     [Enter] = I submitted it   s = skip this job   l = leave for later  > ").strip().lower()
        if a == "":
            return "applied", "submitted by user after review"
        if a == "s":
            return "skipped", "skipped by user"
        if a == "l":
            return "needs_review", reason


def _report_line(rep: FillReport) -> str:
    return f"filled {len(rep.filled)} field(s), {len(rep.unresolved)} left for you"


# ----------------------------------------------------------------------
# Company career pages: Greenhouse / Lever / Ashby / anything else
# ----------------------------------------------------------------------
FORM_ROOTS = ["#application-form", "#application_form", "form#application", "form[action*='apply']",
              "[data-testid*='application']", "form"]


def _best_root(page: Page) -> str:
    best, best_n = "body", 0
    for sel in FORM_ROOTS:
        loc = page.locator(sel)
        for i in range(min(loc.count(), 5)):
            n = loc.nth(i).locator("input:not([type=hidden]), textarea, select").count()
            if n > best_n:
                best, best_n = (sel if loc.count() == 1 else f"{sel} >> nth={i}"), n
    return best


BOARD_HOSTS = ("himalayas.app", "weworkremotely.com", "jobicy.com", "remotive.com", "remoteok.com", "arbeitnow.com")


def _external_apply_href(page: Page) -> str | None:
    """On a job-board listing, the link that leaves the board for the company's own apply page."""
    links = page.evaluate("""() => [...document.querySelectorAll('a[href]')].map(a => ({h: a.href, t: (a.innerText || a.getAttribute('aria-label') || '').trim()}))""")
    host = re.sub(r"^https?://(www\.)?", "", page.url).split("/")[0]
    best = None
    for l in links:
        h, t = l["h"], l["t"]
        if not h.startswith("http") or host in h:
            continue
        if re.search(r"apply|application|view job|job posting|company site|careers?", t, re.I) or \
                re.search(r"greenhouse|lever\.co|ashbyhq|workable|smartrecruiters|bamboohr|recruitee|teamtailor|jobs\.|careers|/apply", h, re.I):
            if re.search(r"apply", t, re.I):
                return h
            best = best or h
    return best


def _open_form(page: Page) -> Page:
    """Get to the actual application form. May return a different tab if the Apply button opens one."""
    if page.locator("input[type=file], input[type=email]").count():
        return page
    on_board = any(h in page.url for h in BOARD_HOSTS)
    for name in [r"apply for this (job|position|role)", r"^apply( now)?$", r"apply on (company|employer)", r"apply"]:
        btn = page.get_by_role("link", name=re.compile(name, re.I)).or_(
            page.get_by_role("button", name=re.compile(name, re.I)))
        if not btn.count():
            continue
        try:
            with page.context.expect_page(timeout=6000) as np:
                btn.first.click()
            newp = np.value
            newp.wait_for_load_state("domcontentloaded")
            newp.wait_for_timeout(2500)
            page = newp
        except PWTimeout:
            page.wait_for_timeout(2500)
        except Exception:
            continue
        break
    # Board pop-up/modal or interstitial with an external "Apply" link
    if any(h in page.url for h in BOARD_HOSTS) and not page.locator("input[type=file]").count():
        href = _external_apply_href(page)
        if href:
            page.goto(href, wait_until="domcontentloaded")
            page.wait_for_timeout(3000)
            if not page.locator("input[type=file], input[type=email]").count():
                return _open_form(page) if not any(h in page.url for h in BOARD_HOSTS) else page
    elif on_board and not page.locator("input[type=file], input[type=email]").count():
        return _open_form(page) if page.url and not any(h in page.url for h in BOARD_HOSTS) else page
    return page


def apply_career_page(page: Page, job: Job, filler: Filler, auto_submit: bool) -> tuple[str, str]:
    page.goto(job.apply_url or job.url, wait_until="domcontentloaded")
    page.wait_for_timeout(2500)
    page = _open_form(page)
    if "himalayas.app/signup" in page.url or "himalayas.app/login" in page.url:
        return "needs_review", "Himalayas hides the company link until you sign in (run: jobpilot login himalayas)"
    return _fill_and_submit(page, job, filler, auto_submit)


def _upload_to_google(page: Page, item, path: str) -> bool:
    """Google Forms upload files through a Drive window."""
    import os
    name = os.path.basename(path)
    if name in item.inner_text():
        return True   # still attached from an earlier try
    add = item.locator("[role=button]").filter(has_text=re.compile("add file", re.I))
    if not add.count():
        return False
    add.first.click()
    for _ in range(12):
        page.wait_for_timeout(1000)
        frame = next((f for f in page.frames if "/picker" in f.url and f.locator("input[type=file]").count()), None)
        if frame:
            frame.locator("input[type=file]").first.set_input_files(path)
            break
    else:
        return False
    for _ in range(25):
        page.wait_for_timeout(1000)
        if name[:20] in item.inner_text():
            page.wait_for_timeout(800)
            return True
    return False


def apply_google_form(page: Page, job: Job, filler: Filler, auto_submit: bool) -> tuple[str, str]:
    """Google Forms draw their own radio buttons and upload box, so they need their own handling."""
    import json
    from jobpilot.apply.formfill import Answerer, Field, pick_option
    from jobpilot.config import HOME
    said: dict[str, str] = {}
    rep = FillReport()
    for part in range(10):
        page.wait_for_timeout(1200)
        items = page.locator("div[role=listitem]:has([role=heading])")
        for i in range(items.count()):
            li = items.nth(i)
            head = li.locator("[role=heading]").first.inner_text()
            q, required = re.sub(r"\s*\*\s*$", "", head).strip(), "*" in head
            box = li.locator("input[type=text], input[type=email], input[type=url], input[type=number], input[type=tel], textarea").locator("visible=true")
            radios, checks, lists = li.locator("[role=radio]"), li.locator("[role=checkbox]"), li.locator("[role=listbox]")
            ok, value = None, ""
            if li.locator("[role=button]").filter(has_text=re.compile("add file", re.I)).count() or re.search(r"\.(pdf|docx?)\b", li.inner_text()):
                if re.search(r"resume|\bcv\b|curriculum", q, re.I):
                    ok, value = _upload_to_google(page, li, filler.resume_path), filler.resume_path.split("/")[-1]
                else:
                    ok = False
            elif Answerer.TERMS_RX.search(q) or Answerer.LEGAL_RX.search(q):
                ok = False
            elif radios.count() or lists.count():
                if lists.count():
                    lists.first.click(); page.wait_for_timeout(700)
                opts = li.locator("[role=radio]") if radios.count() else page.locator("[role=option]").locator("visible=true")
                labels = [(o.get_attribute("aria-label") or o.get_attribute("data-value") or o.inner_text()).strip() for o in opts.all()]
                ans = filler.answerer.answer(Field(key="", kind="radio" if radios.count() else "select", label=q, options=[{"label": x} for x in labels]))
                pick = pick_option(ans, labels) if ans else None
                if pick is not None:
                    o = opts.nth(labels.index(pick))
                    if o.get_attribute("aria-checked") != "true":
                        o.click()
                    ok, value = True, pick
                elif lists.count():
                    page.keyboard.press("Escape")
            elif checks.count():
                ok = False if required else None
            elif box.count():
                kind = "textarea" if li.locator("textarea").locator("visible=true").count() else (box.first.get_attribute("type") or "text")
                ans = filler.answerer.answer(Field(key="", kind=kind, label=q))
                if ans:
                    value = filler.with_ai_portfolio(ans, one_link=kind == "url")
                    if box.first.input_value() != value:
                        box.first.fill(value)
                    ok = True
                elif box.first.input_value().strip():
                    ok, value = False, box.first.input_value()   # left over from an earlier draft: you check it
            if ok:
                rep.filled.append((q, "google"))
                said[q] = value
            elif required or ok is False:
                rep.unresolved.append(q); rep.unresolved_required.append(q)
        f = HOME / "answers" / f"{job.id}.json"
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps({"job": job.title, "company": job.company, "url": page.url, "answers": said}, indent=1, ensure_ascii=False))
        button = lambda name: page.locator("[role=button]").filter(has_text=re.compile(rf"^\s*{name}\s*$", re.I)).locator("visible=true")
        if rep.unresolved_required:
            print(f"  ✎ {_report_line(rep)}")
            return ask_human(job, rep, "Some required questions need your answer.")
        if button("Submit").count():
            break
        if not button("Next").count():
            return ask_human(job, rep, "Couldn't find Next or Submit on this Google Form.")
        button("Next").first.click()
    print(f"  ✎ {_report_line(rep)}")
    try:
        (HOME / "screenshots").mkdir(exist_ok=True)
        page.screenshot(path=str(HOME / "screenshots" / f"{job.id}-ready.png"), full_page=True)
    except Exception:
        pass
    if not auto_submit:
        return ask_human(job, rep, "Review mode: please check the form.")
    if captcha_present(page):
        return ask_human(job, rep, "A CAPTCHA is showing; please solve it and submit.")
    button("Submit").first.click()
    for _ in range(15):
        page.wait_for_timeout(1000)
        if SUCCESS_RE.search(page.inner_text("body")):
            return "applied", "Google Form submitted; confirmation page seen"
    return ask_human(job, rep, "Pressed Submit but saw no confirmation. Check before sending it again.")


def _fill_and_submit(page: Page, job: Job, filler: Filler, auto_submit: bool) -> tuple[str, str]:
    from jobpilot.scam import lookalike_domain
    if lookalike_domain(page.url, job.company):
        return "skipped", f"apply link on a look-alike domain ({page.url[:60]}), possible scam"
    print(f"  ↪ form page: {page.url[:100]}")
    if not page.locator("input, textarea, select").count():
        return ask_human(job, None, "The company site shows no application form (may need an account there).")
    if "docs.google.com/forms" in page.url:
        return apply_google_form(page, job, filler, auto_submit)
    root = _best_root(page)
    filler.sending = auto_submit
    rep = filler.fill(page, root)
    page.wait_for_timeout(500)
    rep2 = filler.fill(page, root)  # second pass catches fields revealed by earlier answers
    rep.filled += rep2.filled
    rep.unresolved, rep.unresolved_required = rep2.unresolved, rep2.unresolved_required
    print(f"  ✎ {_report_line(rep)}")
    save_answers(page, root, job)

    if not auto_submit:
        return ask_human(job, rep, "Review mode: please check the form.")
    if rep2.must_check:
        return ask_human(job, rep, "Please check: " + "; ".join(rep2.must_check[:6]))
    if rep.unresolved_required:
        return ask_human(job, rep, "Some required questions need your answer.")
    if captcha_present(page):
        return ask_human(job, rep, "A CAPTCHA is showing; please solve it and submit.")
    invalid = page.evaluate("""() => [...document.querySelectorAll('input:invalid, select:invalid, textarea:invalid')]
        .map(e => e.name || e.id).slice(0, 8)""")
    if invalid:
        return ask_human(job, rep, f"The browser flags these fields as invalid: {', '.join(invalid)}")

    submit = page.locator(f"{root} button[type=submit], {root} input[type=submit]")
    if not submit.count():   # only a button that says exactly this, never "Add file" or "Apply filters"
        submit = page.get_by_role("button", name=re.compile(r"^\s*(submit( (my |your )?application)?|send application|apply( now| for this (job|role|position))?)\s*$", re.I))
    if not submit.count():
        return ask_human(job, rep, "Couldn't find the Submit button.")
    submit.first.click()
    try:
        page.wait_for_load_state("networkidle", timeout=15000)
    except PWTimeout:
        pass
    page.wait_for_timeout(2500)
    for _ in range(45):   # never close the window while the site is still sending
        if SUCCESS_RE.search(page.inner_text("body")):
            return "applied", "auto-submitted; confirmation page seen"
        if not page.locator("button:visible, [role=button]:visible, input[type=submit]:visible").filter(
                has_text=re.compile(r"submitting|sending|please wait|processing|uploading", re.I)).count():
            break
        page.wait_for_timeout(1000)
    page.wait_for_timeout(1500)
    if SUCCESS_RE.search(page.inner_text("body")):
        return "applied", "auto-submitted; confirmation page seen"
    if captcha_present(page):
        return ask_human(job, rep, "A CAPTCHA appeared after submitting; please solve it.")
    errs = page.evaluate("""() => {
        const vis = e => e.offsetParent !== null;
        const msgs = [...document.querySelectorAll('[role=alert], [class*=error i], [class*=invalid i], [aria-live]')]
            .filter(vis).map(e => e.innerText.trim()).filter(t => t && t.length < 200);
        const bad = [...document.querySelectorAll('[aria-invalid=true], :invalid')].filter(vis)
            .map(e => e.getAttribute('aria-label') || e.name || e.id).filter(Boolean);
        return [...new Set(msgs)].slice(0, 6).concat(bad.length ? ['invalid fields: ' + bad.slice(0, 6).join(', ')] : []);
    }""")
    try:
        from jobpilot.config import HOME
        shot = HOME / "screenshots" / f"{job.id}-submit.png"
        shot.parent.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(shot), full_page=True)
        print(f"  📷 screenshot: {shot}")
    except Exception:
        pass
    detail = ("; ".join(errs)) if errs else "no error message shown"
    return ask_human(job, rep, f"Pressed Submit, but I couldn't confirm success ({detail}). Check before sending it again.")


# ----------------------------------------------------------------------
# LinkedIn Easy Apply
# ----------------------------------------------------------------------
def _apply_linkedin_external(page: Page, job: Job, filler: Filler, auto_submit: bool) -> tuple[str, str]:
    """LinkedIn job without Easy Apply: follow its Apply button to the company's site and fill the form there."""
    main = page.locator("main").first if page.locator("main").count() else page
    btn = main.locator("button, a").filter(has_text=re.compile(r"^\s*apply\s*$|apply on company", re.I))
    if not btn.count():
        return "external", "no Apply button found on LinkedIn"
    try:
        with page.context.expect_page(timeout=12000) as np:
            btn.first.click()
            page.wait_for_timeout(1500)
            # "Share your profile?" / "Continue to the company site" interstitial
            cont = page.locator("dialog[open] button, div[role='dialog'] button").filter(
                has_text=re.compile(r"^\s*(continue|apply)\b", re.I))
            if cont.count():
                cont.first.click()
        site = np.value
    except PWTimeout:
        return "external", "LinkedIn's Apply button didn't open the company site"
    site.wait_for_load_state("domcontentloaded")
    site.wait_for_timeout(3000)
    if "linkedin.com" in site.url:
        return "external", "Apply link stayed on LinkedIn"
    site = _open_form(site)
    return _fill_and_submit(site, job, filler, auto_submit)


def apply_wellfound(page: Page, job: Job, filler: Filler, auto_submit: bool) -> tuple[str, str]:
    """Wellfound: Apply opens a panel with one note to the company and a Send button. Your resume comes from your Wellfound profile."""
    from jobpilot import tailor
    page.goto(job.url, wait_until="domcontentloaded")
    page.wait_for_timeout(3500)
    body = page.inner_text("body")
    if re.search(r"\bApplied\b|application (was )?sent", body, re.I) and not page.get_by_role(
            "button", name=re.compile(r"^\s*apply", re.I)).count():
        return "applied", "already applied earlier"
    if re.search(r"no longer accepting|job (is )?(closed|filled)", body, re.I):
        return "skipped", "job closed"
    if captcha_present(page):
        return ask_human(job, None, "Wellfound is showing a bot check.")
    btn = page.get_by_role("button", name=re.compile(r"^\s*apply( now)?\s*$", re.I)).or_(
        page.get_by_role("link", name=re.compile(r"^\s*apply( now)?\s*$", re.I)))
    if not btn.count():
        if re.search(r"log ?in|sign ?up", body[:3000], re.I):
            return "needs_review", "not signed in to Wellfound (run: jobpilot signup wellfound)"
        return ask_human(job, None, "No Apply button on the Wellfound page.")
    try:
        with page.context.expect_page(timeout=4000) as np:
            btn.first.click()
        ext = np.value  # company applies on its own site
        ext.wait_for_load_state("domcontentloaded")
        ext.wait_for_timeout(3000)
        return _fill_and_submit(_open_form(ext), job, filler, auto_submit)
    except PWTimeout:
        pass
    page.wait_for_timeout(2000)
    # The note box starts disabled while the panel loads; wait for it.
    box = page.locator("textarea:visible:not([disabled])")
    for _ in range(10):
        if box.count():
            break
        page.wait_for_timeout(800)
    if box.count() and not box.first.input_value().strip():
        try:
            from jobpilot.resume import resume_text
            note = tailor.cover_letter(job, filler.answerer.cfg.get("profile", {}), resume_text(filler.resume_path))
        except Exception:
            note = ""
        if note:
            box.first.fill(note[:2900], timeout=5000)
    rep = filler.fill(page, "body")  # any extra questions in the panel
    print(f"  ✎ {_report_line(rep)}")
    if not auto_submit:
        return ask_human(job, rep, "Review mode: Wellfound application ready.")
    if rep.unresolved_required:
        return ask_human(job, rep, "Some required questions need your answer.")
    send = page.locator("button:visible").filter(has_text=re.compile(r"^\s*(send|submit) application\s*$", re.I))
    if not send.count():
        return ask_human(job, rep, "Couldn't find Wellfound's Send button.")
    if send.first.is_disabled():
        panel = page.locator("textarea[disabled]").first
        why = re.findall(r"[^\n]*(?:only|requires?|must|located|not accepting|eligible)[^\n]*", page.inner_text("body"), re.I)[:2]
        return ask_human(job, rep, "Wellfound's Send button is disabled" + (f": {' / '.join(why)}" if why else
                         " (the job may limit where applicants can be based)."))
    send.first.click()
    page.wait_for_timeout(3500)
    if re.search(r"application (was )?sent|applied|you.ve applied", page.inner_text("body"), re.I):
        return "applied", "Wellfound application sent"
    from jobpilot.config import HOME
    page.screenshot(path=str(HOME / "screenshots" / f"{job.id}-submit.png"))
    return ask_human(job, rep, "Clicked Send but no confirmation appeared.")


def apply_linkedin(page: Page, job: Job, filler: Filler, auto_submit: bool) -> tuple[str, str]:
    if not (job.external_id and f"/view/{job.external_id}" in page.url):   # already open from reading the description
        page.goto(job.url, wait_until="domcontentloaded")
        page.wait_for_timeout(3500)
    if "login" in page.url or "authwall" in page.url:
        return "failed", "not signed in to LinkedIn (run: jobpilot login linkedin)"
    body = page.inner_text("body")
    if re.search(r"No longer accepting applications", body, re.I):
        return "skipped", "no longer accepting applications"
    if re.search(r"Applied \d+ \w+ ago|Application submitted", body, re.I):
        return "applied", "already applied earlier"

    if filler.answerer.cfg.get("search", {}).get("remote_only", True):
        top = page.locator("main").first.inner_text()[:600] if page.locator("main").count() else body[:1500]
        wp = re.findall(r"^(On-site|Hybrid|Remote)$", top, re.M)
        if wp and "Remote" not in wp:
            from jobpilot.sources.base import location_ok
            onsite = filler.answerer.cfg.get("search", {}).get("onsite_locations") or []
            if not (onsite and job.location and job.location.lower() != "remote" and location_ok(job.location, onsite)):
                return "skipped", f"not remote ({wp[0]} on LinkedIn)"
    filler.sending = auto_submit
    if auto_submit and (why := too_senior(page, filler) or bad_fit(job, filler)):
        return "skipped", why
    btn = page.locator("button.jobs-apply-button, button[aria-label*='Easy Apply'], a[aria-label*='Easy Apply']").filter(
        has_text=re.compile("Easy Apply", re.I))
    if not btn.count():
        return _apply_linkedin_external(page, job, filler, auto_submit)
    btn.first.click()
    # LinkedIn sometimes shows a "Job search safety reminder" before the form: continue past it.
    try:
        cont = page.locator("button:visible, a:visible").filter(has_text=re.compile(r"^\s*continue applying\s*$", re.I))
        cont.first.wait_for(state="visible", timeout=3000)
        cont.first.click()
        page.wait_for_timeout(1500)
    except PWTimeout:
        pass
    # LinkedIn's 2026 UI uses a native <dialog>; older UI used div.jobs-easy-apply-modal / role=dialog.
    modal = "dialog[open], div.jobs-easy-apply-modal, div[role='dialog']:has(input, select, textarea, button)"
    try:
        page.locator(modal).first.wait_for(state="visible", timeout=10000)
    except PWTimeout:
        return ask_human(job, None, "Easy Apply form didn't open.")
    page.wait_for_timeout(1500)
    rep_all = FillReport()

    for step in range(15):
        if not page.locator(modal).count():
            break
        cont = page.locator("button:visible, a:visible").filter(has_text=re.compile(r"^\s*continue applying\s*$", re.I))
        if cont.count():   # "Job search safety reminder" dialog
            cont.first.click()
            page.wait_for_timeout(2000)
            continue
        attached = linkedin_resume(page, modal, filler.resume_path)
        if attached:
            filler.resume_attached = True
        elif attached is False and auto_submit:
            return ask_human(job, rep_all, "Couldn't attach this job's resume, so I didn't send an older one.")
        rep = filler.fill(page, f"{modal} >> nth=0")
        rep_all.filled += rep.filled
        rep_all.unresolved, rep_all.unresolved_required = rep.unresolved, rep.unresolved_required
        page.wait_for_timeout(600)
        save_answers(page, f"{modal} >> nth=0", job, step)
        if auto_submit and rep.must_check:
            return ask_human(job, rep_all, "Please check: " + "; ".join(rep.must_check[:6]))

        root = page.locator(modal).first
        submit = root.locator("button").filter(has_text=re.compile(r"^\s*submit( application)?\s*$", re.I))
        review = root.locator("button").filter(has_text=re.compile(r"^\s*review\s*$", re.I))
        nxt = root.locator("button").filter(has_text=re.compile(r"^\s*(next|continue)\s*$", re.I))

        if submit.count():
            follow = root.locator("input[type=checkbox][id*='follow'], input#follow-company-checkbox")
            if follow.count() and follow.first.is_checked():
                try:
                    follow.first.uncheck()
                except Exception:
                    pass
            unfollow(page, f"{modal} >> nth=0")
            save_answers(page, f"{modal} >> nth=0", job, step or 1)
            print(f"  ✎ {_report_line(rep_all)}")
            if not auto_submit:
                return ask_human(job, rep_all, "Review mode: Easy Apply is ready on the final step.")
            submit.first.click()
            page.wait_for_timeout(3000)
            done = page.locator("text=/application was sent|Application submitted|Your application was sent/i")
            ok = done.count() > 0
            dismiss = page.locator("button[aria-label='Dismiss']")
            if dismiss.count():
                dismiss.first.click()
            return ("applied", "Easy Apply auto-submitted") if ok else ask_human(
                job, rep_all, "Clicked Submit but couldn't confirm it went through.")

        button = review if review.count() else nxt
        if not button.count():
            return ask_human(job, rep_all, "Unexpected Easy Apply step.")
        sig = root.inner_text()[:2000]
        button.first.click()
        page.wait_for_timeout(1800)
        if page.locator(modal).count() and whole_numbers(page, f"{modal} >> nth=0"):
            save_answers(page, f"{modal} >> nth=0", job, step or 1)
            button.first.click()
            page.wait_for_timeout(1800)
        root = page.locator(modal).first
        if not root.count():
            break
        errs = root.locator(".artdeco-inline-feedback--error, [role=alert], [id*='error']").filter(
            has_text=re.compile(r"\S"))
        msgs = [m.strip() for m in errs.all_inner_texts() if m.strip() and not re.search(r"success|uploaded", m, re.I)][:5]
        if msgs or root.inner_text()[:2000] == sig:
            if msgs:
                return ask_human(job, rep_all, "LinkedIn needs answers I couldn't give: " + "; ".join(msgs))
            return ask_human(job, rep_all, "The form didn't move to the next step; something needs your answer.")
    return ask_human(job, rep_all, "Easy Apply took more steps than expected.")


# ----------------------------------------------------------------------
# Naukri
# ----------------------------------------------------------------------
def apply_naukri(page: Page, job: Job, filler: Filler, auto_submit: bool) -> tuple[str, str]:
    page.goto(job.url, wait_until="domcontentloaded")
    page.wait_for_timeout(3500)
    if "nlogin" in page.url:
        return "failed", "not signed in to Naukri (run: jobpilot login naukri)"
    if re.search(r"upgrading our systems|be back (online )?soon|under maintenance", page.inner_text("body")[:600], re.I):
        raise SiteDown("Naukri is down for maintenance; these jobs stay queued. Try again later.")
    if page.locator("#already-applied, button:has-text('Applied')").count():
        return "applied", "already applied earlier"
    if page.locator("#company-site-button, button:has-text('Apply on company site')").count():
        return "external", "applies on company site"
    apply_btn = page.locator("#apply-button, button:has-text('Apply')").first
    if not apply_btn.count():
        return "failed", "no Apply button found"
    if not auto_submit:
        print("  ℹ Naukri applies the moment you click Apply.")
        return ask_human(job, None, "Review mode: click Apply in the browser if you want this job.")
    apply_btn.click()
    page.wait_for_timeout(3000)

    # Some jobs open a chatbot drawer with screening questions.
    said: dict[str, str] = {}
    drawer = page.locator("div[class*='chatbot_Drawer'], div[class*='chatbot_DrawerContentWrapper']")
    for _ in range(15):
        if not drawer.count() or not drawer.first.is_visible():
            break
        msgs = page.locator("li.botItem div.botMsg, div[class*='botMsg']")
        question = msgs.last.inner_text().strip() if msgs.count() else ""
        if not question:
            break
        if re.match(r"\W*thank(s| you)\b", question, re.I):   # the chat's goodbye, not a question: give Naukri time to send it
            for _ in range(12):
                if not drawer.count() or not drawer.first.is_visible():
                    break
                page.wait_for_timeout(500)
            break
        chips = page.locator(".ssrc__radio-btn-container, .multicheckboxes-container label, div[class*='chatbot'] .chipsContainer .chatbot_Chip, "
                             "div[class*='chatbot'] .chatbot_Chip").locator("visible=true")
        options = [c.strip() for c in chips.all_inner_texts()] if chips.count() else []
        from jobpilot.apply.formfill import Field, pick_option
        ans = filler.answerer.answer(Field(key="", kind="select" if options else "text", label=question,
                                           options=[{"label": o} for o in options]))
        if ans is None:
            return ask_human(job, None, f"Naukri asked: “{question}” — please answer it.")
        if options:
            opt = pick_option(ans, options)
            if opt is None:
                return ask_human(job, None, f"Naukri asked: “{question}” — please answer it.")
            chip = chips.nth(options.index(opt))
            (chip.locator("label") if chip.locator("label").count() else chip).first.click()
            page.wait_for_timeout(400)
        elif not page.locator("div[class*='chatbot'] [contenteditable='true']").locator("visible=true").count():
            return ask_human(job, None, f"Naukri asked: “{question}”, in a layout JobPilot doesn't know. Please answer it.")
        else:
            box = page.locator("div.textArea[contenteditable='true'], div[contenteditable='true']").last
            box.click()
            box.fill(ans) if box.evaluate("e => e.tagName") in ("INPUT", "TEXTAREA") else page.keyboard.type(ans)
        said[question] = opt if options else ans
        keep_answers(job, page.url, said)
        send = page.locator("div.sendMsg, button:has-text('Save')").locator("visible=true")
        if not options or page.locator(".ssrc__radio-btn-container, .multicheckboxes-container").count():
            send.last.click()   # small answer buttons send themselves; lists and typed answers need Save
        page.wait_for_timeout(1800)

    keep_answers(job, job.url, said)
    if naukri_confirmed(page, job):
        return "applied", "applied on Naukri"
    again = page.locator("#apply-button, button").filter(has_text=re.compile(r"^\s*apply\s*$", re.I))
    if said and again.count():   # Naukri had an error while sending; it keeps the answers, so one more click is enough
        again.first.click()
        page.wait_for_timeout(3000)
        if naukri_confirmed(page, job):
            return "applied", "applied on Naukri (second try)"
    return ask_human(job, None, "Couldn't confirm the Naukri application.")


def keep_answers(job: Job, url: str, said: dict) -> None:
    import json
    from jobpilot.config import HOME
    f = HOME / "answers" / f"{job.id}.json"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps({"job": job.title, "company": job.company, "url": url, "answers": said}, indent=1, ensure_ascii=False))


NAUKRI_OK = re.compile(r"applied to\s*[\"“']|(have )?successfully applied", re.I)


def naukri_confirmed(page: Page, job: Job) -> bool:
    """True only when Naukri itself says this application went in, not when the word "Applied" is somewhere on the page."""
    for _ in range(8):
        if NAUKRI_OK.search(page.inner_text("body")):
            return True
        page.wait_for_timeout(500)
    page.goto(job.url, wait_until="domcontentloaded")   # no message: the job page shows an "Applied" button once it is in
    page.wait_for_timeout(3000)
    return page.locator("#already-applied, button").filter(has_text=re.compile(r"^\s*applied\s*$", re.I)).count() > 0
