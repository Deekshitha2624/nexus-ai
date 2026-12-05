from __future__ import annotations

from typing import Any


def ensure_phase6_schema(conn: Any) -> None:
    """Idempotently add Phase 6 operational tables (manual_reviews, discovery_job_state)."""
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS manual_reviews (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            company_id INTEGER NOT NULL UNIQUE REFERENCES companies(id) ON DELETE CASCADE,
            review_status TEXT NOT NULL DEFAULT 'PENDING',
            reviewer_notes TEXT,
            reviewed_at TEXT,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS discovery_job_state (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            run_id INTEGER NOT NULL UNIQUE REFERENCES discovery_runs(id) ON DELETE CASCADE,
            control_signal TEXT NOT NULL DEFAULT 'RUN',
            current_country TEXT,
            current_industry TEXT,
            next_query_index INTEGER NOT NULL DEFAULT 0,
            queries_json TEXT NOT NULL,
            duplicates_skipped INTEGER NOT NULL DEFAULT 0,
            updated_at TEXT NOT NULL
        );
        """
    )
    conn.commit()
