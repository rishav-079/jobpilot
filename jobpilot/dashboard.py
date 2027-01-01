"""One page that shows what to do today, and (with `jobpilot ui`) buttons to do it. Only this computer can open it."""
from __future__ import annotations

import os
import hmac
import html
import json
import secrets
import subprocess
import sys
import threading
import webbrowser
from datetime import date, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from jobpilot import config as C
from jobpilot.db import DB, OUTCOMES

CSS = """
:root{--bg:#f6f5f1;--card:#fff;--ink:#1d1c1a;--dim:#6b6862;--line:#e3e0d8;--go:#1f6f4a;--warn:#a4460f;--goink:#fff}
@media(prefers-color-scheme:dark){:root{--bg:#171614;--card:#211f1c;--ink:#eeebe4;--dim:#a29d93;--line:#37342f;--go:#7fd3a6;--warn:#f0a26b;--goink:#10261b}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.5 -apple-system,system-ui,sans-serif}
main{max-width:900px;margin:0 auto;padding:28px 18px 80px}h1{font-size:26px;margin:0 0 4px}h2{font-size:18px;margin:34px 0 10px}
.dim{color:var(--dim)}.card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:14px 16px;margin:0 0 10px}
.row{display:flex;gap:14px;align-items:flex-start;justify-content:space-between;flex-wrap:wrap}.row>div:first-child{flex:1 1 380px;min-width:0}
.t{font-weight:600;overflow-wrap:anywhere}a{color:inherit}.warn{color:var(--warn)}form{display:inline}
button,.btn{font:inherit;font-size:14px;border:1px solid var(--line);background:transparent;color:var(--ink);border-radius:7px;padding:6px 12px;cursor:pointer;text-decoration:none;display:inline-block}
button.go{background:var(--go);border-color:var(--go);color:var(--goink)}button:focus-visible,a:focus-visible{outline:2px solid var(--go);outline-offset:2px}
.stats{display:flex;gap:26px;flex-wrap:wrap;margin:16px 0 0;padding:0;list-style:none}.stats b{display:block;font-size:22px;font-variant-numeric:tabular-nums}
pre{white-space:pre-wrap;font:inherit;background:var(--bg);border-radius:7px;padding:10px 12px;margin:8px 0 0}summary{cursor:pointer}
"""


def esc(x) -> str:
    return html.escape(str(x or ""), quote=True)


def link(url: str, text: str) -> str:
    """Job posts come from strangers: only plain web links are ever made clickable."""
    ok = urlparse(url or "").scheme in ("http", "https")
    return f'<a href="{esc(url)}" target="_blank" rel="noopener noreferrer">{esc(text)}</a>' if ok else esc(text)


def button(token: str | None, label: str, cls: str = "", **fields) -> str:
    if not token:
        return ""
    hidden = "".join(f'<input type="hidden" name="{esc(k)}" value="{esc(v)}">' for k, v in {"token": token, **fields}.items())
    return f'<form method="post" action="/do">{hidden}<button class="{cls}">{esc(label)}</button></form> '


def render(db: DB, cfg: dict, token: str | None = None, message: str = "") -> str:
    from jobpilot import private_hook
    from jobpilot.autopilot import last_health
    q = lambda sql, *a: db.conn.execute(sql, a).fetchall()
    h = last_health()
    applied = q("SELECT COUNT(*) c FROM jobs WHERE status='applied'")[0]["c"]
    heard = {r["outcome"]: r["c"] for r in q("SELECT outcome, COUNT(*) c FROM jobs WHERE status='applied' AND outcome IS NOT NULL GROUP BY 1")}
    out = ["<main><h1>JobPilot</h1>",
           f'<p class="dim">{date.today():%A, %d %B %Y}. '
           + (f"Last daily run: {esc(h.get('finished', '').replace('T', ' at ')[:19])}." if h else "The daily run hasn't happened yet.") + "</p>"]
    if message:
        out.append(f'<p class="card">{esc(message)}</p>')
    out.append(f'<ul class="stats"><li><b>{applied}</b>applied</li><li><b>{sum(heard.values())}</b>heard back</li>'
               f'<li><b>{heard.get("interview", 0) + heard.get("offer", 0)}</b>interviews or offers</li>'
               f'<li><b>{esc(h.get("added", 0))}</b>new in the last run</li></ul>')

    talk = q("SELECT * FROM jobs WHERE outcome IN ('interview','offer') AND status='applied' ORDER BY outcome_at DESC LIMIT 10")
    seen = {(n["company"], n["subject"]) for n in h.get("need_you", [])}
    if talk or seen:
        out.append("<h2>Answer these first</h2>")
        for r in talk:
            out.append(f'<div class="card"><span class="t">{esc(r["company"])}</span>: {esc(r["outcome"])} for {link(r["url"], r["title"])}'
                       f' <span class="dim">({esc((r["outcome_at"] or "")[:10])})</span></div>')
        known = {r["company"] for r in talk}
        out += [f'<div class="card"><span class="t">{esc(c)}</span>: {esc(s)}</div>' for c, s in seen if c not in known]

    floor = float(cfg["search"].get("min_score") or 40)
    rows = q("SELECT * FROM jobs WHERE status IN ('new','shortlisted') AND score>=? ORDER BY score DESC, found_at DESC LIMIT 15", floor)
    out.append('<h2>Best jobs to apply for now</h2><p class="dim"><b>Fill and submit</b> attaches your resume and sends the application if every answer is complete. '
               '<b>Fill only</b> lets you check it and press Submit yourself.</p>')
    if not rows:
        out.append('<p class="dim">Nothing above your minimum score. Run a search, or lower search.min_score in config.yaml.</p>')
    for r in rows:
        out.append(f'<div class="card row"><div><div class="t">{link(r["url"], r["title"])}</div>'
                   f'<div>{esc(r["company"])} <span class="dim">· {esc((r["location"] or "")[:60])} · fit {r["score"]:.0f}/100</span></div>'
                   f'<div class="dim">{esc(r["why"])}</div></div><div>'
                   + button(token, "Fill and submit", "go", act="submit", id=r["id"]) + button(token, "Fill only", act="apply", id=r["id"])
                   + button(token, "Skip", act="skip", id=r["id"]) + "</div></div>")

    stuck = q("SELECT * FROM jobs WHERE status='needs_review' ORDER BY score DESC LIMIT 12")
    if stuck:
        out.append("<h2>Waiting for you</h2>")
        for r in stuck:
            out.append(f'<div class="card row"><div><div class="t">{link(r["url"], r["title"])}</div><div>{esc(r["company"])}</div>'
                       f'<div class="dim">{esc((r["notes"] or "")[:220])}</div></div><div>'
                       + button(token, "Fill and submit", "go", act="submit", id=r["id"]) + button(token, "Fill only", act="apply", id=r["id"]) + button(token, "I sent it", act="sent", id=r["id"])
                       + button(token, "Skip", act="skip", id=r["id"]) + "</div></div>")

    week = (datetime.now() - timedelta(days=7)).isoformat()
    quiet = q("SELECT * FROM jobs WHERE status='applied' AND (outcome IS NULL OR outcome='viewed') AND applied_at<? ORDER BY applied_at DESC LIMIT 15", week)
    if quiet:
        out.append('<h2>No answer after a week</h2><p class="dim">Send the recruiter one short, polite message, or record what they said.</p>')
        for r in quiet:
            out.append(f'<div class="card row"><div><span class="t">{esc(r["company"])}</span>: {link(r["url"], r["title"])} '
                       f'<span class="dim">applied {esc((r["applied_at"] or "")[:10])}{", viewed" if r["outcome"] else ""}</span></div><div>'
                       + "".join(button(token, o.capitalize(), act="outcome", id=r["id"], outcome=o) for o in ("rejected", "interview")) + "</div></div>")

    for m in private_hook.load():
        if hasattr(m, "section"):
            try:
                out.append(m.section(cfg))
            except Exception as e:
                out.append(f'<p class="warn">Private add-on failed: {esc(e)}</p>')

    out.append("<h2>Is JobPilot healthy?</h2>")
    items = {**h.get("steps", {}), **{f"source: {k}": v for k, v in h.get("sources", {}).items()}}
    bad = {k: v for k, v in items.items() if "FAILED" in v}
    out.append(f'<p>{"Everything worked in the last run." if h and not bad else ("" if not h else "Some parts failed. The rest still ran.")}</p>')
    out += [f'<p class="warn">{esc(k)}: {esc(v)}</p>' for k, v in bad.items()]
    if items:
        out.append("<details><summary>Details</summary><pre>" + esc("\n".join(f"{k}: {v}" for k, v in items.items())) + "</pre></details>")
    out.append("<p>" + button(token, "Search now", act="daily") + "</p></main>")
    return ('<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
            f"<title>JobPilot</title><style>{CSS}</style></head><body>{''.join(out)}</body></html>")


class App:
    """State for the local server: one secret token, one running task at a time."""

    def __init__(self, cfg: dict):
        self.cfg, self.token, self.task, self.message = cfg, secrets.token_urlsafe(24), None, ""

    def start(self, *args) -> str:
        if self.task and self.task.poll() is None:
            return "JobPilot is still busy with the last thing you clicked. Finish or close that window first."
        log = open(C.HOME / "ui.log", "a")
        self.task = subprocess.Popen([sys.executable, "-m", "jobpilot", *args], cwd=C.PROJECT_DIR, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                                     env={**os.environ, "PYTHONUNBUFFERED": "1", "COLUMNS": "160"})
        return ""

    def do(self, f: dict) -> str:
        db, act, jid = DB(), f.get("act"), f.get("id", "")
        try:
            row = db.conn.execute("SELECT id, title FROM jobs WHERE id=?", (jid,)).fetchone()
            if act == "daily":
                return self.start("daily") or "Searching now. It takes a minute or two; reload this page after that."
            if not row:
                return "That job isn't in the tracker."
            if act == "apply":
                return self.start("apply", row["id"], "-y") or (f"Filling in “{row['title']}”. A Chrome window opens: check the answers and press Submit "
                                                                 "there. JobPilot records it when it sees the confirmation page.")
            if act == "submit":
                return self.start("apply", row["id"], "-y", "--auto-submit", "--watch") or (
                    f"Applying to “{row['title']}”. It is sent if every answer is complete. If something needs you (terms, a CAPTCHA, a missing "
                    "answer), the Chrome window stays open: finish it and press Submit there.")
            if act in ("skip", "sent"):
                db.set_status(row["id"], "skipped" if act == "skip" else "applied", "from the dashboard")
                return "Saved."
            if act == "outcome" and f.get("outcome") in OUTCOMES:
                db.set_outcome(row["id"], f["outcome"])
                return "Saved."
            return "Unknown action."
        finally:
            db.conn.close()


def make_server(cfg: dict, port: int = 8765) -> tuple[ThreadingHTTPServer, App]:
    app = App(cfg)

    class Handler(BaseHTTPRequestHandler):
        def _ok_host(self) -> bool:   # blocks other websites from reaching this page through your browser
            return self.headers.get("Host", "") in (f"127.0.0.1:{self.server.server_port}", f"localhost:{self.server.server_port}")

        def _send(self, code: int, body: str = "", **headers):
            data = body.encode()
            self.send_response(code)
            for k, v in {"Content-Type": "text/html; charset=utf-8", "Content-Length": str(len(data)), "Cache-Control": "no-store",
                         "X-Frame-Options": "DENY", "Referrer-Policy": "no-referrer",
                         "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; base-uri 'none'", **headers}.items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(data)

        def _authorised(self, token: str) -> bool:
            return self._ok_host() and hmac.compare_digest(token.encode(), app.token.encode())

        def do_GET(self):
            u = urlparse(self.path)
            if u.path != "/" or not self._authorised(parse_qs(u.query).get("token", [""])[0]):
                return self._send(403, "Open the dashboard with: jobpilot ui")
            db = DB()
            try:
                page = render(db, app.cfg, app.token, app.message)
            finally:
                db.conn.close()
            app.message = ""
            self._send(200, page)

        def do_POST(self):
            n = min(int(self.headers.get("Content-Length") or 0), 10_000)
            form = {k: v[0] for k, v in parse_qs(self.rfile.read(n).decode("utf-8", "replace")).items()}
            if urlparse(self.path).path != "/do" or not self._authorised(form.get("token", "")):
                return self._send(403, "Not allowed.")
            app.message = app.do(form)
            self._send(303, "", Location=f"/?token={app.token}")

        def log_message(self, *a):
            pass

    try:
        srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    except OSError:
        srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)   # that port is taken: use any free one
    return srv, app


def serve(cfg: dict, open_browser: bool = True, port: int = 8765) -> None:
    srv, app = make_server(cfg, port)
    url = f"http://127.0.0.1:{srv.server_port}/?token={app.token}"
    print(f"Dashboard: {url}\nKeep this window open while you use it. Press Ctrl-C to stop.", flush=True)
    if open_browser:
        threading.Timer(0.5, webbrowser.open, [url]).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
