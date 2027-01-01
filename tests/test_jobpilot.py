"""Run with: python -m unittest discover -s tests"""
import tempfile
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import Thread

from jobpilot import autopilot, dashboard, matcher, pay, replies, searcher
from jobpilot.apply import sites
from jobpilot.apply.formfill import Answerer, Field
from jobpilot.db import DB
from jobpilot.models import Job
from jobpilot.sources import linkedin
from jobpilot.sources.base import parse_date, too_old

CFG = {"profile": {"first_name": "A", "last_name": "B", "notice_period_days": 30, "current_ctc": 1200000, "expected_ctc": 1400000,
                   "expected_ctc_abroad": 5550000, "portfolio_url": "https://me.example/", "country": "India", "years_experience": 1.5, "experience_domains": ["3D", "CGI", "visualization"]},
       "answers": {"portfolio|reel": "https://me.example/"}, "search": {"usd_inr": 92.4, "keywords": ["AI Video", "3D Artist"]}, "sources": {}}


def job(**k):
    return Job(**{"source": "x", "title": "3D Artist", "company": "Acme Studio", "url": "https://acme.example/1", "location": "India", **k})


def yesno(q):
    return Field(key="1", kind="radio", label=q, options=[{"label": "Yes"}, {"label": "No"}])


class Pay(unittest.TestCase):
    def test_reads_real_formats(self):
        for text, low, high in [("$120k – $200k", 110.9, 184.8), ("₹24L–₹48L", 24, 48), ("Salary: ₹6,00,000 per annum (6 LPA)", 6, 6),
                                ("₹30,000–₹35,000 per month", 3.6, 4.2), ("$30-$50 / hour", 57.7, 96.1), ("8-12 LPA", 8, 12),
                                ("₹70,000–₹1,50,000 per month", 8.4, 18)]:
            with self.subTest(text):
                self.assertEqual(pay.to_lpa(text, 92.4), (low, high))

    def test_ignores_money_that_is_not_pay(self):
        for text in ("2.0% – 2.0%", "No equity", "We raised $25M in funding", "We manage $500 million", "customers save $40,000"):
            with self.subTest(text):
                self.assertIsNone(pay.to_lpa(text, trusted=False))


class Ranking(unittest.TestCase):
    S = {"keywords": ["3D Artist"], "target_lpa": 50, "min_lpa": 12, "usd_inr": 92.4, "skills": ["blender"]}

    def score(self, **k):
        return matcher.explain(job(**k), {"blender"}, self.S)

    def test_pay_and_place_change_the_order(self):
        plain = self.score(description="We use blender.")[0]
        self.assertGreater(self.score(description="We use blender.", salary="$60k-$80k")[0], plain)
        self.assertLess(self.score(description="We use blender.", salary="₹20,000 per month")[0], plain)
        s, why = self.score(description="We use blender. You must be based in the US.")
        self.assertLess(s, plain)
        self.assertIn("probably can't hire from India", why)
        self.assertLess(self.score(location="United States", description="blender")[0], plain)
        self.assertEqual(self.score(location="Worldwide", description="We use blender.")[0], plain)

    def test_too_senior_moves_down(self):
        self.assertEqual(matcher.years_required("5+ years of experience in 3D"), 5)
        self.assertEqual(matcher.years_required("Experience: 1–3 Years"), 1)
        self.assertIsNone(matcher.years_required("We are 10 years old"))
        self.assertLess(self.score(description="blender, 6+ years of experience")[0], self.score(description="blender")[0])

    def test_old_posts_move_down(self):
        ago = lambda d: (datetime.now(timezone.utc) - timedelta(days=d)).isoformat()
        self.assertGreater(self.score(posted_at=ago(1))[0], self.score(posted_at=ago(25))[0])


class Answers(unittest.TestCase):
    def test_lowest_pay_stays_private(self):
        from jobpilot.ai import AI
        cfg = {**CFG, "profile": {**CFG["profile"], "expected_ctc_min": 1234567}}
        text = AI(cfg, "resume").system[0]["text"]
        self.assertIn("1400000", text)
        self.assertNotIn("1234567", text)

    def ask(self, f, **k):
        return Answerer(CFG, None, job(**k)).answer(f)

    def test_notice_period_is_never_hidden(self):
        self.assertEqual(self.ask(yesno("We must fill this position urgently. Can you start immediately?")), "No")
        self.assertIn("30-day", self.ask(Field(key="1", kind="text", label="Are you available to join immediately?")))

    def test_yes_no_portfolio_question_gets_yes(self):
        self.assertEqual(self.ask(yesno("Do you have a portfolio of AI-generated reels that you can share?")), "Yes")
        self.assertEqual(self.ask(Field(key="1", kind="text", label="Portfolio link")), "https://me.example/")

    def test_legal_choices_are_left_to_you(self):
        for q in ("I agree to the arbitration agreement", "Do you accept our AI policy?", "Do you agree to a 2 year service bond?"):
            self.assertIsNone(self.ask(yesno(q)), q)

    def test_salary_fits_the_country(self):
        exp = Field(key="1", kind="text", label="Expected salary")
        self.assertEqual(self.ask(exp), "1400000")
        self.assertIn("USD 60,000", self.ask(exp, location="United States"))
        self.assertIn("USD 60,000", self.ask(exp, location="Anywhere", salary="$120k – $200k"))
        self.assertEqual(self.ask(Field(key="1", kind="number", label="Expected salary (USD)"), location="Anywhere"), "60000")
        self.assertEqual(self.ask(Field(key="1", kind="text", label="Expected CTC in lakhs")), "14")


class Levels(unittest.TestCase):
    def test_a_post_with_junior_and_senior_roles(self):
        from jobpilot.matcher import years_required
        self.assertEqual(years_required("Position 1: Junior 3D Artist - 1 to 2 years of experience.\nPosition 2: Senior 3D Artist - 4 to 5 years of experience."), 1)
        self.assertEqual(years_required("Senior 3D Artist - 4 to 5 years of experience."), 4)
        self.assertEqual(years_required("You will guide junior artists. 5+ years of experience in Blender."), 5)


class OneJobAnswers(unittest.TestCase):
    def test_a_yes_for_one_job_stays_with_that_job(self):
        f = Field(key="1", kind="select", label="Open to unpaid sample test? *", options=[{"label": "Yes"}, {"label": "No"}])
        a = job()
        cfg = {**CFG, "job_answers": {a.id: {"open to unpaid sample test": "Yes"}}}
        self.assertEqual(Answerer(cfg, None, a).answer(f), "Yes")
        b = job(); b.id = "another-job"
        self.assertIsNone(Answerer(cfg, None, b).answer(f))


class MonthlyPay(unittest.TestCase):
    def ask(self, q, kind="input"):
        return Answerer(CFG, None, job()).answer(Field(key="1", kind=kind, label=q))

    def test_monthly_is_never_the_yearly_figure(self):
        self.assertEqual(self.ask("What is your Monthly salary expectation? *"), "116667 per month")
        self.assertEqual(self.ask("What is your current or Last drawn Monthly salary? *"), "100000 per month")
        self.assertEqual(self.ask("What is your monthly salary?*"), "100000 per month")
        self.assertEqual(self.ask("What is your salary expectation?"), self.ask("Salary expectation"))
        self.assertEqual(self.ask("Expected monthly salary", "number"), "116667")
        self.assertIsNone(self.ask("Current monthly in-hand salary"))
        self.assertEqual(self.ask("Current salary"), "1200000")

    def test_how_soon_can_you_join(self):
        self.assertEqual(self.ask("How soon you can able to join with us? *"), "30 days")


class RealForm(unittest.TestCase):
    """Fills a small form in a real (hidden) browser."""
    HTML = """<form><label for=n>Full Name: *</label><input id=n required>
      <label for=c>CTC in Lakh: *</label><input id=c type=number required>
      <div>Resume: *<div><input type=file id=f name=field9><label>Choose file</label></div></div>
      <input type=checkbox id=t><label for=t>I agree to the terms and conditions &amp; privacy policy</label></form>"""

    def fill(self, html):
        from playwright.sync_api import sync_playwright
        from jobpilot.apply.formfill import Filler
        with tempfile.TemporaryDirectory() as d, sync_playwright() as p:
            cv = Path(d) / "cv.pdf"
            cv.write_bytes(b"%PDF-1.4")
            try:
                b = p.chromium.launch(channel="chrome", headless=True)
            except Exception as e:
                self.skipTest(f"no Chrome here: {type(e).__name__}")
            page = b.new_page()
            page.set_content(html)
            rep = Filler(Answerer(CFG, None, job()), str(cv), lambda: None).fill(page)
            got = page.evaluate("[document.querySelector('#f')?.files.length, document.querySelector('#t')?.checked, document.querySelector('#c')?.value]")
            b.close()
            return rep, got

    def test_attaches_resume_and_leaves_terms_to_you(self):
        rep, (files, ticked, ctc) = self.fill(self.HTML)
        self.assertEqual((files, ticked, ctc), (1, False, "12"))
        self.assertTrue(any("terms" in x for x in rep.unresolved), rep.unresolved)

    def test_old_answers_are_checked_before_sending(self):
        from playwright.sync_api import sync_playwright
        from jobpilot.apply.formfill import Filler
        html = """<form><fieldset><legend>Can you start immediately?</legend><input type=radio name=s id=y checked><label for=y>Yes</label>
          <input type=radio name=s id=n><label for=n>No</label></fieldset>
          <label for=k>Expected CTC in Lakh</label><input id=k value=3>
          <fieldset><legend>Have you run Meta ads?</legend><input type=radio name=m id=my checked><label for=my>Yes</label>
          <input type=radio name=m id=mn><label for=mn>No</label></fieldset></form>"""
        with sync_playwright() as p:
            try:
                b = p.chromium.launch(channel="chrome", headless=True)
            except Exception as e:
                self.skipTest(f"no Chrome here: {type(e).__name__}")
            page = b.new_page(); page.set_content(html)
            f = Filler(Answerer(CFG, None, job()), "", lambda: None); f.sending = True
            rep = f.fill(page)
            got = page.evaluate("[document.querySelector('#n').checked, document.querySelector('#k').value]")
            b.close()
        self.assertEqual(got, [True, "14"])
        self.assertEqual(len(rep.must_check), 1)
        self.assertIn("Meta ads", rep.must_check[0])

    def test_whole_number_boxes_round_down(self):
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            try:
                b = p.chromium.launch(channel="chrome", headless=True)
            except Exception as e:
                self.skipTest(f"no Chrome here: {type(e).__name__}")
            page = b.new_page()
            page.set_content("<form><label for=y>Years of work experience with Blender?*</label><input id=y value=1.5><p>Invalid input</p><label for=c>Expected CTC</label><input id=c value=14.5></form>")
            did = sites.whole_numbers(page, "form"); got = [page.input_value("#y"), page.input_value("#c")]
            page.set_content("<form><label for=y>Years of experience?*</label><input id=y value=1.5></form>")
            left = sites.whole_numbers(page, "form"); b.close()
        self.assertEqual((did, got, left), (True, ["1", "14.5"], False))

    def test_a_second_check_keeps_the_ai_portfolio(self):
        from playwright.sync_api import sync_playwright
        from jobpilot.apply.formfill import Filler
        cfg = {**CFG, "profile": {**CFG["profile"], "portfolio_url": "https://me.example/", "ai_portfolio_url": "https://ai.example/"}}
        j = job(); j.title = "AI Animator"
        with sync_playwright() as p:
            try:
                b = p.chromium.launch(channel="chrome", headless=True)
            except Exception as e:
                self.skipTest(f"no Chrome here: {type(e).__name__}")
            page = b.new_page(); page.set_content("<form><label for=p>Portfolio Link(s) *</label><textarea id=p></textarea></form>")
            f = Filler(Answerer(cfg, None, j), "", lambda: None); f.sending = True
            f.fill(page); f.fill(page)
            got = page.input_value("#p"); b.close()
        self.assertIn("https://ai.example/", got); self.assertIn("https://me.example/", got)

    def test_says_so_when_the_resume_is_missing(self):
        rep, _ = self.fill("<form><label for=f>Portfolio images</label><input type=file id=f></form>")
        self.assertIn("Resume (not attached)", rep.unresolved_required)


class OptionsThatShareOneLabel(unittest.TestCase):
    def test_visible_text_tells_them_apart(self):
        """LinkedIn gives every disability option the hidden label "Disability"; only the text beside it differs."""
        from playwright.sync_api import sync_playwright
        from jobpilot.apply.formfill import collect
        rows = [("Yes, I have one", ""), ("No, I do not have one", "checked"), ("I do not want to answer", "")]
        html = "<form><fieldset><span id=q>Disability</span>" + "".join(
            f"<div><div><div><input type=radio name=d aria-labelledby=q {c}></div><p>{t}</p></div></div>" for t, c in rows) + "</fieldset></form>"
        with sync_playwright() as p:
            try:
                b = p.chromium.launch(channel="chrome", headless=True)
            except Exception as e:
                self.skipTest(f"no Chrome here: {type(e).__name__}")
            page = b.new_page(); page.set_content(html)
            f = [x for x in collect(page, "form") if x.kind == "radio"][0]
            b.close()
        self.assertEqual(f.option_labels, [t for t, _ in rows])
        self.assertEqual(f.value, "No, I do not have one")
        self.assertEqual(f.label, "Disability")


class SubmitForReal(unittest.TestCase):
    """A practice job form on this computer: JobPilot must upload the resume and send it, or stop when terms need you."""
    def apply(self, extra=""):
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        from playwright.sync_api import sync_playwright
        from jobpilot.apply.formfill import Filler
        got = []
        html = f"""<form method=post enctype=multipart/form-data><label for=n>Full Name *</label><input id=n name=n required>
          <label for=e>Email *</label><input id=e type=email name=e><div>Resume *<input type=file id=f name=field9><label>Choose file</label></div>
          {extra}<button type=submit>Apply</button></form>"""

        class H(BaseHTTPRequestHandler):
            def reply(self, body):
                self.send_response(200); self.send_header("Content-Type", "text/html"); self.end_headers(); self.wfile.write(body.encode())
            def do_GET(self): self.reply(html)
            def do_POST(self):
                got.append(self.rfile.read(int(self.headers["Content-Length"]))); self.reply("Thank you for applying!")
            def log_message(self, *a): pass
        srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close); self.addCleanup(srv.shutdown)
        cfg = {**CFG, "profile": {**CFG["profile"], "email": "a@b.example"}}
        old, sites.UNATTENDED = sites.UNATTENDED, True
        self.addCleanup(setattr, sites, "UNATTENDED", old)
        with tempfile.TemporaryDirectory() as d, sync_playwright() as p:
            cv = Path(d) / "My_Resume.pdf"
            cv.write_bytes(b"%PDF-1.4 my resume")
            try:
                b = p.chromium.launch(channel="chrome", headless=True)
            except Exception as e:
                self.skipTest(f"no Chrome here: {type(e).__name__}")
            page = b.new_page()
            page.goto(f"http://127.0.0.1:{srv.server_port}/")
            j = job()
            result = sites._fill_and_submit(page, j, Filler(Answerer(cfg, None, j), str(cv), lambda: None), True)
            b.close()
        return result, got

    def test_uploads_resume_and_submits(self):
        (status, note), got = self.apply()
        self.assertEqual(status, "applied", note)
        self.assertEqual(len(got), 1)   # sent exactly once
        self.assertIn(b"My_Resume.pdf", got[0]); self.assertIn(b"%PDF-1.4 my resume", got[0]); self.assertIn(b"a@b.example", got[0])

    def test_waits_while_the_site_is_still_sending(self):
        slow = """<script>addEventListener('submit', e => { e.preventDefault(); const b = document.querySelector('button[type=submit]');
          b.disabled = true; b.innerText = 'Submitting...'; setTimeout(() => { document.body.innerHTML = 'Application Received! Thank you for applying.' }, 5000) })</script>"""
        (status, note), _ = self.apply(slow)
        self.assertEqual(status, "applied", note)

    def test_stops_when_terms_need_you(self):
        (status, note), got = self.apply("<input type=checkbox id=t><label for=t>I agree to the terms and conditions</label>")
        self.assertEqual((status, got), ("needs_review", []))
        self.assertIn("terms", note)


class LinkedInResume(unittest.TestCase):
    HTML = """<dialog open><div class=card><input type=radio name=r checked><p>PDF</p><p>Old_Immediate_Joiners.pdf</p></div>
      <div id=list></div><button onclick="document.querySelector('#f').click()">Upload resume</button></dialog>
      <input type=file id=f style="display:none" onchange="{js}">"""
    OK = "document.querySelector('#list').innerHTML='<div class=card><input type=radio name=r checked><p>'+this.files[0].name+'</p></div>'"

    def go(self, js):
        from playwright.sync_api import sync_playwright
        with tempfile.TemporaryDirectory() as d, sync_playwright() as p:
            cv = Path(d) / "Resume_Acme.pdf"; cv.write_bytes(b"%PDF-1.4")
            try:
                b = p.chromium.launch(channel="chrome", headless=True)
            except Exception as e:
                self.skipTest(f"no Chrome here: {type(e).__name__}")
            page = b.new_page(); page.set_content(self.HTML.format(js=js))
            real = page.wait_for_timeout
            page.wait_for_timeout = lambda ms: real(min(ms, 40))
            got = sites.linkedin_resume(page, "dialog[open]", str(cv))
            b.close()
        return got

    def test_replaces_the_old_resume(self):
        self.assertTrue(self.go(self.OK))

    def test_does_not_follow_the_company(self):
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            try:
                b = p.chromium.launch(channel="chrome", headless=True)
            except Exception as e:
                self.skipTest(f"no Chrome here: {type(e).__name__}")
            page = b.new_page()
            page.set_content("""<dialog open><input type=checkbox id=a checked style="opacity:0;position:absolute;pointer-events:none">
              <label for=a>Follow Acme to stay up to date with their page</label></dialog>""")
            sites.unfollow(page, "dialog[open]")
            self.assertFalse(page.evaluate("document.querySelector('#a').checked"))
            b.close()

    def test_reports_a_failed_upload(self):
        self.assertIs(self.go(""), False)


class BadFit(unittest.TestCase):
    def why(self, text, title="3D Artist"):
        from types import SimpleNamespace as NS
        cfg = {"search": {"min_lpa": 12}, "profile": {"notice_period_days": 30}}
        j = job(); j.title, j.description, j.salary = title, text, ""
        return sites.bad_fit(j, NS(answerer=NS(cfg=cfg)))

    def test_low_pay_and_immediate_joiners(self):
        self.assertIn("5 LPA", self.why("Salary: ₹3–5 LPA + performance bonus"))
        self.assertIn("immediately", self.why("Immediate Joiners Only"))
        self.assertEqual(self.why("Salary: ₹10–18 LPA. Blender and After Effects."), "")


class GoogleForm(unittest.TestCase):
    HTML = """<div role=listitem><div role=heading>Name *</div><input type=text></div>
      <div role=listitem><div role=heading>How Many years of Experience do you have in 3D visualization, CGI *</div><input type=text id=yrs></div>
      <div role=listitem><div role=heading>Can you join immediately? *</div><div role=radio aria-label=Yes aria-checked=true>Yes</div>
        <div role=radio aria-label=No aria-checked=false onclick="this.setAttribute('aria-checked','true');this.previousElementSibling.setAttribute('aria-checked','false')">No</div></div>
      {extra}<div role=button onclick="document.body.innerHTML=(window.sent=document.querySelector('[aria-checked=true]').ariaLabel+document.querySelector('input').value+' '+document.querySelector('#yrs').value)+' Your response has been recorded.'">Submit</div>"""

    def go(self, extra=""):
        from playwright.sync_api import sync_playwright
        from jobpilot.apply.formfill import Filler
        old, sites.UNATTENDED = sites.UNATTENDED, True
        self.addCleanup(setattr, sites, "UNATTENDED", old)
        import jobpilot.config as C
        home, tmp = C.HOME, tempfile.TemporaryDirectory()
        C.HOME = Path(tmp.name); self.addCleanup(tmp.cleanup); self.addCleanup(setattr, C, "HOME", home)
        with sync_playwright() as p:
            try:
                b = p.chromium.launch(channel="chrome", headless=True)
            except Exception as e:
                self.skipTest(f"no Chrome here: {type(e).__name__}")
            page = b.new_page(); page.set_content(self.HTML.format(extra=extra))
            res = sites.apply_google_form(page, job(), Filler(Answerer(CFG, None, job()), "/x/cv.pdf", lambda: None), True)
            sent = page.evaluate("window.sent || ''")
            b.close()
        return res, sent

    def test_sends_with_true_answers(self):
        (status, note), sent = self.go()
        self.assertEqual((status, sent), ("applied", "NoA B 1.5"), note)

    def test_stops_on_a_question_it_cannot_answer(self):
        (status, note), sent = self.go("<div role=listitem><div role=heading>Have you managed a team of ten? *</div><div role=radio aria-label=Yes>Yes</div><div role=radio aria-label=No>No</div></div>")
        self.assertEqual((status, sent), ("needs_review", ""))


class Search(unittest.TestCase):
    def test_one_broken_site_does_not_stop_the_rest(self):
        def boom():
            raise RuntimeError("down")
        found, health = searcher.collect({"good": lambda: [job()], "bad": boom})
        self.assertEqual(len(found), 1)
        self.assertIn("FAILED", health["bad"])

    def test_rotation_reaches_every_keyword(self):
        kws = [str(i) for i in range(25)]
        self.assertEqual(set(kws), {k for d in range(25) for k in searcher.rotate(kws, 10, d)})
        self.assertEqual(searcher.rotate(["a"], 10), ["a"])

    def test_linkedin_card_with_repeated_title(self):
        for lines in (["Builder", "Builder", "Skit.ai", "Bengaluru (On-site)"], ["Builder (Verified job)", "Builder", "Skit.ai", "Bengaluru (On-site)"],
                      ["Selected, Builder", "Builder", "Skit.ai", "Bengaluru (On-site)"]):
            self.assertEqual(linkedin._parse_card(lines)[:2], ("Builder", "Skit.ai"))
        self.assertIsNone(linkedin._parse_card(["Builder", "Builder (Verified job)", "Bengaluru (On-site)"]))

    def test_rss_dates(self):
        self.assertEqual(parse_date("Wed, 30 Dec 2026 19:11:10 +0000").day, 30)
        self.assertTrue(too_old("Mon, 06 Jan 2020 10:00:00 +0000", 30))


class Tracker(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.db = DB(Path(self.dir.name) / "t.db")
        self.addCleanup(self.db.conn.close)

    def test_same_job_on_two_sites_is_saved_once(self):
        self.assertEqual(self.db.upsert_jobs([job(), job(source="y", url="https://other.example/9")]), 1)

    def test_viewed_never_hides_an_interview(self):
        j = job(); self.db.upsert_jobs([j])
        self.db.set_outcome(j.id, "interview"); self.db.set_outcome(j.id, "viewed")
        self.assertEqual(self.db.get(j.id)["outcome"], "interview")

    def test_replies(self):
        j = job(company="Example Academy"); self.db.upsert_jobs([j]); self.db.set_status(j.id, "applied")
        mail = lambda s, frm, b="": {"subject": s, "sender": frm, "body": b, "date": "2026-12-21T18:58:24+00:00"}
        need = replies.apply_mails(self.db, [
            mail("Your application to Example Academy was accepted!", "Shilpa via Wellfound <no-reply@remail.wellfound.com>"),
            mail("Your application has been successfully approved", "HDFC via GioConnect <info@gioconnect.in>", "Hdfc Credit Card"),
            mail("Your Profile Has Been Shortlisted - Details Required", "Crestview <alerts@jobs.shine.com>"),
            mail("Asha, your application was sent to Example Labs", "LinkedIn <jobs-noreply@linkedin.com>")])
        self.assertEqual([n["company"] for n in need], ["Example Academy"])
        self.assertEqual(self.db.get(j.id)["outcome"], "interview")
        self.assertEqual(replies.classify("LinkedIn <jobs-noreply@linkedin.com>", "Your application was viewed by Example Spaces"), "viewed")
        self.assertEqual(replies.classify("LinkedIn <jobs-noreply@linkedin.com>", "Your application to Designer at ExampleCo", "Your update from ExampleCo"), "rejected")

    def test_page_escapes_job_text(self):
        j = job(title="<script>alert(1)</script>", url="javascript:alert(1)", score=90); self.db.upsert_jobs([j])
        page = dashboard.render(self.db, CFG, "tok")
        self.assertNotIn("<script>alert", page)
        self.assertNotIn('href="javascript', page)


class Server(unittest.TestCase):
    def test_needs_the_token_and_the_right_host(self):
        srv, app = dashboard.make_server(CFG, 0)
        Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close); self.addCleanup(srv.shutdown)
        base = f"http://127.0.0.1:{srv.server_port}/"

        def code(url, data=None, **headers):
            try:
                return urllib.request.urlopen(urllib.request.Request(url, data=data, headers=headers), timeout=10).status
            except urllib.error.HTTPError as e:
                return e.code
        self.assertEqual(code(base), 403)
        self.assertEqual(code(base + "?token=%C3%A9"), 403)
        self.assertEqual(code(base + f"?token={app.token}"), 200)
        self.assertEqual(code(base + f"?token={app.token}", Host="evil.example"), 403)
        self.assertEqual(code(base + "do", urllib.parse.urlencode({"act": "daily"}).encode()), 403)


class Submit(unittest.TestCase):
    class Page:
        def __init__(self, texts): self.texts, self.url = texts, "https://f.example"
        def inner_text(self, *_a, **_k): return self.texts[0] if len(self.texts) == 1 else self.texts.pop(0)
        def wait_for_timeout(self, _): time.sleep(0.01)

    def watch(self, *texts):
        return sites.watch_for_submit(type("Ctx", (), {"pages": [self.Page(list(texts))]})(), 0.005)

    def test_only_a_new_confirmation_counts(self):
        self.assertTrue(self.watch("form", "form", "Thank you for applying"))
        self.assertFalse(self.watch("form"))
        self.assertFalse(self.watch("Thank you for your interest in us. Fill the form"))


class Schedule(unittest.TestCase):
    def test_plist(self):
        p = autopilot.plist(9, 30)
        self.assertEqual(p["StartCalendarInterval"], {"Hour": 9, "Minute": 30})
        self.assertEqual(p["ProgramArguments"][-3:], ["-m", "jobpilot", "daily"])


class YearsWithoutTheWordExperience(unittest.TestCase):
    def test_minimum_years(self):
        from jobpilot.matcher import years_required
        self.assertEqual(years_required("Minimum 3+ years creating high-end composites for live-action feature films."), 3)
        self.assertEqual(years_required("You have at least 3+ years in games."), 3)
        for t in ("You must be at least 18 years old.", "Minimum 4 years degree in arts", "We have been here for the past 10 years."):
            self.assertIsNone(years_required(t), t)

    def test_the_companys_own_years_dont_count(self):
        from jobpilot.matcher import years_required
        for t in ("With over 15 years of experience, Expression 360 is a full-spectrum creative agency.",
                  "With more than 20 years of experience, we deliver events.", "Our team has over 12 years of experience in film."):
            self.assertIsNone(years_required(t), t)
        for t, n in (("Designers with over 5 years of experience, please apply.", 5), ("You have 4+ years of experience in Blender.", 4),
                     ("With 6 years of experience, you are ready to lead.", 6),
                     ("With over 15 years of experience, Acme Ltd is growing. You need 3+ years of experience.", 3)):
            self.assertEqual(years_required(t), n, t)


if __name__ == "__main__":
    unittest.main()
