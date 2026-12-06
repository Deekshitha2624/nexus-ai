"""Turn queued candidates into researched companies, then into drafts.

Each candidate goes through the same stages as the campaign pipeline. A failure
marks only that candidate FAILED (with the reason), and the batch continues.
Drafts are created only when a qualified company has a contact whose email passes
validation (MX_OK).
"""

from __future__ import annotations

from collections import Counter
from typing import Any

from app.database import utc_now
from app.discovery.deduplicator import infer_company_name_from_result, normalize_company_name
from app.discovery.identity_validator import validate_company_identity
from app.discovery.queue import log_event, next_batch, set_status
from app.intelligence.qualifier_v2 import classify_business_model_and_qualify
from app.outreach.email_generator import find_eligible_contact_for_company, generate_personalized_draft_for_company
from app.outreach.email_validation import is_sendable, validate_email
from app.research.runner import research_single_company
from app.signals.detector import collect_company_signals


def _ensure_company(conn: Any, row: Any) -> int:
    existing = conn.execute("SELECT id FROM companies WHERE official_domain = ?", (row["domain"],)).fetchone()
    if existing:
        return int(existing["id"])
    name = row["name"] or infer_company_name_from_result("", row["domain"])
    now = utc_now()
    cur = conn.execute(
        """
        INSERT INTO companies (company_name, normalized_name, official_domain, website_url,
                               country, industry, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            name,
            normalize_company_name(name) or row["domain"].split(".")[0],
            row["domain"],
            f"https://{row['domain']}/",
            row["country"] or "UNKNOWN",
            row["industry"],
            now,
            now,
        ),
    )
    return int(cur.lastrowid)


def _draft_if_sendable(conn: Any, company_id: int, campaign_id: int, ollama: Any) -> str:
    contact = find_eligible_contact_for_company(conn, company_id)
    if not contact:
        return "NO_PUBLIC_CONTACT"
    check = validate_email(conn, contact["email"])
    if not is_sendable(check):
        return f"EMAIL_{check['status']}"
    generate_personalized_draft_for_company(conn, campaign_id=campaign_id, company_id=company_id, ollama_client=ollama)
    return "DRAFTED"


def process_queue(
    conn: Any,
    *,
    limit: int,
    crawler: Any,
    ollama: Any,
    campaign_id: int | None = None,
    timeout_seconds: float = 15.0,
    min_score: int = 60,
    max_text_chars: int = 6000,
) -> dict[str, int]:
    stats: Counter = Counter()
    for row in next_batch(conn, limit):
        set_status(conn, row["id"], "PROCESSING")
        conn.commit()
        try:
            company_id = _ensure_company(conn, row)
            company = conn.execute("SELECT * FROM companies WHERE id = ?", (company_id,)).fetchone()
            validate_company_identity(conn, company, timeout_seconds=timeout_seconds)
            company = conn.execute("SELECT * FROM companies WHERE id = ?", (company_id,)).fetchone()
            research_single_company(conn, company, crawler)
            collect_company_signals(conn, company, crawler, timeout_seconds=timeout_seconds)
            qual = classify_business_model_and_qualify(
                conn, company_id, min_score=min_score, ollama_client=ollama, max_text_chars=max_text_chars
            )
            set_status(conn, row["id"], "RESEARCHED", company_id=company_id)
            log_event(conn, "RESEARCHED", source=row["source"], domain=row["domain"])
            stats["RESEARCHED"] += 1

            if qual.get("qualified") and campaign_id is not None:
                outcome = _draft_if_sendable(conn, company_id, campaign_id, ollama)
                event = "DRAFTED" if outcome == "DRAFTED" else "NOT_DRAFTED"
                log_event(conn, event, source=row["source"], domain=row["domain"], reason=outcome)
                stats[outcome] += 1
        except Exception as exc:
            message = str(exc)[:500] or type(exc).__name__
            set_status(conn, row["id"], "FAILED", error=message)
            log_event(conn, "FAILED", source=row["source"], domain=row["domain"], reason=message[:200])
            stats["FAILED"] += 1
        conn.commit()
    return dict(stats)
