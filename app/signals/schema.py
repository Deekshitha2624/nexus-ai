from __future__ import annotations

from typing import Any


def ensure_phase4_schema(conn: Any) -> None:
    """Idempotently migrate existing Phase 1-3 tables and add Phase 4 tables."""
    job_cols = {r["name"] for r in conn.execute("PRAGMA table_info(job_postings)").fetchall()}
    job_migrations = {
        "external_job_id": "ALTER TABLE job_postings ADD COLUMN external_job_id TEXT",
        "employment_type": "ALTER TABLE job_postings ADD COLUMN employment_type TEXT",
        "skills_json": "ALTER TABLE job_postings ADD COLUMN skills_json TEXT",
        "seniority": "ALTER TABLE job_postings ADD COLUMN seniority TEXT",
        "source_board_url": "ALTER TABLE job_postings ADD COLUMN source_board_url TEXT",
    }
    for col, ddl in job_migrations.items():
        if col not in job_cols:
            conn.execute(ddl)

    conn.execute(
        """
        CREATE UNIQUE INDEX IF NOT EXISTS idx_job_postings_company_provider_ext
        ON job_postings(company_id, ats_provider, external_job_id)
        WHERE external_job_id IS NOT NULL
        """
    )

    sig_cols = {r["name"] for r in conn.execute("PRAGMA table_info(business_signals)").fetchall()}
    sig_migrations = {
        "evidence_id": "ALTER TABLE business_signals ADD COLUMN evidence_id INTEGER REFERENCES evidence(id) ON DELETE SET NULL",
        "evidence_excerpt": "ALTER TABLE business_signals ADD COLUMN evidence_excerpt TEXT",
        "source_title": "ALTER TABLE business_signals ADD COLUMN source_title TEXT",
        "publication_date": "ALTER TABLE business_signals ADD COLUMN publication_date TEXT",
        "related_services": "ALTER TABLE business_signals ADD COLUMN related_services TEXT",
        "classification": "ALTER TABLE business_signals ADD COLUMN classification TEXT NOT NULL DEFAULT 'FACT'",
        "confidence": "ALTER TABLE business_signals ADD COLUMN confidence TEXT NOT NULL DEFAULT 'MEDIUM'",
    }
    for col, ddl in sig_migrations.items():
        if col not in sig_cols:
            conn.execute(ddl)

    conn.execute(
        """
        CREATE UNIQUE INDEX IF NOT EXISTS idx_business_signals_unique
        ON business_signals(company_id, signal_category, source_url, summary)
        """
    )

    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS career_boards (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            company_id INTEGER NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
            ats_provider TEXT NOT NULL,
            board_token TEXT,
            board_url TEXT,
            discovery_method TEXT NOT NULL,
            source_url TEXT NOT NULL,
            status TEXT NOT NULL,
            error_message TEXT,
            checked_at TEXT NOT NULL,
            UNIQUE(company_id, ats_provider, board_token)
        );

        CREATE TABLE IF NOT EXISTS signal_assessments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            company_id INTEGER NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
            model_name TEXT NOT NULL,
            strongest_signals_json TEXT NOT NULL,
            relevant_services_json TEXT NOT NULL,
            facts_json TEXT NOT NULL,
            inferences_json TEXT NOT NULL,
            missing_evidence_json TEXT NOT NULL,
            evidence_ids_json TEXT NOT NULL,
            limitations TEXT,
            assessed_at TEXT NOT NULL
        );
        """
    )
    conn.commit()
