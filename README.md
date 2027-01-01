# JobPilot

Finds remote jobs, ranks them against your resume, and fills out the applications for you:
LinkedIn Easy Apply, Naukri, and company career pages (Greenhouse, Lever, Ashby, and most other forms).

## Setup (once)

Needs Python 3.10+ and Google Chrome.

```bash
git clone <this repo's URL>
cd jobpilot
python3 -m venv .venv
source .venv/bin/activate
pip install -e .
jobpilot init                  # creates config.yaml from config.example.yaml
```

Fill in `config.yaml`: your `profile`, the path to your `resume_pdf`, `search.keywords`, and any fixed
`answers:`. It stays on your machine (it is in `.gitignore`). Then:

```bash
jobpilot check                 # validates config.yaml + resume
jobpilot login linkedin        # opens Chrome; you sign in yourself, the session is saved
jobpilot signup wellfound      # opens sign-up pages with your details filled in; you set the password
```

Optional, for smarter answers, cover letters and fit ranking with Claude:
`ant auth login` (or set `ANTHROPIC_API_KEY`). Without it, everything still works with rule-based answers.

## Let it run by itself

```bash
jobpilot schedule on --at 09:30      # every day: search, remove closed jobs, check replies, write a report
jobpilot ui                          # your daily page: best jobs, replies, and buttons to fill in each form
jobpilot inbox-setup you@gmail.com   # optional: spot interview invites and rejections in Gmail (read-only)
jobpilot schedule status             # is it on, and did the last run work?
```

A normal day takes about ten minutes:

1. Open `jobpilot ui`. Answer anything under **Answer these first**.
2. Press **Fill the form** on the jobs you like. Chrome opens with the answers filled in.
3. Check the answers and press Submit there. JobPilot saves the job as applied when it sees the confirmation page.

If one site is down, the others still run, and the page says what failed. The tracker is backed up before every run.
The daily run never submits anything unless you set `autopilot.submit: true`, and even then only complete forms on
company career pages, up to `submit_per_day`.

**If something goes wrong**

| What you see | What to do |
|---|---|
| "not working: linkedin-public" | LinkedIn asked for a break. Nothing to do; it tries again the next day. |
| A "verify you are human" page | Complete it yourself in that Chrome window. |
| "not signed in" | `jobpilot login linkedin` (or `naukri`) |
| "already open" | Close the other JobPilot Chrome window. |
| Lost or broken tracker | Copy the newest file from `data/backups/` over `data/jobs.db`. |

Your own private add-ons go in `private/`, which git ignores.

## Daily use

```bash
jobpilot search                # all enabled sources (LinkedIn is slow on purpose: ~5-10 min)
jobpilot search --sources himalayas,remotive,linkedin
jobpilot search --ai           # also rank new jobs with Claude
jobpilot list                  # best matches first
jobpilot show <id> --open      # read one / open it in your browser
jobpilot apply --limit 10      # fill out the top 10 (review mode)
jobpilot apply <id> <id>       # specific jobs
jobpilot apply --source linkedin --auto-submit
jobpilot mark skipped <id>     # never show it again
jobpilot stats                 # what's been applied where
jobpilot export --out applications.csv
jobpilot prefill <id>          # fill a form but leave Submit to you (CAPTCHA forms)
jobpilot email --min-score 50  # draft emails to jobs that list a company address (--send to send)
```

## How applying works

- **Review mode (default):** JobPilot opens each job in Chrome, fills every field it can answer truthfully,
  uploads your resume, then stops. You check the form, click Submit, and press Enter in the terminal.
- **Auto mode** (`--auto-submit` or `apply.mode: auto`): complete forms are submitted for you. It still stops
  and hands over to you when a required question has no truthful answer, a CAPTCHA appears, or it can't
  confirm the application went through. It never solves CAPTCHAs.
- Answers come from, in order: `answers:` regexes in config → your `profile:` → built-in rules → Claude
  (if signed in; answers only from your resume, otherwise leaves it for you). Questions like "years of
  experience with Maya" are left for you unless they're in `profile.skill_years`. It won't overclaim.
- Daily caps and random pauses (`apply.daily_limits`, `apply.delay_seconds`) keep the pace human.

## Sources

| Source | Login | Notes |
|---|---|---|
| Himalayas, Remotive, RemoteOK, Arbeitnow, Jobicy, We Work Remotely, Working Nomads | no | remote job boards |
| Hacker News "Who is hiring?" | no | posted by the teams themselves, every month |
| Wellfound | yes | startup jobs; writes a tailored "why this company" note |
| Greenhouse / Lever / Ashby | no | company career pages; list companies in `sources.*.companies` |
| LinkedIn | search: no · apply: yes | remote + Easy Apply filters; non-Easy-Apply jobs are marked `external` |
| Naukri | yes | work-from-home filter; "apply on company site" jobs are marked `external` |

`search.eligible_locations` drops "remote" jobs restricted to countries you can't work from.

## Heads-up

LinkedIn and Naukri don't allow automated tools under their terms of use, and they can restrict
accounts that apply too fast. Review mode and the low daily caps are the safe settings. Turn on
auto-submit for those two sites only if you accept that risk.

Data (job tracker, browser profile, saved logins, cover letters) lives in `data/` and is never committed. Your personal config is `config.yaml`;
`config.example.yaml` is the blank template.

## License

MIT. See `LICENSE`.
