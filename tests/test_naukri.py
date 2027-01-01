"""Naukri: the right pay for Indian cities, and "sent" only when Naukri says so."""
import json
import tempfile
import unittest
from pathlib import Path
from threading import Thread
from unittest import mock

import jobpilot.config as config
from jobpilot.apply import sites
from jobpilot.apply.formfill import Answerer, Field, Filler
from jobpilot.models import Job

CFG = {"profile": {"country": "India", "current_ctc": 1200000, "expected_ctc": 3000000, "expected_ctc_min": 2700000,
                   "expected_ctc_abroad": 6000000, "notice_period_days": 30, "years_experience": 1.5, "willing_to_relocate": True, "skill_years": {"blender": 1.5}},
       "answers": {}, "search": {}}


def job(location="Mumbai", source="naukri", url="https://www.naukri.com/job-listings-x-1"):
    return Job(source=source, title="3D Artist", company="Test Studio", url=url, location=location, description="Blender")


class PayByPlace(unittest.TestCase):
    Q = "What is your expected CTC in Lakhs per annum?"

    def says(self, j, q=Q):
        return Answerer(CFG, None, j).answer(Field(key="", kind="text", label=q))

    def test_indian_cities_get_the_indian_number(self):
        for place in ("Mumbai", "Mumbai (All Areas)", "Hyderabad(Madhapur)", "Pune(Magarpatta)", "Ulhasnagar, Kalyan, Dombivali", "Bengaluru", "Remote", ""):
            self.assertEqual(self.says(job(place)), "30", place)
        self.assertEqual(self.says(job("Delhi NCR", "linkedin", "https://www.linkedin.com/jobs/view/1")), "30")

    def test_foreign_places_still_get_the_foreign_number(self):
        for place in ("San Francisco, CA", "London, United Kingdom", "Dubai", "United Arab Emirates"):
            self.assertEqual(self.says(job(place, "linkedin", "https://www.linkedin.com/jobs/view/1")), "60", place)
        self.assertEqual(self.says(job("Dubai")), "60")

    def test_lowest_pay_is_never_given(self):
        for q in (self.Q, "Expected CTC", "Minimum salary you would accept?", "What is the lowest salary you will accept?"):
            self.assertNotRegex(str(self.says(job(), q)), r"27|2\.25|225000")


class NaukriApply(unittest.TestCase):
    PAGE = """<h1>3D Artist</h1><p>Jobs you Applied to last week</p><button id=apply-button onclick="go()">Apply</button>
      <div class=chatbot_DrawerContentWrapper id=d style="display:none"><ul><li class=botItem><div class=botMsg id=m></div></li></ul>
      <div class=textArea contenteditable=true id=t style="min-height:20px;border:1px solid"></div><div class=sendMsg onclick="next()">Save</div></div>
      <script>const Q=%s, OK=%s; let i=0; window.given=[];
      function done(){d.style.display='none'; if(OK){document.body.innerHTML='Applied to "3D Artist"'}}
      function go(){ if(!Q.length) return done(); d.style.display='block'; m.innerText=Q[0] }
      function next(){ given.push(t.innerText); t.innerText=''; i++; if(i<Q.length) m.innerText=Q[i]; else done() }</script>"""

    def run_it(self, questions, ok=True):
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        from playwright.sync_api import sync_playwright
        html = self.PAGE % (json.dumps(questions), json.dumps(ok))

        class H(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200); self.send_header("Content-Type", "text/html"); self.end_headers(); self.wfile.write(html.encode())
            def log_message(self, *a): pass
        srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close); self.addCleanup(srv.shutdown)
        with tempfile.TemporaryDirectory() as d, mock.patch.object(config, "HOME", Path(d)), mock.patch.object(sites, "UNATTENDED", True), sync_playwright() as p:
            try:
                b = p.chromium.launch(channel="chrome", headless=True)
            except Exception as e:
                self.skipTest(f"no Chrome here: {type(e).__name__}")
            j = job(url=f"http://127.0.0.1:{srv.server_port}/")
            result = sites.apply_naukri(b.new_page(), j, Filler(Answerer(CFG, None, j), "", lambda: None), True)
            b.close()
            f = Path(d) / "answers" / f"{j.id}.json"
            return result, (json.loads(f.read_text())["answers"] if f.exists() else {})

    def test_answers_questions_keeps_a_copy_and_confirms(self):
        (status, note), said = self.run_it(["What is your expected CTC in Lakhs per annum?", "How many years of experience do you have in Blender?"])
        self.assertEqual(status, "applied", note)
        self.assertEqual(list(said.values()), ["30", "1.5"])

    def test_the_word_applied_elsewhere_is_not_proof(self):
        (status, note), _ = self.run_it([], ok=False)
        self.assertEqual(status, "needs_review", note)

    def test_stops_at_a_question_only_you_can_answer(self):
        (status, note), _ = self.run_it(["What is your date of birth?"])
        self.assertEqual(status, "needs_review")
        self.assertIn("date of birth", note)

    def test_picks_from_a_yes_no_list(self):
        """Naukri's real Yes/No layout: Save stays off until one is chosen, and the typing box is hidden."""
        self.PAGE = """<button id=apply-button onclick="d.style.display='block'">Apply</button>
          <div class=chatbot_DrawerContentWrapper style="display:none" id=d><ul><li class=botItem><div class=botMsg>Are you currently residing in Mumbai or willing to relocate to Mumbai?</div></li></ul></div>
          <script>const Q=%s, OK=%s;
          d.insertAdjacentHTML('afterend', `<div class=singleselect-radiobutton>${['Yes','No','Skip this question'].map(x=>`<div class="ssrc__radio-btn-container"><input type=radio name=r id="${x}" onchange="s.style.pointerEvents='auto';window.v='${x}'"><label for="${x}">${x}</label></div>`).join('')}</div>
            <div class=textArea contenteditable=true style="display:none"></div><div class=sendMsg id=s style="pointer-events:none" onclick="document.body.innerHTML=v=='Yes'?'Applied to &quot;3D Artist&quot;':'wrong'">Save</div>`)</script>"""
        (status, note), said = self.run_it([])
        self.assertEqual((status, list(said.values())), ("applied", ["Yes"]), note)

    def test_ticks_a_box_and_tries_again_after_a_naukri_error(self):
        """Naukri's tick-box layout, then its "error while processing" page: one more click sends it, never more."""
        self.PAGE = """<button id=apply-button onclick="go()">Apply</button><div id=d></div>
          <script>const Q=%s, OK=%s; const tries=+(localStorage.n||0);
          function go(){ if(tries){ localStorage.n=tries+1; document.body.innerHTML = tries==1 ? 'Applied to "3D Artist"' : 'sent too often'; return }
            d.innerHTML=`<div class=chatbot_DrawerContentWrapper><li class=botItem><div class=botMsg>Are you willing to relocate?</div></li></div>
              <div class=multicheckboxes-container><input type=checkbox id=Yes><label for=Yes>Yes</label><input type=checkbox id=No><label for=No>No</label></div>
              <div class=sendMsg onclick="if(Yes.checked&&!No.checked){localStorage.n=1;document.body.innerHTML='There was an error while processing your job application'}">Save</div>` }</script>"""
        (status, note), said = self.run_it([])
        self.assertEqual((status, list(said.values())), ("applied", ["Yes"]), note)
        self.assertIn("second try", note)

    def test_the_goodbye_message_is_not_a_question(self):
        """The chat sometimes ends with "Thank you for your responses." and sends itself a moment later."""
        self.PAGE = """<button id=apply-button onclick="go()">Apply</button><div id=d></div>
          <script>const Q=%s, OK=%s;
          function go(){ d.innerHTML='<div class=chatbot_DrawerContentWrapper><li class=botItem><div class=botMsg>Thank you for your responses.</div></li></div>';
            setTimeout(()=>{document.body.innerHTML='Applied to "3D Artist"'},1500) }</script>"""
        (status, note), said = self.run_it([])
        self.assertEqual((status, said), ("applied", {}), note)


class OfficeJobs(unittest.TestCase):
    def test_office_jobs_are_not_called_remote(self):
        from jobpilot.sources.naukri import _to_job
        d = lambda place: {"jdURL": "/job-1", "title": "3D Artist", "companyName": "X", "placeholders": [{"type": "location", "label": place}]}
        self.assertFalse(_to_job(d("Mumbai"), False).remote)
        self.assertTrue(_to_job(d("Remote"), False).remote)
        self.assertTrue(_to_job(d("Mumbai"), True).remote)


if __name__ == "__main__":
    unittest.main()
