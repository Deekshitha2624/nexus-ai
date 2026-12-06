"""Persistent discovery queue and pipeline ledger.

- discovery_queue: one row per domain, ever. A company is never queued twice, and
  a company already in `companies` is never queued at all. Re-sightings only bump
  `times_seen`, so the same company is not rediscovered and researched every day.
- pipeline_events: one row per decision (ADDED, KNOWN_COMPANY, DUPLICATE_IN_QUEUE,
  REJECTED, RESEARCHED, FAILED, DRAFTED, ...). Daily reports and shortfall reasons
  come from here, so every number can be traced.
"""

from __future__ import annotations

from collections import Counter
from datetime import datetime
from typing import Any, Iterable

from app.database import utc_now
from app.discovery.deduplicator import normalize_company_name
from app.discovery.sources.base import Candidate

QUEUE_DDL = """
CREATE TABLE IF NOT EXISTS discovery_queue (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    domain TEXT NOT NULL UNIQUE,
    name TEXT,
    country TEXT,
    industry TEXT,
    source TEXT NOT NULL,
    source_ref TEXT,
    status TEXT NOT NULL DEFAULT 'QUEUED',
    company_id INTEGER REFERENCES companies(id) ON DELETE SET NULL,
    times_seen INTEGER NOT NULL DEFAULT 1,
    error TEXT,
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    processed_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_discovery_queue_status ON discovery_queue(status, first_seen_at);

CREATE TABLE IF NOT EXISTS pipeline_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    day TEXT NOT NULL,
    event TEXT NOT NULL,
    source TEXT,
    domain TEXT,
    reason TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_pipeline_events_day ON pipeline_events(day, event);
"""


def local_day(now: datetime | None = None) -> str:
    """Local calendar day, so a daily target matches the user's day (not UTC)."""
    return (now or datetime.now().astimezone()).strftime("%Y-%m-%d")


def ensure_queue_schema(conn: Any) -> None:
    conn.executescript(QUEUE_DDL)


def log_event(conn: Any, event: str, *, source: str | None = None, domain: str | None = None, reason: str | None = None) -> None:
    conn.execute(
        "INSERT INTO pipeline_events (day, event, source, domain, reason, created_at) VALUES (?, ?, ?, ?, ?, ?)",
        (local_day(), event, source, domain, reason, utc_now()),
    )


def enqueue(conn: Any, candidates: Iterable[Candidate]) -> Counter:
    counts: Counter = Counter()
    now = utc_now()
    for c in candidates:
        known = conn.execute("SELECT id FROM companies WHERE official_domain = ?", (c.domain,)).fetchone()
        if not known and c.name and c.country:
            known = conn.execute(
                "SELECT id FROM companies WHERE normalized_name = ? AND country = ?",
                (normalize_company_name(c.name), c.country),
            ).fetchone()
        if known:
            counts["KNOWN_COMPANY"] += 1
            log_event(conn, "KNOWN_COMPANY", source=c.source, domain=c.domain)
            continue

        queued = conn.execute("SELECT id FROM discovery_queue WHERE domain = ?", (c.domain,)).fetchone()
        if queued:
            conn.execute(
                "UPDATE discovery_queue SET times_seen = times_seen + 1, last_seen_at = ? WHERE id = ?",
                (now, queued["id"]),
            )
            counts["DUPLICATE_IN_QUEUE"] += 1
            log_event(conn, "DUPLICATE_IN_QUEUE", source=c.source, domain=c.domain)
            continue

        conn.execute(
            """
            INSERT INTO discovery_queue (domain, name, country, industry, source, source_ref,
                                         status, times_seen, first_seen_at, last_seen_at)
            VALUES (?, ?, ?, ?, ?, ?, 'QUEUED', 1, ?, ?)
            """,
            (c.domain, c.name, c.country, c.industry, c.source, c.source_ref, now, now),
        )
        counts["ADDED"] += 1
        log_event(conn, "ADDED", source=c.source, domain=c.domain)
    conn.commit()
    return counts


def record_rejections(conn: Any, source: str, rejected: Iterable[tuple[str, str]]) -> Counter:
    counts: Counter = Counter()
    for domain, reason in rejected:
        counts[reason] += 1
        log_event(conn, "REJECTED", source=source, domain=domain or None, reason=reason)
    conn.commit()
    return counts


def next_batch(conn: Any, limit: int) -> list[Any]:
    return conn.execute(
        "SELECT * FROM discovery_queue WHERE status = 'QUEUED' ORDER BY first_seen_at, id LIMIT ?",
        (limit,),
    ).fetchall()


def set_status(conn: Any, queue_id: int, status: str, *, company_id: int | None = None, error: str | None = None) -> None:
    conn.execute(
        """
        UPDATE discovery_queue
        SET status = ?, company_id = COALESCE(?, company_id), error = ?,
            processed_at = CASE WHEN ? IN ('RESEARCHED', 'FAILED') THEN ? ELSE processed_at END
        WHERE id = ?
        """,
        (status, company_id, error, status, utc_now(), queue_id),
    )


def requeue_failed(conn: Any) -> int:
    cur = conn.execute("UPDATE discovery_queue SET status = 'QUEUED', error = NULL WHERE status = 'FAILED'")
    conn.commit()
    return cur.rowcount
