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
    r"|we('ve| have) received your application|successfully (applied|submitted)|you applied|applied successfully",
    re.I)


class SiteDown(Exception):
    """The whole site is unavailable: stop the run, keep the jobs queued."""


UNATTENDED = False  # set by `apply --auto-submit`: never wait for the user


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


def _fill_and_submit(page: Page, job: Job, filler: Filler, auto_submit: bool) -> tuple[str, str]:
    from jobpilot.scam import lookalike_domain
    if lookalike_domain(page.url, job.company):
        return "skipped", f"apply link on a look-alike domain ({page.url[:60]}), possible scam"
    print(f"  ↪ form page: {page.url[:100]}")
    if not page.locator("input, textarea, select").count():
        return ask_human(job, None, "The company site shows no application form (may need an account there).")
    root = _best_root(page)
    rep = filler.fill(page, root)
    page.wait_for_timeout(500)
    rep2 = filler.fill(page, root)  # second pass catches fields revealed by earlier answers
    rep.filled += rep2.filled
    rep.unresolved, rep.unresolved_required = rep2.unresolved, rep2.unresolved_required
    print(f"  ✎ {_report_line(rep)}")

    if not auto_submit:
        return ask_human(job, rep, "Review mode: please check the form.")
    if rep.unresolved_required:
        return ask_human(job, rep, "Some required questions need your answer.")
    if captcha_present(page):
        return ask_human(job, rep, "A CAPTCHA is showing; please solve it and submit.")
    invalid = page.evaluate("""() => [...document.querySelectorAll('input:invalid, select:invalid, textarea:invalid')]
        .map(e => e.name || e.id).slice(0, 8)""")
    if invalid:
        return ask_human(job, rep, f"The browser flags these fields as invalid: {', '.join(invalid)}")

    submit = page.locator(f"{root} button[type=submit], {root} input[type=submit]").or_(
        page.get_by_role("button", name=re.compile(r"submit( application)?|send application|apply", re.I)))
    if not submit.count():
        return ask_human(job, rep, "Couldn't find the Submit button.")
    submit.first.click()
    try:
        page.wait_for_load_state("networkidle", timeout=15000)
    except PWTimeout:
        pass
    page.wait_for_timeout(2500)
    if SUCCESS_RE.search(page.inner_text("body")):
        return "applied", "auto-submitted"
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
    return ask_human(job, rep, f"Submitted, but I couldn't confirm success ({detail}).")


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
            return "skipped", f"not remote ({wp[0]} on LinkedIn)"
    btn = page.locator("button.jobs-apply-button, button[aria-label*='Easy Apply'], a[aria-label*='Easy Apply']").filter(
        has_text=re.compile("Easy Apply", re.I))
    if not btn.count():
        return _apply_linkedin_external(page, job, filler, auto_submit)
    btn.first.click()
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
        rep = filler.fill(page, f"{modal} >> nth=0")
        rep_all.filled += rep.filled
        rep_all.unresolved, rep_all.unresolved_required = rep.unresolved, rep.unresolved_required
        page.wait_for_timeout(600)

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
        root = page.locator(modal).first
        if not root.count():
            break
        errs = root.locator(".artdeco-inline-feedback--error, [role=alert], [id*='error']").filter(
            has_text=re.compile(r"\S"))
        msgs = [m.strip() for m in errs.all_inner_texts() if m.strip()][:5]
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
    drawer = page.locator("div[class*='chatbot_Drawer'], div[class*='chatbot_DrawerContentWrapper']")
    for _ in range(15):
        if not drawer.count() or not drawer.first.is_visible():
            break
        msgs = page.locator("li.botItem div.botMsg, div[class*='botMsg']")
        question = msgs.last.inner_text().strip() if msgs.count() else ""
        if not question:
            break
        chips = page.locator("div.chatbot_DrawerContentWrapper .ssrc__radio-btn-container, div[class*='chatbot'] .chipsContainer .chatbot_Chip")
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
            chips.nth(options.index(opt)).click()
        else:
            box = page.locator("div.textArea[contenteditable='true'], div[contenteditable='true']").last
            box.click()
            box.fill(ans) if box.evaluate("e => e.tagName") in ("INPUT", "TEXTAREA") else page.keyboard.type(ans)
        page.locator("div.sendMsg, div[class*='sendMsg'], button:has-text('Save')").last.click()
        page.wait_for_timeout(1800)

    body = page.inner_text("body")
    if re.search(r"successfully applied|applied to|You have successfully applied|Applied", body, re.I):
        return "applied", "applied on Naukri"
    return ask_human(job, None, "Couldn't confirm the Naukri application.")
