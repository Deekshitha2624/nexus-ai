"""Opt-in automatic outreach.

Off by default. When AUTO_SEND_ENABLED=true it:
  1. approves PENDING_APPROVAL drafts that meet strict rules, up to a per-cycle cap;
  2. sends approved drafts through send_approved_drafts(), which still enforces
     GMAIL_DAILY_SEND_LIMIT, the suppression list and duplicate-send prevention.

Strict rules for auto-approval (all required):
  - the company is tier VERIFIED (name confirmed, own-site evidence, qualified);
  - the recipient is a publicly listed email on the company's own domain;
  - the draft contains an opt-out line;
  - SENDER_POSTAL_ADDRESS is set, and is appended to the draft footer.
Anything else stays PENDING_APPROVAL for a human.
"""

from __future__ import annotations

import os
from typing import Any

from app.database import utc_now
from app.leads.verification import evaluate_leads, host_belongs_to, normalize_host
from app.outreach.email_validation import is_sendable, validate_email
from app.outreach.gmail_service import send_approved_drafts
from app.outreach.warmup import effective_daily_cap

OPT_OUT_MARKERS = ("unsubscribe", "opt out")


def auto_send_enabled() -> bool:
    return os.getenv("AUTO_SEND_ENABLED", "false").strip().lower() == "true"


def sender_postal_address() -> str | None:
    value = os.getenv("SENDER_POSTAL_ADDRESS", "").strip()
    return value or None


def _has_opt_out(body: str) -> bool:
    lower = body.lower()
    return any(marker in lower for marker in OPT_OUT_MARKERS)


def _append_postal_footer(body: str, address: str) -> str:
    if address.lower() in body.lower():
        return body
    return f"{body.rstrip()}\n\n{address}"


def eligible_drafts_for_auto_approval(conn: Any, *, min_score: int = 60, limit: int = 10) -> list[dict[str, Any]]:
    leads = {lead["id"]: lead for lead in evaluate_leads(conn, min_score=min_score)}
    drafts = conn.execute(
        """
        SELECT d.id, d.company_id, d.recipient_email, d.subject, d.body
        FROM email_drafts d
        WHERE d.status = 'PENDING_APPROVAL'
        ORDER BY d.id ASC
        """
    ).fetchall()
    picked: list[dict[str, Any]] = []
    for d in drafts:
        lead = leads.get(d["company_id"])
        if not lead or lead["tier"] != "VERIFIED":
            continue
        domain = lead["domain"]
        email = (d["recipient_email"] or "").strip().lower()
        email_domain = email.split("@")[-1] if "@" in email else None
        if not email_domain or not host_belongs_to(email_domain, domain):
            continue
        listed = any(
            (ct["email"] or "").lower() == email and ct["email_status"] == "PUBLICLY_LISTED"
            for ct in lead["contacts"]
        )
        if not listed or not _has_opt_out(d["body"] or ""):
            continue
        if not is_sendable(validate_email(conn, email)):
            continue
        picked.append(dict(d))
        if len(picked) >= limit:
            break
    return picked


def run_auto_outreach(conn: Any, *, min_score: int = 60, approve_cap: int = 10, service: Any = None) -> dict[str, Any]:
    if not auto_send_enabled():
        return {"enabled": False, "approved": 0, "sent": 0, "reason": "AUTO_SEND_ENABLED is not true."}

    address = sender_postal_address()
    if not address:
        return {"enabled": True, "approved": 0, "sent": 0, "reason": "Set SENDER_POSTAL_ADDRESS in .env before auto-send."}

    warm = effective_daily_cap(conn)
    if warm["remaining"] <= 0:
        return {"enabled": True, "approved": 0, "sent": 0, "reason": f"Warm-up cap reached for today ({warm['cap']})."}
    candidates = eligible_drafts_for_auto_approval(conn, min_score=min_score, limit=min(approve_cap, warm["remaining"]))
    now = utc_now()
    for d in candidates:
        body = _append_postal_footer(d["body"], address)
        conn.execute(
            "UPDATE email_drafts SET status = 'APPROVED', approved_at = ?, body = ?, updated_at = ? WHERE id = ? AND status = 'PENDING_APPROVAL'",
            (now, body, now, d["id"]),
        )
    conn.commit()

    result = send_approved_drafts(conn, service=service)
    return {
        "enabled": True,
        "approved": len(candidates),
        "sent": result.get("sent", 0),
        "failed": result.get("failed", 0),
        "reason": result.get("reason"),
    }
