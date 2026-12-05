from __future__ import annotations

from typing import Any

from app.dashboard.queries import prepare_all_schemas


def ensure_v2_schema(conn: Any) -> None:
    """Idempotently migrate SQLite to NEXUS AI 2.0 schema, preserving all existing data."""
    prepare_all_schemas(conn)

    comp_cols = {r["name"] for r in conn.execute("PRAGMA table_info(companies)").fetchall()}
    if "business_model" not in comp_cols:
        conn.execute("ALTER TABLE companies ADD COLUMN business_model TEXT NOT NULL DEFAULT 'UNKNOWN'")

    ct_cols = {r["name"] for r in conn.execute("PRAGMA table_info(contacts)").fetchall()}
    if "is_suppressed" not in ct_cols:
        conn.execute("ALTER TABLE contacts ADD COLUMN is_suppressed INTEGER NOT NULL DEFAULT 0")

    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS campaigns (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'CREATED',
            target_lead_count INTEGER NOT NULL DEFAULT 30,
            min_score INTEGER NOT NULL DEFAULT 60,
            max_discovery_attempts INTEGER NOT NULL DEFAULT 15,
            max_pages_per_company INTEGER NOT NULL DEFAULT 8,
            require_contact INTEGER NOT NULL DEFAULT 0,
            completion_reason TEXT,
            companies_discovered INTEGER NOT NULL DEFAULT 0,
            companies_researched INTEGER NOT NULL DEFAULT 0,
            qualified_leads_count INTEGER NOT NULL DEFAULT 0,
            rejected_count INTEGER NOT NULL DEFAULT 0,
            review_count INTEGER NOT NULL DEFAULT 0,
            no_contact_count INTEGER NOT NULL DEFAULT 0,
            control_signal TEXT NOT NULL DEFAULT 'RUN',
            created_at TEXT NOT NULL,
            started_at TEXT,
            finished_at TEXT,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS campaign_configurations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            campaign_id INTEGER NOT NULL UNIQUE REFERENCES campaigns(id) ON DELETE CASCADE,
            countries_json TEXT NOT NULL,
            industries_json TEXT NOT NULL,
            min_employees INTEGER NOT NULL DEFAULT 15,
            max_employees INTEGER NOT NULL DEFAULT 1000,
            services_json TEXT NOT NULL,
            target_roles_json TEXT NOT NULL,
            outreach_settings_json TEXT NOT NULL,
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS campaign_companies (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            campaign_id INTEGER NOT NULL REFERENCES campaigns(id) ON DELETE CASCADE,
            company_id INTEGER NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
            stage TEXT NOT NULL DEFAULT 'DISCOVERED',
            status TEXT NOT NULL DEFAULT 'IN_PROGRESS',
            failure_reason TEXT,
            is_new_discovery INTEGER NOT NULL DEFAULT 1,
            updated_at TEXT NOT NULL,
            UNIQUE(campaign_id, company_id)
        );

        CREATE TABLE IF NOT EXISTS email_drafts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            campaign_id INTEGER REFERENCES campaigns(id) ON DELETE CASCADE,
            company_id INTEGER NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
            contact_id INTEGER REFERENCES contacts(id) ON DELETE SET NULL,
            recipient_email TEXT NOT NULL,
            recipient_name TEXT,
            recipient_role TEXT,
            recommended_service TEXT,
            subject TEXT NOT NULL,
            body TEXT NOT NULL,
            personalization_reason TEXT,
            supporting_evidence_ids TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'GENERATED',
            approved_at TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            UNIQUE(campaign_id, company_id, recipient_email)
        );

        CREATE TABLE IF NOT EXISTS outreach_messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            draft_id INTEGER UNIQUE REFERENCES email_drafts(id) ON DELETE CASCADE,
            campaign_id INTEGER REFERENCES campaigns(id) ON DELETE SET NULL,
            company_id INTEGER NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
            contact_id INTEGER REFERENCES contacts(id) ON DELETE SET NULL,
            recipient_email TEXT NOT NULL,
            subject TEXT NOT NULL,
            gmail_message_id TEXT,
            gmail_thread_id TEXT,
            status TEXT NOT NULL DEFAULT 'SENT',
            sent_at TEXT,
            reply_status TEXT NOT NULL DEFAULT 'NO_REPLY',
            reply_timestamp TEXT,
            reply_snippet TEXT,
            last_error TEXT,
            follow_up_eligible INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS gmail_connections (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            email_address TEXT,
            status TEXT NOT NULL DEFAULT 'DISCONNECTED',
            scopes_json TEXT,
            token_path TEXT,
            connected_at TEXT,
            last_checked_at TEXT,
            last_error TEXT
        );

        CREATE TABLE IF NOT EXISTS suppression_records (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            email TEXT NOT NULL UNIQUE,
            reason TEXT NOT NULL,
            source TEXT NOT NULL,
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS audit_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            entity_type TEXT NOT NULL,
            entity_id INTEGER,
            action TEXT NOT NULL,
            details_json TEXT,
            created_at TEXT NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_campaign_companies_cid ON campaign_companies(campaign_id);
        CREATE INDEX IF NOT EXISTS idx_email_drafts_cid_status ON email_drafts(campaign_id, status);
        CREATE INDEX IF NOT EXISTS idx_outreach_messages_thread ON outreach_messages(gmail_thread_id);
        """
    )
    conn.commit()
