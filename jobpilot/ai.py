"""Optional Claude helpers: rank jobs, write cover letters, answer screening questions.

Everything works without this (rule-based answers + keyword scoring); with it,
unknown form questions get sensible answers drawn only from your resume/profile.
Credentials: `ant auth login`, or set ANTHROPIC_API_KEY.
"""
from __future__ import annotations

import json
from typing import Optional

import yaml

try:
    import anthropic
except ImportError:  # pragma: no cover
    anthropic = None

from jobpilot.models import Job

BETAS = ["server-side-fallback-2026-07-01"]


class AI:
    def __init__(self, cfg: dict, resume: str):
        self.cfg = cfg
        ai = cfg.get("ai", {})
        self.enabled = bool(ai.get("enabled", True)) and anthropic is not None
        self.model = ai.get("model", "claude-opus-5-5")
        self.resume = resume
        self.client = None
        self.error = ""
        if self.enabled:
            try:
                self.client = anthropic.Anthropic()
            except Exception as e:  # no credentials
                self.enabled = False
                self.error = str(e)
        profile = {k: v for k, v in cfg.get("profile", {}).items()
                   if v not in ("", None) and k != "expected_ctc_min"}   # your lowest pay stays private
        self.system = [{
            "type": "text",
            "text": (
                "You help one job seeker apply to jobs. Use ONLY the facts in their resume and profile "
                "below. Never invent employers, degrees, skills, numbers or credentials. If a fact is "
                "not known, say so rather than guessing (or pick the most neutral truthful option).\n\n"
                f"<profile>\n{yaml.safe_dump(profile, sort_keys=False)}</profile>\n\n"
                f"<resume>\n{resume}\n</resume>\n\n"
                f"<preferences>\n{yaml.safe_dump(cfg.get('search', {}), sort_keys=False)}</preferences>"
            ),
            "cache_control": {"type": "ephemeral"},
        }]

    # ------------------------------------------------------------------
    def _call(self, prompt: str, schema: dict, effort: str = "low", max_tokens: int = 4000) -> Optional[dict]:
        if not self.enabled or not self.client:
            return None
        try:
            resp = self.client.beta.messages.create(
                model=self.model,
                max_tokens=max_tokens,
                betas=BETAS,
                fallbacks="default",
                system=self.system,
                messages=[{"role": "user", "content": prompt}],
                output_config={"effort": effort, "format": {"type": "json_schema", "schema": schema}},
            )
        except TypeError as e:  # no API key / sign-in configured
            self.enabled, self.error = False, "no Claude credentials (run `ant auth login` or set ANTHROPIC_API_KEY)"
            return None
        except anthropic.AuthenticationError as e:
            self.enabled, self.error = False, f"Claude authentication failed: {e}"
            return None
        except anthropic.RateLimitError as e:
            self.error = f"Rate limited: {e}"
            return None
        except anthropic.APIStatusError as e:
            self.error = f"Claude API error {e.status_code}: {e.message}"
            return None
        except anthropic.APIConnectionError as e:
            self.error = f"Could not reach Claude: {e}"
            return None
        if resp.stop_reason in ("refusal", "max_tokens"):
            self.error = f"Claude stopped: {resp.stop_reason}"
            return None
        text = next((b.text for b in resp.content if b.type == "text"), "")
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            return None

    @staticmethod
    def _job_block(job: Job, limit: int = 12000) -> str:
        return (f"<job>\nTitle: {job.title}\nCompany: {job.company}\nLocation: {job.location}\n"
                f"Remote: {job.remote}\nSalary: {job.salary}\n\n{job.description[:limit]}\n</job>")

    # ------------------------------------------------------------------
    def score(self, job: Job) -> Optional[tuple[int, str]]:
        schema = {
            "type": "object",
            "properties": {
                "fit": {"type": "integer", "description": "0-100 how well the candidate fits AND wants this job"},
                "reason": {"type": "string", "description": "one short sentence"},
            },
            "required": ["fit", "reason"],
            "additionalProperties": False,
        }
        out = self._call(
            self._job_block(job) + "\n\nRate this candidate's fit for the job (skills, seniority, location/"
            "remote eligibility, their stated preferences). Be strict: 80+ only for strong matches.",
            schema, effort="low", max_tokens=2000)
        if not out:
            return None
        return max(0, min(100, int(out["fit"]))), out["reason"]

    def cover_letter(self, job: Job) -> Optional[str]:
        schema = {"type": "object", "properties": {"letter": {"type": "string"}},
                  "required": ["letter"], "additionalProperties": False}
        portfolio = self.cfg.get("profile", {}).get("portfolio_url", "")
        out = self._call(
            self._job_block(job) + "\n\nWrite a cover letter for this job: under 220 words, plain text, no "
            "placeholders like [Company], no address header, warm and specific (connect 2-3 concrete "
            "resume achievements to the job's needs). "
            + (f"Mention the portfolio at {portfolio}. " if portfolio else "")
            + "Sign off with the candidate's name.",
            schema, effort="medium", max_tokens=6000)
        return out["letter"].strip() if out else None

    def answer(self, question: str, kind: str, options: list[str], job: Optional[Job]) -> Optional[str]:
        """Answer one application-form question. Returns None if it can't be answered truthfully."""
        schema = {
            "type": "object",
            "properties": {
                "answer": {"type": "string"},
                "confident": {"type": "boolean",
                              "description": "false if the resume/profile doesn't actually support an answer"},
            },
            "required": ["answer", "confident"],
            "additionalProperties": False,
        }
        opt = f"\nAllowed options (answer with one exactly as written): {json.dumps(options)}" if options else ""
        fmt = {
            "number": "Answer with a bare number only (e.g. 3).",
            "textarea": "Answer in 2-5 sentences, first person.",
        }.get(kind, "Answer briefly (a few words).")
        out = self._call(
            (self._job_block(job, 4000) + "\n\n" if job else "")
            + f"Application form question: \"{question}\"{opt}\n{fmt}",
            schema, effort="low", max_tokens=2000)
        if not out or not out.get("confident") or not out.get("answer", "").strip():
            return None
        return out["answer"].strip()
