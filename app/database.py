from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.config import TARGET_COUNTRIES, TARGET_INDUSTRIES, TARGET_SERVICES, get_settings

SCHEMA_SQL = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS companies (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    company_name TEXT NOT NULL,
    normalized_name TEXT NOT NULL,
    official_domain TEXT,
    website_url TEXT,
    country TEXT NOT NULL,
    industry TEXT,
    headquarters TEXT,
    description TEXT,
    products TEXT,
    services TEXT,
    technologies TEXT,
    employee_count INTEGER,
    employee_count_status TEXT NOT NULL DEFAULT 'UNKNOWN',
    employee_count_source_url TEXT,
    registry_id TEXT,
    registry_source TEXT,
    research_status TEXT NOT NULL DEFAULT 'DISCOVERED',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(official_domain),
    UNIQUE(normalized_name, country)
);

CREATE TABLE IF NOT EXISTS company_domains (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    company_id INTEGER NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
    domain TEXT NOT NULL,
    is_primary INTEGER NOT NULL DEFAULT 1,
    source_url TEXT,
    created_at TEXT NOT NULL,
    UNIQUE(domain)
);

CREATE TABLE IF NOT EXISTS discovery_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    status TEXT NOT NULL,
    target_countries TEXT NOT NULL,
    target_industries TEXT NOT NULL,
    target_services TEXT NOT NULL,
    min_employees INTEGER NOT NULL,
    max_employees INTEGER NOT NULL,
    max_companies INTEGER NOT NULL,
    companies_discovered INTEGER NOT NULL DEFAULT 0,
    companies_researched INTEGER NOT NULL DEFAULT 0,
    error_message TEXT,
    started_at TEXT NOT NULL,
    finished_at TEXT
);

CREATE TABLE IF NOT EXISTS discovery_results (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id INTEGER NOT NULL REFERENCES discovery_runs(id) ON DELETE CASCADE,
    company_id INTEGER REFERENCES companies(id) ON DELETE SET NULL,
    source_name TEXT NOT NULL,
    search_query TEXT NOT NULL,
    result_title TEXT,
    result_url TEXT NOT NULL,
    snippet TEXT,
    domain TEXT,
    retrieved_at TEXT NOT NULL,
    UNIQUE(run_id, result_url)
);

CREATE TABLE IF NOT EXISTS sources (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_name TEXT NOT NULL UNIQUE,
    source_type TEXT NOT NULL,
    is_enabled INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL DEFAULT 'READY',
    last_error TEXT,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS evidence (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    company_id INTEGER NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
    source_url TEXT NOT NULL,
    source_type TEXT NOT NULL,
    evidence_category TEXT NOT NULL,
    extracted_text TEXT NOT NULL,
    fact_type TEXT NOT NULL DEFAULT 'FACT',
    extracted_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS contacts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    company_id INTEGER NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
    person_name TEXT,
    job_title TEXT,
    department TEXT,
    email TEXT,
    email_source_url TEXT,
    email_status TEXT NOT NULL DEFAULT 'UNKNOWN',
    email_confidence REAL,
    phone TEXT,
    phone_source_url TEXT,
    profile_url TEXT,
    source_url TEXT NOT NULL,
    date_found TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS job_postings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    company_id INTEGER NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
    ats_provider TEXT NOT NULL,
    job_title TEXT NOT NULL,
    department TEXT,
    location TEXT,
    description TEXT,
    job_url TEXT NOT NULL,
    posted_at TEXT,
    retrieved_at TEXT NOT NULL,
    UNIQUE(company_id, job_url)
);

CREATE TABLE IF NOT EXISTS business_signals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    company_id INTEGER NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
    signal_category TEXT NOT NULL,
    signal_strength TEXT NOT NULL,
    summary TEXT NOT NULL,
    explanation TEXT NOT NULL,
    evidence_ids TEXT NOT NULL,
    source_url TEXT NOT NULL,
    detected_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS ai_research_plans (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    company_id INTEGER NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
    iteration INTEGER NOT NULL DEFAULT 1,
    missing_fields TEXT NOT NULL,
    pages_to_inspect TEXT NOT NULL,
    source_categories TEXT NOT NULL,
    rationale TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS ai_assessments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    company_id INTEGER NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
    model_name TEXT NOT NULL,
    icp_fit TEXT NOT NULL,
    buying_intent TEXT NOT NULL,
    evidence_strength TEXT NOT NULL,
    summary TEXT NOT NULL,
    facts_json TEXT NOT NULL,
    inferences_json TEXT NOT NULL,
    supporting_evidence_ids TEXT NOT NULL,
    assessed_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS service_matches (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    company_id INTEGER NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
    service_name TEXT NOT NULL,
    confidence TEXT NOT NULL,
    explanation TEXT NOT NULL,
    missing_information TEXT,
    supporting_evidence_ids TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE(company_id, service_name)
);

CREATE TABLE IF NOT EXISTS lead_scores (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    company_id INTEGER NOT NULL UNIQUE REFERENCES companies(id) ON DELETE CASCADE,
    icp_fit_score INTEGER NOT NULL DEFAULT 0,
    industry_fit_score INTEGER NOT NULL DEFAULT 0,
    service_fit_score INTEGER NOT NULL DEFAULT 0,
    business_intent_score INTEGER NOT NULL DEFAULT 0,
    evidence_strength_score INTEGER NOT NULL DEFAULT 0,
    total_score INTEGER NOT NULL DEFAULT 0,
    classification TEXT NOT NULL,
    explanation TEXT NOT NULL,
    scored_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS research_tasks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id INTEGER REFERENCES discovery_runs(id) ON DELETE CASCADE,
    company_id INTEGER REFERENCES companies(id) ON DELETE CASCADE,
    task_type TEXT NOT NULL,
    status TEXT NOT NULL,
    iteration INTEGER NOT NULL DEFAULT 1,
    error_message TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS source_usage_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id INTEGER REFERENCES discovery_runs(id) ON DELETE SET NULL,
    source_name TEXT NOT NULL,
    action TEXT NOT NULL,
    query_or_url TEXT,
    status TEXT NOT NULL,
    records_returned INTEGER NOT NULL DEFAULT 0,
    error_message TEXT,
    logged_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS application_settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
"""


EXPECTED_TABLES = [
    "companies",
    "company_domains",
    "discovery_runs",
    "discovery_results",
    "sources",
    "evidence",
    "contacts",
    "job_postings",
    "business_signals",
    "ai_research_plans",
    "ai_assessments",
    "service_matches",
    "lead_scores",
    "research_tasks",
    "source_usage_logs",
    "application_settings",
]


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def get_connection(db_path: Path | None = None) -> sqlite3.Connection:
    path = db_path or get_settings().database_path
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=30.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute("PRAGMA busy_timeout = 30000;")
    conn.execute("PRAGMA journal_mode = WAL;")
    return conn


def init_db(db_path: Path | None = None) -> Path:
    settings = get_settings()
    path = db_path or settings.database_path
    with get_connection(path) as conn:
        conn.executescript(SCHEMA_SQL)
        now = utc_now()
        defaults = {
            "target_countries": json.dumps(list(TARGET_COUNTRIES.keys())),
            "target_industries": json.dumps(TARGET_INDUSTRIES),
            "target_services": json.dumps(TARGET_SERVICES),
            "min_employees": str(settings.min_employees),
            "max_employees": str(settings.max_employees),
            "max_companies_per_run": str(settings.max_companies_per_run),
            "max_pages_per_company": str(settings.max_pages_per_company),
            "max_text_length_per_llm_call": str(settings.max_text_length_per_llm_call),
            "max_research_iterations": str(settings.max_research_iterations),
            "crawl_delay_seconds": str(settings.crawl_delay_seconds),
        }
        for key, value in defaults.items():
            conn.execute(
                """
                INSERT INTO application_settings (key, value, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO NOTHING
                """,
                (key, value, now),
            )
        conn.commit()
    return path


def get_db_health(db_path: Path | None = None) -> dict[str, Any]:
    path = db_path or get_settings().database_path
    init_db(path)
    with get_connection(path) as conn:
        rows = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
        ).fetchall()
        existing_tables = [r["name"] for r in rows]
        counts: dict[str, int] = {}
        for table in existing_tables:
            counts[table] = conn.execute(f"SELECT COUNT(*) AS c FROM {table}").fetchone()["c"]
        missing = [t for t in EXPECTED_TABLES if t not in existing_tables]
        return {
            "ok": len(missing) == 0,
            "database_path": str(path),
            "table_count": len(existing_tables),
            "expected_table_count": len(EXPECTED_TABLES),
            "missing_tables": missing,
            "row_counts": counts,
        }
