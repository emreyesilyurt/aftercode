"""SQLite store: lesson log, prompt reviews, topic status and calls.

Never stored: full diffs, ``last_assistant_message``, hook payloads.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from . import paths

SCHEMA = """
CREATE TABLE IF NOT EXISTS prompt_reviews (
    id INTEGER PRIMARY KEY,
    ts TEXT NOT NULL,
    session_id TEXT NOT NULL,
    prompt_id TEXT NOT NULL,
    project TEXT NOT NULL,
    prompt_text TEXT NOT NULL,
    verdict TEXT NOT NULL,
    issue_tag TEXT NOT NULL,
    issue TEXT NOT NULL,
    rewrite TEXT NOT NULL,
    lang TEXT NOT NULL,
    model TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS lessons (
    id INTEGER PRIMARY KEY,
    ts TEXT NOT NULL,
    session_id TEXT NOT NULL,
    prompt_id TEXT NOT NULL,
    project TEXT NOT NULL,
    domain TEXT NOT NULL,
    topic TEXT NOT NULL,
    key_point TEXT NOT NULL,
    why_here TEXT NOT NULL,
    snippet_file TEXT NOT NULL,
    snippet_code TEXT NOT NULL,
    pitfalls_json TEXT NOT NULL,
    lang TEXT NOT NULL,
    model TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS topics (
    domain TEXT NOT NULL,
    topic TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'new',
    seen_count INTEGER NOT NULL DEFAULT 0,
    first_seen TEXT NOT NULL,
    last_seen TEXT NOT NULL,
    PRIMARY KEY (domain, topic)
);
CREATE TABLE IF NOT EXISTS calls (
    ts TEXT NOT NULL,
    kind TEXT NOT NULL,
    model TEXT NOT NULL,
    ok INTEGER NOT NULL,
    cost_usd REAL,
    duration_ms INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS calls_ts ON calls (ts);
"""

TOPIC_STATUSES = ("new", "review", "known")


def now_ts() -> str:
    return datetime.now().isoformat(timespec="seconds")


class Store:
    def __init__(self, path: Path | None = None) -> None:
        if path is None:
            paths.ensure_home()
            path = paths.aftercode_home() / "aftercode.db"
        self._lock = threading.Lock()
        self._db = sqlite3.connect(str(path), check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        with self._lock, self._db:
            self._db.executescript(SCHEMA)

    def close(self) -> None:
        with self._lock:
            self._db.close()

    def _exec(self, sql: str, args: tuple[Any, ...] = ()) -> sqlite3.Cursor:
        with self._lock, self._db:
            return self._db.execute(sql, args)

    def _all(self, sql: str, args: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(r) for r in self._db.execute(sql, args).fetchall()]

    # -- writes --------------------------------------------------------------

    def add_prompt_review(self, *, session_id: str, prompt_id: str, project: str, prompt_text: str,
                          review: dict[str, Any], lang: str, model: str, max_prompt_chars: int) -> int:
        cur = self._exec(
            "INSERT INTO prompt_reviews (ts, session_id, prompt_id, project, prompt_text, verdict, issue_tag,"
            " issue, rewrite, lang, model) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (now_ts(), session_id, prompt_id, project, prompt_text[:max_prompt_chars], review["verdict"],
             review.get("issue_tag", ""), review.get("issue", ""), review.get("rewrite", ""), lang, model),
        )
        return int(cur.lastrowid or 0)

    def add_lesson(self, *, session_id: str, prompt_id: str, project: str, lesson: dict[str, Any],
                   lang: str, model: str) -> tuple[int, int]:
        """Insert a lesson and count the topic. Returns (lesson id, topic seen_count)."""
        ts = now_ts()
        snippet = lesson.get("snippet") or {}
        with self._lock, self._db:
            cur = self._db.execute(
                "INSERT INTO lessons (ts, session_id, prompt_id, project, domain, topic, key_point, why_here,"
                " snippet_file, snippet_code, pitfalls_json, lang, model) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (ts, session_id, prompt_id, project, lesson["domain"], lesson["topic"], lesson["key_point"],
                 lesson.get("why_here", ""), snippet.get("file", ""), snippet.get("code", ""),
                 json.dumps(lesson.get("pitfalls", []), ensure_ascii=False), lang, model),
            )
            self._db.execute(
                "INSERT INTO topics (domain, topic, status, seen_count, first_seen, last_seen)"
                " VALUES (?, ?, 'new', 1, ?, ?)"
                " ON CONFLICT(domain, topic) DO UPDATE SET seen_count = seen_count + 1, last_seen = excluded.last_seen",
                (lesson["domain"], lesson["topic"], ts, ts),
            )
            seen = self._db.execute(
                "SELECT seen_count FROM topics WHERE domain = ? AND topic = ?", (lesson["domain"], lesson["topic"])
            ).fetchone()[0]
        return int(cur.lastrowid or 0), int(seen)

    def set_topic_status(self, domain: str, topic: str, status: str) -> None:
        if status not in TOPIC_STATUSES:
            raise ValueError(status)
        ts = now_ts()
        self._exec(
            "INSERT INTO topics (domain, topic, status, seen_count, first_seen, last_seen) VALUES (?, ?, ?, 0, ?, ?)"
            " ON CONFLICT(domain, topic) DO UPDATE SET status = excluded.status",
            (domain, topic, status, ts, ts),
        )

    def add_call(self, *, kind: str, model: str, ok: bool, cost_usd: float | None, duration_ms: int) -> None:
        self._exec(
            "INSERT INTO calls (ts, kind, model, ok, cost_usd, duration_ms) VALUES (?,?,?,?,?,?)",
            (now_ts(), kind, model, int(ok), cost_usd, duration_ms),
        )

    def prune(self, retention_days: int) -> None:
        if retention_days <= 0:
            return
        cutoff = (datetime.now() - timedelta(days=retention_days)).isoformat(timespec="seconds")
        with self._lock, self._db:
            for table in ("prompt_reviews", "lessons", "calls"):
                self._db.execute(f"DELETE FROM {table} WHERE ts < ?", (cutoff,))

    # -- reads ---------------------------------------------------------------

    def calls_today(self, today: date | None = None) -> int:
        start = (today or date.today()).isoformat()
        with self._lock:
            return int(self._db.execute("SELECT COUNT(*) FROM calls WHERE ts >= ?", (start,)).fetchone()[0])

    def topic(self, domain: str, topic: str) -> dict[str, Any] | None:
        rows = self._all("SELECT * FROM topics WHERE domain = ? AND topic = ?", (domain, topic))
        return rows[0] if rows else None

    def topics_for_job(self, limit: int) -> list[dict[str, str]]:
        return self._all(
            "SELECT domain, topic, status FROM topics ORDER BY last_seen DESC, rowid DESC LIMIT ?", (limit,)
        )

    def review_topics(self) -> list[dict[str, Any]]:
        return self._all(
            "SELECT domain, topic, seen_count, last_seen FROM topics WHERE status = 'review'"
            " ORDER BY seen_count DESC, last_seen DESC"
        )

    def issue_tag_counts(self) -> list[dict[str, Any]]:
        return self._all(
            "SELECT issue_tag, COUNT(*) AS n FROM prompt_reviews WHERE verdict = 'improve'"
            " GROUP BY issue_tag ORDER BY n DESC, issue_tag"
        )

    def lessons(self, domain: str | None = None, limit: int = 500) -> list[dict[str, Any]]:
        if domain:
            return self._all("SELECT * FROM lessons WHERE domain = ? ORDER BY id DESC LIMIT ?", (domain, limit))
        return self._all("SELECT * FROM lessons ORDER BY id DESC LIMIT ?", (limit,))

    def domains(self) -> list[str]:
        return [r["domain"] for r in self._all("SELECT DISTINCT domain FROM lessons ORDER BY domain")]

    def prompt_reviews(self, limit: int = 500) -> list[dict[str, Any]]:
        return self._all("SELECT * FROM prompt_reviews ORDER BY id DESC LIMIT ?", (limit,))
