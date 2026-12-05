from __future__ import annotations

import json
import os
from typing import Any

from app.agents.ollama_client import OllamaClient
from app.database import utc_now
from app.intelligence.validation import build_evidence_context, filter_valid_evidence_ids


def find_eligible_contact_for_company(conn: Any, company_id: int) -> dict[str, Any] | None:
    """Return highest-priority non-suppressed public email contact for a company."""
    rows = conn.execute(
        """
        SELECT ct.*
        FROM contacts ct
        WHERE ct.company_id = ?
          AND ct.email IS NOT NULL
          AND TRIM(ct.email) != ''
          AND ct.is_suppressed = 0
          AND ct.email_status IN ('PUBLICLY_LISTED', 'FORMAT_VALID', 'DOMAIN_CHECKED', 'MAILBOX_VERIFIED')
          AND LOWER(ct.email) NOT IN (SELECT LOWER(email) FROM suppression_records)
        ORDER BY (ct.person_name IS NOT NULL) DESC, ct.id ASC
        LIMIT 1
        """,
        (company_id,),
    ).fetchone()
    return dict(rows) if rows else None


def generate_personalized_draft_for_company(
    conn: Any,
    *,
    campaign_id: int | None,
    company_id: int,
    ollama_client: OllamaClient | None = None,
) -> dict[str, Any]:
    comp = conn.execute("SELECT * FROM companies WHERE id = ?", (company_id,)).fetchone()
    if not comp:
        raise ValueError(f"Company {company_id} not found")

    contact = find_eligible_contact_for_company(conn, company_id)
    if not contact:
        return {"status": "NO_ELIGIBLE_CONTACT", "company_id": company_id}

    recipient_email = contact["email"].strip().lower()
    existing = conn.execute(
        "SELECT id, status FROM email_drafts WHERE campaign_id IS ? AND company_id = ? AND recipient_email = ?",
        (campaign_id, company_id, recipient_email),
    ).fetchone()
    if existing:
        return {"status": "ALREADY_EXISTS", "draft_id": existing["id"], "draft_status": existing["status"]}

    svc_row = conn.execute(
        "SELECT service_name, explanation FROM service_matches WHERE company_id = ? ORDER BY id ASC LIMIT 1",
        (company_id,),
    ).fetchone()
    rec_service = svc_row["service_name"] if svc_row else "IT Consulting"
    evidence_context, valid_ids = build_evidence_context(conn, company_id, max_chars=3000)

    sender_name = os.getenv("GMAIL_SENDER_NAME", "TECTHA SANVANTIS PRIVATE LIMITED").strip()
    recipient_name = contact.get("person_name") or ""
    recipient_role = contact.get("job_title") or ""

    client = ollama_client or OllamaClient()
    prompt = f"""Write a concise, personalized B2B outreach email for {sender_name}.

Target Company: {comp['company_name']} ({comp['official_domain']})
Industry: {comp['industry']}
Recipient Name: {recipient_name or 'Team'}
Recipient Role: {recipient_role or 'Leadership / Business Contact'}
Recommended Service: {rec_service}
Company-Specific Evidence:
{evidence_context[:2200]}

STRICT RULES:
1. Reference ONLY verified facts from the evidence above.
2. Never invent a problem, previous conversation, or personal relationship.
3. Keep it concise (under 150 words), natural, and non-pushy.
4. Include sender identity ({sender_name}) and a polite opt-out sentence ("If this isn't relevant, reply with 'unsubscribe' and we won't reach out again.").
5. Cite valid integer evidence IDs used.

Return valid JSON only:
{{
  "subject": "...",
  "body": "...",
  "personalization_reason": "...",
  "supporting_evidence_ids": [1]
}}"""

    try:
        resp = client.chat(
            [
                {"role": "system", "content": "You write evidence-grounded B2B outreach emails. Output valid JSON only."},
                {"role": "user", "content": prompt},
            ],
            json_mode=True,
            temperature=0.2,
        )
        parsed = resp.get("parsed") or {}
        subject = str(parsed.get("subject") or f"Technology collaboration with {comp['company_name']}").strip()[:240]
        body = str(parsed.get("body") or "").strip()
        reason = str(parsed.get("personalization_reason") or "Grounded in official company website research.").strip()
        sup_ids = filter_valid_evidence_ids(parsed.get("supporting_evidence_ids"), valid_ids)
        if not sup_ids and valid_ids:
            sup_ids = sorted(valid_ids)[:2]
    except Exception as exc:
        greeting = f"Hi {recipient_name}," if recipient_name else f"Hello {comp['company_name']} team,"
        subject = f"Exploring {rec_service} for {comp['company_name']}"
        body = (
            f"{greeting}\n\n"
            f"I'm reaching out from {sender_name} after reviewing {comp['company_name']}'s public work at {comp['official_domain']}.\n\n"
            f"We support organizations in {comp['industry'] or 'technology'} with {rec_service}. "
            f"If a brief introductory conversation could be useful, please let me know.\n\n"
            f"If this isn't relevant, reply with 'unsubscribe' and I won't follow up.\n\n"
            f"Best regards,\n{sender_name}"
        )
        reason = f"Template fallback grounded in official domain (Ollama error: {exc})."
        sup_ids = sorted(valid_ids)[:2]

    if "unsubscribe" not in body.lower() and "opt out" not in body.lower():
        body += "\n\nIf this isn't relevant, please reply 'unsubscribe' and I will remove you from future outreach."

    now = utc_now()
    cur = conn.execute(
        """
        INSERT INTO email_drafts (
            campaign_id, company_id, contact_id, recipient_email,
            recipient_name, recipient_role, recommended_service,
            subject, body, personalization_reason, supporting_evidence_ids,
            status, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'PENDING_APPROVAL', ?, ?)
        """,
        (
            campaign_id,
            company_id,
            contact["id"],
            recipient_email,
            recipient_name,
            recipient_role,
            rec_service,
            subject,
            body,
            reason,
            json.dumps(sup_ids),
            now,
            now,
        ),
    )
    conn.commit()
    return {"status": "GENERATED", "draft_id": int(cur.lastrowid), "recipient_email": recipient_email}
