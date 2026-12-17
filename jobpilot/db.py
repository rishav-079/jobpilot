from __future__ import annotations

import json
import sqlite3
from datetime import datetime, date
from pathlib import Path
from typing import Iterable, Optional

from jobpilot.config import ensure_home
from jobpilot.models import Job

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,
    source TEXT, title TEXT, company TEXT, url TEXT, apply_url TEXT,
    location TEXT, remote INTEGER, description TEXT, posted_at TEXT,
    salary TEXT, tags TEXT, ats TEXT, external_id TEXT, dedupe_key TEXT,
    score REAL DEFAULT 0, ai_score INTEGER, ai_reason TEXT,
    status TEXT DEFAULT 'new',
    found_at TEXT, applied_at TEXT, notes TEXT
);
CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status);
CREATE INDEX IF NOT EXISTS idx_jobs_dedupe ON jobs(dedupe_key);
"""

STATUSES = ["new", "shortlisted", "applied", "needs_review", "skipped", "failed", "external"]


class DB:
    def __init__(self, path: Optional[Path] = None):
        path = path or (ensure_home() / "jobs.db")
        self.conn = sqlite3.connect(path)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)

    # ---- writes -------------------------------------------------------
    def upsert_jobs(self, jobs: Iterable[Job]) -> int:
        """Insert new jobs; skip ones already stored or duplicates of a stored job."""
        added = 0
        now = datetime.now().isoformat(timespec="seconds")
        for j in jobs:
            if self.conn.execute("SELECT 1 FROM jobs WHERE id=?", (j.id,)).fetchone():
                continue
            if self.conn.execute(
                "SELECT 1 FROM jobs WHERE dedupe_key=? AND status IN ('applied','skipped')",
                (j.dedupe_key(),),
            ).fetchone():
                continue
            self.conn.execute(
                """INSERT INTO jobs (id, source, title, company, url, apply_url, location, remote,
                description, posted_at, salary, tags, ats, external_id, dedupe_key, score,
                ai_score, ai_reason, status, found_at) VALUES
                (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (j.id, j.source, j.title, j.company, j.url, j.apply_url, j.location, int(j.remote),
                 j.description, j.posted_at, j.salary, json.dumps(j.tags), j.ats, j.external_id,
                 j.dedupe_key(), j.score, j.ai_score, j.ai_reason, j.status, now),
            )
            added += 1
        self.conn.commit()
        return added

    def update(self, job_id: str, **fields) -> None:
        if not fields:
            return
        cols = ", ".join(f"{k}=?" for k in fields)
        self.conn.execute(f"UPDATE jobs SET {cols} WHERE id=?", (*fields.values(), job_id))
        self.conn.commit()

    def set_status(self, job_id: str, status: str, notes: str = "") -> None:
        assert status in STATUSES, status
        extra = {"applied_at": datetime.now().isoformat(timespec="seconds")} if status == "applied" else {}
        self.update(job_id, status=status, notes=notes, **extra)

    # ---- reads --------------------------------------------------------
    def get(self, job_id: str) -> Optional[sqlite3.Row]:
        return self.conn.execute("SELECT * FROM jobs WHERE id=? OR id LIKE ?", (job_id, job_id + "%")).fetchone()

    def query(self, status: Optional[list[str]] = None, source: Optional[list[str]] = None,
              min_score: float = 0, limit: int = 50, unscored_ai: bool = False) -> list[sqlite3.Row]:
        sql = "SELECT * FROM jobs WHERE 1=1"
        args: list = []
        if status:
            sql += f" AND status IN ({','.join('?' * len(status))})"
            args += status
        if source:
            sql += f" AND source IN ({','.join('?' * len(source))})"
            args += source
        if min_score:
            sql += " AND COALESCE(ai_score, score) >= ?"
            args.append(min_score)
        if unscored_ai:
            sql += " AND ai_score IS NULL"
        sql += " ORDER BY COALESCE(ai_score, score) DESC, found_at DESC LIMIT ?"
        args.append(limit)
        return self.conn.execute(sql, args).fetchall()

    def applied_today(self, source: str) -> int:
        today = date.today().isoformat()
        return self.conn.execute(
            "SELECT COUNT(*) FROM jobs WHERE status='applied' AND source=? AND applied_at LIKE ?",
            (source, today + "%"),
        ).fetchone()[0]

    def stats(self) -> list[sqlite3.Row]:
        return self.conn.execute(
            "SELECT source, status, COUNT(*) AS n FROM jobs GROUP BY source, status ORDER BY source, status"
        ).fetchall()


def row_to_job(r: sqlite3.Row) -> Job:
    return Job(
        id=r["id"], source=r["source"], title=r["title"], company=r["company"], url=r["url"],
        apply_url=r["apply_url"], location=r["location"] or "", remote=bool(r["remote"]),
        description=r["description"] or "", posted_at=r["posted_at"] or "", salary=r["salary"] or "",
        tags=json.loads(r["tags"] or "[]"), ats=r["ats"], external_id=r["external_id"] or "",
        score=r["score"] or 0, ai_score=r["ai_score"], ai_reason=r["ai_reason"] or "", status=r["status"],
    )
