"""A real Chrome window with its own saved profile, so you sign in to LinkedIn/Naukri once."""
from __future__ import annotations

import re

from playwright.sync_api import sync_playwright, BrowserContext, Page

from jobpilot.config import ensure_home


class Browser:
    def __init__(self, cfg: dict, headless: bool = False, profile: str = "browser-profile"):
        self.cfg = cfg
        self.headless = headless
        self.profile = profile
        self.pw = None
        self.ctx: BrowserContext | None = None

    def __enter__(self) -> "Browser":
        self.pw = sync_playwright().start()
        profile_dir = ensure_home() / self.profile
        channel = self.cfg.get("apply", {}).get("browser_channel", "chrome")
        kwargs = dict(user_data_dir=str(profile_dir), headless=self.headless, viewport=None,
                      args=["--start-maximized", "--disable-blink-features=AutomationControlled"])
        try:
            self.ctx = self.pw.chromium.launch_persistent_context(channel=channel or None, **kwargs)
        except Exception as e:
            if (profile_dir / "SingletonLock").exists() or "ProcessSingleton" in str(e) or "already in use" in str(e):
                self.pw.stop()
                raise SystemExit("The JobPilot browser is already open in another jobpilot command. "
                                 "Finish or stop that one (Ctrl-C) first.")
            # Chrome not installed: fall back to Playwright's bundled Chromium
            self.ctx = self.pw.chromium.launch_persistent_context(**kwargs)
        self.ctx.set_default_timeout(15000)
        self._restore_cookies()
        return self

    # Sites like Wellfound keep the login in a *session* cookie, which Chrome drops when the window closes.
    # Save every cookie on exit and put them back on start, so sign-ins survive between runs.
    def _cookie_file(self):
        return ensure_home() / self.profile / "saved_cookies.json"

    def _restore_cookies(self):
        import json, time
        f = self._cookie_file()
        if not f.exists():
            return
        try:
            now = time.time()
            cookies = [c for c in json.loads(f.read_text()) if c.get("expires", -1) == -1 or c["expires"] > now]
            have = {(c["name"], c["domain"], c["path"]) for c in self.ctx.cookies()}
            missing = [c for c in cookies if (c["name"], c["domain"], c["path"]) not in have]
            if missing:
                self.ctx.add_cookies(missing)
        except Exception as e:
            print(f"(couldn't restore saved logins: {e})")

    def save_cookies(self):
        import json, os
        if not self.ctx:
            return
        try:
            f = self._cookie_file()
            f.write_text(json.dumps(self.ctx.cookies()))
            os.chmod(f, 0o600)
        except Exception:
            pass

    def page(self) -> Page:
        assert self.ctx
        return self.ctx.pages[0] if self.ctx.pages else self.ctx.new_page()

    def __exit__(self, *exc):
        try:
            if self.ctx:
                self.save_cookies()
                self.ctx.close()
        finally:
            if self.pw:
                self.pw.stop()


LOGIN_URLS = {
    "linkedin": "https://www.linkedin.com/login",
    "naukri": "https://www.naukri.com/nlogin/login",
    "himalayas": "https://himalayas.app/signup/talent",
    "weworkremotely": "https://weworkremotely.com/",
    "wellfound": "https://wellfound.com/join",
}

PREFILL_JS = """(p) => {
  const vis = e => e.offsetParent !== null && !e.disabled && !e.readOnly;
  const set = (e, v) => { if (!v || e.value) return 0;
    const d = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value');
    d.set.call(e, v); e.dispatchEvent(new Event('input', {bubbles:true})); e.dispatchEvent(new Event('change', {bubbles:true})); return 1; };
  let n = 0;
  for (const e of document.querySelectorAll('input')) {
    if (!vis(e) || e.type === 'password' || e.type === 'hidden') continue;   // never touch passwords
    const k = [e.name, e.id, e.placeholder, e.getAttribute('aria-label'), e.autocomplete,
               e.labels && e.labels[0] && e.labels[0].innerText].join(' ').toLowerCase();
    if (e.type === 'email' || /e-?mail/.test(k)) n += set(e, p.email);
    else if (/first/.test(k)) n += set(e, p.first);
    else if (/last|surname/.test(k)) n += set(e, p.last);
    else if (/full ?name|\\bname\\b/.test(k)) n += set(e, p.first + ' ' + p.last);
    else if (e.type === 'tel' || /phone|mobile/.test(k)) n += set(e, p.phone);
    else if (/city|location/.test(k)) n += set(e, p.location);
  }
  return n;
}"""


def prefill_signup(page: Page, profile: dict) -> int:
    """Fill name/email/phone on a sign-up page. Passwords and verification codes are left to the user."""
    if not page.locator("input[type=email], input[name*=email i]").count():
        link = page.get_by_role("link", name=re.compile(r"sign ?up|create (an )?account|join|register", re.I)).or_(
            page.get_by_role("button", name=re.compile(r"sign ?up|create (an )?account|register", re.I)))
        if link.count():
            link.first.click()
            page.wait_for_timeout(3000)
    data = {"email": profile.get("email", ""), "first": profile.get("first_name", ""),
            "last": profile.get("last_name", ""), "phone": profile.get("phone", ""),
            "location": profile.get("city") or profile.get("country", "")}
    return page.evaluate(PREFILL_JS, data)


def is_logged_in(page: Page, site: str) -> bool:
    if site == "linkedin":
        page.goto("https://www.linkedin.com/feed/", wait_until="domcontentloaded")
        page.wait_for_timeout(2500)
        return "/feed" in page.url and "login" not in page.url
    if site == "naukri":
        page.goto("https://www.naukri.com/mnjuser/homepage", wait_until="domcontentloaded")
        page.wait_for_timeout(3000)
        return "mnjuser" in page.url and "login" not in page.url
    if site == "himalayas":
        page.goto("https://himalayas.app/companies/mercor/jobs/3d-generalist-ai-model-specialist", wait_until="domcontentloaded")
        page.wait_for_timeout(2500)
        if "himalayas" not in page.title().lower():   # a human-check page isn't a sign-in
            return False
        return not page.locator("a[href*='/signup/talent']").filter(has_text="Apply").count()
    if site == "weworkremotely":
        page.goto("https://weworkremotely.com/", wait_until="domcontentloaded")
        page.wait_for_timeout(2500)
        return not page.get_by_role("link", name=re.compile(r"^\s*(log ?in|sign ?in)\s*$", re.I)).count()
    if site == "wellfound":
        # Signed-in visitors get a user-id cookie from Wellfound's analytics; signed-out ones only an anonymous id.
        for c in page.context.cookies("https://wellfound.com"):
            if c["name"] in ("rl_user_id", "ajs_user_id") and len(c["value"].strip('"%2')) > 4:
                return True
        # Job lists are public; signed-out visitors get a "Log In / Sign Up" header and a password field when applying.
        page.goto("https://wellfound.com/jobs/5137730-3d-artist-roblox", wait_until="domcontentloaded")
        page.wait_for_timeout(3500)
        head = page.inner_text("body")[:2500]
        return not re.search(r"Log ?In|Sign ?Up|Create profile", head, re.I) and not page.locator("input[type=password]").count()
    return True
