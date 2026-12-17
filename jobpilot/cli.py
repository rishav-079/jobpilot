from __future__ import annotations

import argparse
import csv
import random
import sys
import time
import webbrowser
from pathlib import Path

from rich.console import Console
from rich.table import Table

from jobpilot import config as C
from jobpilot.db import DB, row_to_job, STATUSES
from jobpilot.models import Job
from jobpilot.sources.base import is_excluded, location_ok

console = Console()
SITE_SOURCES = {"linkedin", "naukri"}
ALL_SOURCES = ["remotive", "remoteok", "himalayas", "arbeitnow", "weworkremotely", "jobicy", "wellfound", "greenhouse", "lever", "ashby", "linkedin", "naukri"]


def cmd_signup(args):
    from jobpilot.browser import Browser, LOGIN_URLS, is_logged_in, prefill_signup
    cfg = C.load_config()
    with Browser(cfg) as b:
        page = b.page()
        for site in args.sites:
            if is_logged_in(page, site):
                console.print(f"[green]{site}: already signed in.[/]")
                continue
            page.goto(LOGIN_URLS[site], wait_until="domcontentloaded")
            page.wait_for_timeout(3000)
            n = prefill_signup(page, cfg.get("profile", {}))
            console.print(f"[bold]{site}[/]: filled {n} field(s) with your name/email/phone.")
            console.print("  Now in the browser: choose a password, accept their terms if you agree, "
                          "and enter the email/SMS code. (Or sign in if you already have an account.)")
            if sys.stdin.isatty():
                input(f"  Press Enter here once you're signed in to {site}… ")
                ok = is_logged_in(b.ctx.new_page(), site)
            else:
                # No terminal to press Enter in: check in a background tab every 20 s (your tab is left alone).
                console.print(f"  Waiting up to 15 min for you to sign in to {site}…")
                checker, ok = b.ctx.new_page(), False
                for _ in range(45):
                    page.wait_for_timeout(20000)
                    if is_logged_in(checker, site):
                        ok = True
                        break
                checker.close()
            b.save_cookies()
            console.print(f"  [green]{site}: signed in, session saved.[/]" if ok else f"  [red]{site}: still not signed in.[/]")


# ---------------------------------------------------------------------------
def cmd_init(args):
    path = C.init_config(force=args.force)
    C.ensure_home()
    console.print(f"[green]Config ready:[/] {path}")
    console.print("Next: fill in [bold]profile[/], [bold]resume_pdf[/] and [bold]search.keywords[/], "
                  "then run [bold]jobpilot check[/].")


def cmd_check(args):
    cfg = C.load_config()
    probs = C.profile_problems(cfg)
    for p in probs:
        console.print(f"[red]✗[/] {p}")
    for w in C.profile_warnings(cfg):
        console.print(f"[yellow]![/] {w}")
    if cfg.get("resume_pdf") and Path(cfg["resume_pdf"]).exists():
        from jobpilot.resume import resume_text, find_skills
        text = resume_text(cfg["resume_pdf"])
        skills = find_skills(text, cfg["search"].get("skills"))
        console.print(f"[green]✓[/] resume read: {len(text)} characters")
        console.print(f"  skills found: {', '.join(sorted(skills)) or '(none — add search.skills)'}")
    from jobpilot.ai import AI
    ai = AI(cfg, "")
    if cfg.get("ai", {}).get("enabled", True):
        if ai.enabled:
            r = ai._call("Reply with ok.", {"type": "object", "properties": {"ok": {"type": "string"}},
                                            "required": ["ok"], "additionalProperties": False})
            console.print("[green]✓[/] Claude reachable" if r else f"[yellow]![/] Claude not working: {ai.error}")
        else:
            console.print(f"[yellow]![/] Claude disabled/unavailable ({ai.error or 'no SDK'}); "
                          "rule-based answers only")
    if not probs:
        console.print("[green]✓ Ready.[/]")


def cmd_login(args):
    from jobpilot.browser import Browser, LOGIN_URLS, is_logged_in
    cfg = C.load_config()
    with Browser(cfg) as b:
        page = b.page()
        if is_logged_in(page, args.site):
            console.print(f"[green]Already signed in to {args.site}.[/]")
            return
        page.goto(LOGIN_URLS[args.site])
        console.print(f"Sign in to {args.site} in the browser window (including any 2-step code).")
        if sys.stdin.isatty():
            input("Press Enter here once you're signed in… ")
            ok = is_logged_in(b.ctx.new_page(), args.site)
        else:
            console.print("Waiting up to 15 min (checked every 20 s in a background tab)…")
            checker, ok = b.ctx.new_page(), False
            for _ in range(45):
                page.wait_for_timeout(20000)
                if is_logged_in(checker, args.site):
                    ok = True
                    break
            checker.close()
        b.save_cookies()
        console.print(f"[green]Signed in. Session saved.[/]" if ok else "[red]Still not signed in.[/]")


# ---------------------------------------------------------------------------
def _resume_skills(cfg):
    from jobpilot.resume import resume_text, find_skills
    text = resume_text(cfg["resume_pdf"]) if cfg.get("resume_pdf") else ""
    return text, find_skills(text, cfg["search"].get("skills"))


def cmd_search(args):
    from jobpilot.sources import remote_boards, ats, linkedin
    from jobpilot.matcher import score_job
    cfg = C.load_config()
    s, src = cfg["search"], cfg["sources"]
    if not s.get("keywords"):
        sys.exit("Set search.keywords in config.yaml first.")
    wanted = args.sources.split(",") if args.sources else [k for k in ALL_SOURCES if _source_on(src.get(k))]
    found: list[Job] = []

    def run(name, fn):
        try:
            with console.status(f"Searching {name}…"):
                jobs = fn()
            console.print(f"  {name:<11} {len(jobs):>4} jobs")
            found.extend(jobs)
        except Exception as e:
            console.print(f"  [red]{name} failed:[/] {e}")

    simple = {"remotive": remote_boards.remotive, "remoteok": remote_boards.remoteok,
              "himalayas": remote_boards.himalayas, "arbeitnow": remote_boards.arbeitnow,
              "weworkremotely": remote_boards.weworkremotely, "jobicy": remote_boards.jobicy,
              "wellfound": remote_boards.wellfound}
    for name in wanted:
        if name in simple:
            run(name, lambda f=simple[name]: f(s))
        elif name in ("greenhouse", "lever", "ashby"):
            companies = (src.get(name) or {}).get("companies", []) if isinstance(src.get(name), dict) else (src.get(name) or [])
            run(name, lambda n=name, c=companies: getattr(ats, n)(c, s))
        elif name == "linkedin" and not s.get("remote_only", True):
            run(name, lambda: linkedin.search(s, src.get("linkedin") or {}))
    # LinkedIn's public search ignores the Remote filter, so remote-only LinkedIn
    # searches (and Naukri) run in the signed-in JobPilot browser.
    li_browser = "linkedin" in wanted and s.get("remote_only", True)
    if li_browser or "naukri" in wanted:
        from jobpilot.browser import Browser, is_logged_in
        from jobpilot.sources import naukri
        with Browser(cfg) as b:
            if li_browser:
                if is_logged_in(b.page(), "linkedin"):
                    run("linkedin", lambda: linkedin.search_signed_in(b, s, src.get("linkedin") or {}))
                else:
                    console.print("  [yellow]linkedin    skipped: sign in first (jobpilot login linkedin)[/]")
            if "naukri" in wanted:
                run("naukri", lambda: naukri.search(b, s, src.get("naukri") or {}))

    from jobpilot.scam import red_flags, lookalike_domain
    text, skills = _resume_skills(cfg)
    kept, scams = [], []
    for j in found:
        flags = red_flags(j) + (["look-alike company domain"] if lookalike_domain(j.apply_url or j.url, j.company) else [])
        if flags:
            scams.append((j, flags))
            continue
        if is_excluded(j.title, s.get("exclude_title_keywords")):
            continue
        if any(x.lower() in j.company.lower() for x in s.get("exclude_companies") or []):
            continue
        if not location_ok(j.location, s.get("eligible_locations")):
            continue
        j.score = score_job(j, skills, s)
        kept.append(j)
    board = [j for j in kept if j.source in ("himalayas", "weworkremotely", "jobicy", "remotive", "remoteok")]
    if board:
        from jobpilot.models import detect_ats
        from jobpilot.sources.resolve import find_original
        with console.status(f"Finding {len(board)} board job(s) on the companies' own application pages…"):
            for j in board:
                u = find_original(j.company, j.title)
                if u:
                    j.apply_url, j.ats = u, detect_ats(u)
    db = DB()
    added = db.upsert_jobs(kept)
    if scams:
        console.print(f"[red]Dropped {len(scams)} job(s) with scam red flags:[/]")
        for j, flags in scams[:15]:
            console.print(f"  [red]✗[/] {j.company} — {j.title} ({j.source}): {', '.join(flags)}")
    console.print(f"[green]{added} new job(s) saved[/] ({len(found)} found, duplicates/excluded dropped).")
    if args.ai and added:
        _ai_rank(cfg, db, text, limit=args.ai_limit)


def _source_on(v) -> bool:
    if isinstance(v, dict):
        return v.get("enabled", True) and (bool(v.get("companies")) or "companies" not in v)
    if isinstance(v, list):
        return bool(v)
    return bool(v)


def _ai_rank(cfg, db: DB, resume: str, limit: int):
    from jobpilot.ai import AI
    ai = AI(cfg, resume)
    if not ai.enabled:
        console.print(f"[yellow]Claude ranking skipped:[/] {ai.error or 'disabled'}")
        return
    rows = db.query(status=["new"], unscored_ai=True, min_score=cfg["search"].get("min_score", 0), limit=limit)
    with console.status(f"Ranking {len(rows)} job(s) with Claude…"):
        for r in rows:
            res = ai.score(row_to_job(r))
            if res:
                db.update(r["id"], ai_score=res[0], ai_reason=res[1])
    if ai.error:
        console.print(f"[yellow]{ai.error}[/]")
    console.print("[green]Ranking done.[/]")


def cmd_rank(args):
    cfg = C.load_config()
    text, _ = _resume_skills(cfg)
    _ai_rank(cfg, DB(), text, args.limit)


# ---------------------------------------------------------------------------
def _table(rows, title="Jobs"):
    t = Table(title=title, show_lines=False)
    for col in ("id", "score", "source", "company", "title", "location", "status"):
        t.add_column(col, overflow="fold", max_width=40 if col == "title" else 22)
    for r in rows:
        sc = f"{r['ai_score']}★" if r["ai_score"] is not None else f"{r['score']:.0f}"
        t.add_row(r["id"][:8], sc, r["source"], r["company"], r["title"], (r["location"] or "")[:22], r["status"])
    console.print(t)


def cmd_list(args):
    db = DB()
    rows = db.query(status=args.status.split(",") if args.status else ["new", "shortlisted", "needs_review"],
                    source=args.source.split(",") if args.source else None, min_score=args.min_score,
                    limit=args.limit)
    _table(rows)
    console.print("[dim]★ = Claude fit score. Open one: jobpilot show <id>[/]")


def cmd_show(args):
    r = DB().get(args.id)
    if not r:
        sys.exit("No such job id.")
    console.print(f"[bold]{r['title']}[/] — {r['company']}  ({r['source']}, {r['ats']})")
    console.print(f"{r['location']} | remote={bool(r['remote'])} | {r['salary']}")
    console.print(f"{r['apply_url']}")
    console.print(f"score {r['score']}  ai {r['ai_score']}  {r['ai_reason'] or ''}")
    console.print(f"status {r['status']}  {r['notes'] or ''}\n")
    console.print((r["description"] or "")[:3000])
    if args.open:
        webbrowser.open(r["url"])


def cmd_mark(args):
    db = DB()
    for jid in args.ids:
        r = db.get(jid)
        if r:
            db.set_status(r["id"], args.status, notes="marked manually")
    console.print(f"Marked {len(args.ids)} as {args.status}.")


def cmd_stats(args):
    t = Table(title="Applications")
    for c in ("source", "status", "count"):
        t.add_column(c)
    for r in DB().stats():
        t.add_row(r["source"], r["status"], str(r["n"]))
    console.print(t)


def cmd_export(args):
    db = DB()
    rows = db.conn.execute("SELECT id, source, company, title, location, status, score, ai_score, url, "
                           "applied_at, notes FROM jobs ORDER BY found_at DESC").fetchall()
    out = Path(args.out)
    with open(out, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(rows[0].keys() if rows else [])
        for r in rows:
            w.writerow(list(r))
    console.print(f"Wrote {len(rows)} rows to {out}")


# ---------------------------------------------------------------------------
def cmd_apply(args):
    from jobpilot.ai import AI
    from jobpilot.apply.formfill import Answerer, Filler, write_cover_letter_file
    from jobpilot.apply import sites
    from jobpilot.browser import Browser, is_logged_in

    cfg = C.load_config()
    probs = C.profile_problems(cfg)
    if probs:
        for p in probs:
            console.print(f"[red]✗[/] {p}")
        sys.exit("Fix config.yaml first (jobpilot check).")
    ap = cfg["apply"]
    auto = args.auto_submit or ap.get("mode") == "auto"
    sites.UNATTENDED = auto
    db = DB()
    if args.ids:
        rows = [db.get(i) for i in args.ids]
        rows = [r for r in rows if r]
    else:
        rows = db.query(status=["new", "shortlisted"], source=args.source.split(",") if args.source else None,
                        min_score=args.min_score if args.min_score is not None else cfg["search"].get("min_score", 40),
                        limit=args.limit)
    if not rows:
        console.print("Nothing to apply to. Run [bold]jobpilot search[/] or lower --min-score.")
        return
    _table(rows, title=f"Applying ({'AUTO-SUBMIT' if auto else 'review mode'})")
    if auto:
        console.print("[yellow]Auto-submit is on: complete forms will be sent without you looking at them.[/]")
    if not args.yes and input("Start? [y/N] ").strip().lower() != "y":
        return

    resume = _resume_skills(cfg)[0]
    ai = AI(cfg, resume)
    if not ai.enabled and cfg.get("ai", {}).get("enabled", True):
        console.print(f"[yellow]Claude unavailable ({ai.error or 'no SDK'}): using rule-based answers only.[/]")
    limits = ap.get("daily_limits") or {}
    delay = ap.get("delay_seconds") or [20, 60]
    checked_login: set[str] = set()
    himalayas_ok = False

    with Browser(cfg) as b:
        page = b.page()
        for i, r in enumerate(rows):
            job = row_to_job(r)
            kind = job.ats if job.ats in ("linkedin", "naukri") else "career"
            cap = limits.get(job.source if job.source in limits else kind)
            if cap is not None and db.applied_today(job.source) >= int(cap):
                console.print(f"[yellow]Daily limit for {job.source} reached ({cap}); skipping the rest.[/]")
                continue
            if "himalayas.app" in (job.apply_url or job.url):
                # Himalayas shows the company's apply link only to signed-in users
                if "himalayas" not in checked_login:
                    checked_login.add("himalayas")
                    himalayas_ok = is_logged_in(page, "himalayas")
                    if not himalayas_ok:
                        console.print("[yellow]Himalayas jobs kept queued: sign up/in first (jobpilot login himalayas).[/]")
                if not himalayas_ok:
                    continue
            if kind in ("linkedin", "naukri") and kind not in checked_login:
                if not is_logged_in(page, kind):
                    console.print(f"[red]Not signed in to {kind}. Run: jobpilot login {kind}[/]")
                    limits[job.source] = 0
                    continue
                checked_login.add(kind)

            console.rule(f"[{i + 1}/{len(rows)}] {job.title} — {job.company} ({job.source})")
            cover_cache: dict = {}

            def cover_text(job=job, cache=cover_cache):
                if "text" not in cache:
                    text = ai.cover_letter(job) if ai.enabled and cfg.get("cover_letter", {}).get("use_ai", True) else None
                    if not text and resume:
                        from jobpilot.tailor import cover_letter as tailored
                        text = tailored(job, cfg["profile"], resume)
                    if not text:
                        tpl = cfg.get("cover_letter", {}).get("template", "")
                        text = tpl.format(company=job.company, title=job.title,
                                          **{k: v for k, v in cfg["profile"].items() if isinstance(v, (str, int))}) if tpl else None
                    cache["text"] = text
                return cache["text"]

            def cover_path(job=job):
                t = cover_text()
                return write_cover_letter_file(t, C.HOME / "cover_letters" / f"{job.id}.txt") if t else None

            answerer = Answerer(cfg, ai if ai.enabled else None, job, cover_text)
            resume_pdf = cfg["resume_pdf"]
            if ap.get("tailor_resume", True) and kind != "naukri":
                try:
                    from jobpilot.resume_tailor import resume_for
                    resume_pdf = str(resume_for(job, C.HOME / "resume_data.yaml", C.HOME / "tailored_resumes") or resume_pdf)
                except Exception as e:
                    console.print(f"  [yellow]Tailored resume failed ({e}); using your original.[/]")
            filler = Filler(answerer, resume_pdf, cover_path)
            try:
                if job.source == "wellfound":
                    status, note = sites.apply_wellfound(page, job, filler, auto)
                elif kind == "linkedin":
                    status, note = sites.apply_linkedin(page, job, filler, auto)
                elif kind == "naukri":
                    status, note = sites.apply_naukri(page, job, filler, auto)
                else:
                    status, note = sites.apply_career_page(page, job, filler, auto)
            except KeyboardInterrupt:
                console.print("\nStopped.")
                break
            except sites.SiteDown as e:
                console.print(f"[yellow]{e}[/]")
                break
            except Exception as e:
                shot = C.HOME / "screenshots" / f"{job.id}.png"
                try:
                    page.screenshot(path=str(shot))
                except Exception:
                    pass
                status, note = "failed", f"{type(e).__name__}: {str(e)[:200]}"
            if auto and status in ("needs_review", "external", "failed") and (cfg.get("email", {}) or {}).get("auto_send"):
                from jobpilot import emailer
                if emailer.app_password():
                    try:
                        res = _email_application(job, cfg, db, resume_pdf, cover_text())
                        if res and res[0] == "applied":
                            status, note = res[0], res[1] + f" (site form: {note[:80]})"
                    except Exception as e:
                        note += f" | email failed: {e}"
            if auto and status == "needs_review":
                try:
                    cur = b.ctx.pages[-1]
                    shot = C.HOME / "screenshots" / f"{job.id}.png"
                    shot.parent.mkdir(parents=True, exist_ok=True)
                    cur.screenshot(path=str(shot), full_page=True)
                    note += f" | screenshot: {shot.name}"
                except Exception:
                    pass
            for extra in b.ctx.pages[1:]:  # tabs opened by "Apply" buttons
                try:
                    extra.close()
                except Exception:
                    pass
            db.set_status(job.id, status, note)
            color = {"applied": "green", "failed": "red", "needs_review": "yellow"}.get(status, "white")
            console.print(f"  → [{color}]{status}[/] {note}")
            if i < len(rows) - 1 and status == "applied":
                time.sleep(random.uniform(*delay))
    cmd_stats(args)


def _email_application(job, cfg, db, resume_pdf=None, body=None, send=True):
    """Apply by email if the post gives a company address. Returns (status, note) or None when there's no usable address."""
    from jobpilot import emailer
    from jobpilot.resume import resume_text
    addr, problem = emailer.find_apply_email(job)
    if not addr:
        return ("needs_review", problem) if problem else None
    if body is None:
        from jobpilot.tailor import cover_letter
        try:
            body = cover_letter(job, cfg["profile"], resume_text(cfg["resume_pdf"]))
        except Exception:
            body = None
    if not body:
        return None
    if resume_pdf is None:
        resume_pdf = cfg["resume_pdf"]
        try:
            from jobpilot.resume_tailor import resume_for
            resume_pdf = str(resume_for(job, C.HOME / "resume_data.yaml", C.HOME / "tailored_resumes") or resume_pdf)
        except Exception:
            pass
    msg = emailer.compose(job, cfg["profile"], body, addr, resume_pdf)
    if not send:
        path = emailer.save_copy(msg, job, "email_drafts")
        return "draft", f"draft for {addr}: {path}"
    em = cfg.get("email", {}) or {}
    cap = int(em.get("daily_limit", 15))
    sent_today = db.conn.execute("SELECT COUNT(*) FROM jobs WHERE status='applied' AND notes LIKE 'emailed%' "
                                 "AND applied_at LIKE ?", (__import__("datetime").date.today().isoformat() + "%",)).fetchone()[0]
    if sent_today >= cap:
        return None
    emailer.send(msg, cfg)
    emailer.save_copy(msg, job, "sent_emails")
    return "applied", f"emailed {addr} (tailored note + resume)"


def cmd_email_setup(args):
    import getpass
    from jobpilot import emailer
    cfg = C.load_config()
    user = (cfg.get("email", {}) or {}).get("smtp_user") or cfg["profile"]["email"]
    console.print(f"Emails will be sent from [bold]{user}[/] through Gmail.\n"
                  "1. Turn on 2-Step Verification for that Google account.\n"
                  "2. Create an app password at https://myaccount.google.com/apppasswords (name it JobPilot).\n"
                  "3. Paste the 16-letter app password below (it won't show while you type).\n"
                  "   This is NOT your Google password; you can revoke it any time on that page.")
    pw = getpass.getpass("App password: ").strip()
    if not pw:
        console.print("[red]Nothing entered; not saved.[/]")
        return
    emailer.save_app_password(pw)
    import smtplib, ssl
    try:
        with smtplib.SMTP_SSL("smtp.gmail.com", 465, context=ssl.create_default_context(), timeout=30) as s:
            s.login(user, emailer.app_password())
        console.print("[green]Gmail accepted it. JobPilot can now send applications by email.[/]")
    except Exception as e:
        console.print(f"[red]Gmail refused the login: {e}[/]")


def cmd_email(args):
    from jobpilot import emailer
    cfg = C.load_config()
    db = DB(C.HOME / "jobs.db")
    rows = db.query(status=["new", "shortlisted", "needs_review", "failed", "external"],
                    source=args.source.split(",") if args.source else None, limit=1000)
    t = Table("id", "company", "title", "to / problem", "result")
    sent = 0
    if args.send and not emailer.app_password():
        console.print("[red]Email sending isn't set up yet. Run: jobpilot email-setup[/]")
        return
    for r in rows:
        job = row_to_job(r)
        if is_excluded(job.title, cfg["search"].get("exclude_title_keywords", [])):
            continue
        if (r["score"] or 0) < args.min_score:   # only jobs that actually match your profile
            continue
        addr, problem = emailer.find_apply_email(job)
        if not addr and not problem:
            continue
        if not addr:
            t.add_row(job.id[:8], job.company[:20], job.title[:36], problem[:60], "[yellow]not emailed[/]")
            continue
        if args.send and sent >= args.limit:
            break
        try:
            res = _email_application(job, cfg, db, send=args.send)
        except Exception as e:
            res = ("failed", f"email failed: {e}")
        if res is None:
            t.add_row(job.id[:8], job.company[:20], job.title[:36], addr, "daily email limit reached")
            break
        status, note = res
        if status != "draft":
            db.set_status(job.id, status, note)
            sent += status == "applied"
            if status == "applied":
                time.sleep(random.uniform(20, 60))
        t.add_row(job.id[:8], job.company[:20], job.title[:36], addr, note[-70:])
    console.print(t)
    if not args.send:
        console.print(f"Drafts saved in {C.HOME / 'email_drafts'} (open the .eml files to read them). "
                      "Nothing was sent. Send with: jobpilot email --send")
    else:
        console.print(f"[green]{sent} application email(s) sent.[/] Copies in {C.HOME / 'sent_emails'}.")


def cmd_prefill(args):
    """Fill application forms but don't submit: you check them, solve any CAPTCHA and press Submit yourself."""
    from jobpilot.apply import sites
    from jobpilot.apply.formfill import Answerer, Filler, write_cover_letter_file
    from jobpilot.browser import Browser
    from jobpilot.resume import resume_text
    from jobpilot.tailor import cover_letter
    cfg = C.load_config()
    db = DB(C.HOME / "jobs.db")
    jobs = [row_to_job(r) for r in db.conn.execute("SELECT * FROM jobs").fetchall()
            if any(r["id"].startswith(x) for x in args.ids)]
    if not jobs:
        console.print("[red]No matching job ids.[/]")
        return
    resume = resume_text(cfg["resume_pdf"])
    with Browser(cfg, profile=args.profile) as b:
        for n, job in enumerate(jobs):
            page = b.page() if n == 0 else b.ctx.new_page()
            text = cover_letter(job, cfg["profile"], resume)
            answerer = Answerer(cfg, None, job, lambda t=text: t)
            pdf = cfg["resume_pdf"]
            try:
                from jobpilot.resume_tailor import resume_for
                pdf = str(resume_for(job, C.HOME / "resume_data.yaml", C.HOME / "tailored_resumes") or pdf)
            except Exception:
                pass
            filler = Filler(answerer, pdf, lambda j=job, t=text: write_cover_letter_file(t, C.HOME / "cover_letters" / f"{j.id}.txt"))
            page.goto(job.apply_url or job.url, wait_until="domcontentloaded")
            page.wait_for_timeout(3000)
            page = sites._open_form(page)
            root = sites._best_root(page)
            rep = filler.fill(page, root)
            page.wait_for_timeout(500)
            rep2 = filler.fill(page, root)
            left = rep2.unresolved_required or []
            console.print(f"[bold]{job.company} – {job.title}[/]: filled {rep.filled + rep2.filled} field(s)"
                          + (f"; still blank: {'; '.join(left)}" if left else ""))
        console.print("\n[green]Forms are filled in the browser window. Check them, tick the CAPTCHA and press Submit.[/]"
                      f"\nThe window stays open until you close it (or {args.minutes} min).")
        import time as _t
        end = _t.time() + args.minutes * 60
        while _t.time() < end and b.ctx.pages:
            try:
                b.ctx.pages[0].wait_for_timeout(3000)
            except Exception:
                break


# ---------------------------------------------------------------------------
def main(argv=None):
    ap = argparse.ArgumentParser(prog="jobpilot", description="Find remote jobs and fill out applications.")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("init", help="create config.yaml from the example")
    p.add_argument("--force", action="store_true")
    p.set_defaults(fn=cmd_init)

    sub.add_parser("check", help="validate config, resume and Claude access").set_defaults(fn=cmd_check)

    p = sub.add_parser("login", help="sign in to LinkedIn or Naukri once (session is saved)")
    p.add_argument("site", choices=["linkedin", "naukri", "himalayas", "weworkremotely", "wellfound"])
    p.set_defaults(fn=cmd_login)

    p = sub.add_parser("signup", help="open sign-up pages with your details filled in (you set the password)")
    p.add_argument("sites", nargs="+", choices=["weworkremotely", "wellfound", "himalayas"])
    p.set_defaults(fn=cmd_signup)

    p = sub.add_parser("prefill", help="fill forms for given job ids without submitting (you submit)")
    p.add_argument("ids", nargs="+")
    p.add_argument("--profile", default="browser-profile-2", help="separate browser profile so it can run alongside apply")
    p.add_argument("--minutes", type=int, default=45)
    p.set_defaults(fn=cmd_prefill)

    p = sub.add_parser("email-setup", help="let JobPilot send emails from your Gmail (uses an app password you create)")
    p.set_defaults(fn=cmd_email_setup)

    p = sub.add_parser("email", help="apply by email to jobs whose post gives a company address (drafts unless --send)")
    p.add_argument("--send", action="store_true", help="actually send (otherwise only writes drafts)")
    p.add_argument("--source")
    p.add_argument("--limit", type=int, default=15)
    p.add_argument("--min-score", type=float, default=50, help="skip poorly matching jobs (default 50)")
    p.set_defaults(fn=cmd_email)

    p = sub.add_parser("search", help="find jobs on all enabled sources")
    p.add_argument("--sources", help=f"comma list from: {','.join(ALL_SOURCES)}")
    p.add_argument("--ai", action="store_true", help="also rank new jobs with Claude")
    p.add_argument("--ai-limit", type=int, default=40)
    p.set_defaults(fn=cmd_search)

    p = sub.add_parser("rank", help="rank unranked jobs with Claude")
    p.add_argument("--limit", type=int, default=40)
    p.set_defaults(fn=cmd_rank)

    p = sub.add_parser("list", help="show jobs")
    p.add_argument("--status", help=f"comma list from: {','.join(STATUSES)}")
    p.add_argument("--source")
    p.add_argument("--min-score", type=float, default=0)
    p.add_argument("--limit", type=int, default=40)
    p.set_defaults(fn=cmd_list)

    p = sub.add_parser("show", help="show one job")
    p.add_argument("id")
    p.add_argument("--open", action="store_true", help="open in your browser")
    p.set_defaults(fn=cmd_show)

    p = sub.add_parser("apply", help="fill out (and optionally submit) applications")
    p.add_argument("ids", nargs="*", help="specific job ids (default: best-scoring new jobs)")
    p.add_argument("--source")
    p.add_argument("--min-score", type=float)
    p.add_argument("--limit", type=int, default=10)
    p.add_argument("--auto-submit", action="store_true", help="submit complete forms without review")
    p.add_argument("-y", "--yes", action="store_true", help="start without the Start? prompt (review mode still asks per job)")
    p.set_defaults(fn=cmd_apply)

    p = sub.add_parser("mark", help="set status of jobs manually")
    p.add_argument("status", choices=STATUSES)
    p.add_argument("ids", nargs="+")
    p.set_defaults(fn=cmd_mark)

    sub.add_parser("stats", help="counts by source and status").set_defaults(fn=cmd_stats)

    p = sub.add_parser("export", help="export the tracker to CSV")
    p.add_argument("--out", default="applications.csv")
    p.set_defaults(fn=cmd_export)

    args = ap.parse_args(argv)
    try:
        args.fn(args)
    except C.ConfigError as e:
        console.print(f"[red]{e}[/]")
        sys.exit(1)


if __name__ == "__main__":
    main()
