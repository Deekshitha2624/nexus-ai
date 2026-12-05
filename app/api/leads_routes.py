from __future__ import annotations

import os
from typing import Any

from fastapi import APIRouter, HTTPException, Query

from app.campaigns.schema import ensure_v2_schema
from app.database import get_connection
from app.leads.funnel import build_funnel
from app.outreach.auto_send import auto_send_enabled, run_auto_outreach, sender_postal_address
from app.leads.verification import evaluate_leads, summarize_leads

leads_router = APIRouter(prefix="/api")


def _filter_leads(
    leads: list[dict[str, Any]],
    *,
    verified_only: bool,
    include_likely: bool,
    contact_ready: bool,
    country: str | None,
    query: str | None,
) -> list[dict[str, Any]]:
    out = leads
    if verified_only:
        allowed = {"VERIFIED", "LIKELY"} if include_likely else {"VERIFIED"}
        out = [lead for lead in out if lead["tier"] in allowed]
    if contact_ready:
        out = [lead for lead in out if lead["contact_ready"]]
    if country:
        out = [lead for lead in out if (lead["country"] or "").upper() == country.upper()]
    if query:
        needle = query.strip().lower()
        out = [
            lead
            for lead in out
            if needle in (lead["company_name"] or "").lower()
            or needle in (lead["domain"] or "").lower()
            or needle in (lead["industry"] or "").lower()
        ]
    return out


@leads_router.get("/leads/summary")
def api_leads_summary(min_score: int = Query(60, ge=0, le=100)) -> dict[str, Any]:
    with get_connection() as conn:
        ensure_v2_schema(conn)
        leads = evaluate_leads(conn, min_score=min_score)
        pipeline = {
            row["status"]: row["count"]
            for row in conn.execute(
                "SELECT status, COUNT(*) AS count FROM email_drafts GROUP BY status"
            ).fetchall()
        }
        sent = conn.execute(
            "SELECT COUNT(*) FROM outreach_messages WHERE status IN ('SENT', 'REPLIED')"
        ).fetchone()[0]
        replied = conn.execute(
            "SELECT COUNT(*) FROM outreach_messages WHERE reply_status = 'REPLIED'"
        ).fetchone()[0]
        campaigns = conn.execute(
            "SELECT status, COUNT(*) AS count FROM campaigns GROUP BY status"
        ).fetchall()
        gmail = conn.execute(
            "SELECT email_address, status FROM gmail_connections ORDER BY id DESC LIMIT 1"
        ).fetchone()
    return {
        "leads": summarize_leads(leads),
        "pipeline": {
            "drafts_pending_approval": pipeline.get("PENDING_APPROVAL", 0),
            "drafts_approved": pipeline.get("APPROVED", 0),
            "emails_sent": sent,
            "replies": replied,
        },
        "campaigns_by_status": {row["status"]: row["count"] for row in campaigns},
        "gmail": {
            "connected": bool(gmail and gmail["status"] == "CONNECTED"),
            "email_address": gmail["email_address"] if gmail else None,
        },
        "min_score": min_score,
    }


@leads_router.get("/leads")
def api_list_leads(
    min_score: int = Query(60, ge=0, le=100),
    verified_only: bool = Query(True),
    include_likely: bool = Query(True),
    contact_ready: bool = Query(False),
    country: str | None = Query(None, max_length=8),
    q: str | None = Query(None, max_length=120),
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
) -> dict[str, Any]:
    with get_connection() as conn:
        ensure_v2_schema(conn)
        leads = evaluate_leads(conn, min_score=min_score)
    matched = _filter_leads(
        leads,
        verified_only=verified_only,
        include_likely=include_likely,
        contact_ready=contact_ready,
        country=country,
        query=q,
    )
    page = matched[offset : offset + limit]
    for lead in page:
        lead.pop("evidence", None)
        lead.pop("explanation", None)
    return {"total": len(matched), "limit": limit, "offset": offset, "items": page}


@leads_router.get("/leads/funnel")
def api_funnel(
    campaign_id: int | None = Query(None),
    min_score: int = Query(60, ge=0, le=100),
) -> dict[str, Any]:
    with get_connection() as conn:
        ensure_v2_schema(conn)
        return build_funnel(conn, campaign_id=campaign_id, min_score=min_score)


@leads_router.get("/leads/{company_id}")
def api_get_lead(company_id: int, min_score: int = Query(60, ge=0, le=100)) -> dict[str, Any]:
    with get_connection() as conn:
        ensure_v2_schema(conn)
        leads = evaluate_leads(conn, min_score=min_score)
    lead = next((item for item in leads if item["id"] == company_id), None)
    if lead is None:
        raise HTTPException(status_code=404, detail="Company not found")
    return lead


@leads_router.get("/drafts")
def api_list_drafts(
    status: str | None = Query(None, max_length=32),
    campaign_id: int | None = Query(None),
    limit: int = Query(100, ge=1, le=500),
) -> list[dict[str, Any]]:
    sql = """
        SELECT d.id, d.campaign_id, d.company_id, d.recipient_email, d.recipient_name,
               d.recipient_role, d.subject, d.body, d.status, d.approved_at,
               d.created_at, d.updated_at, c.company_name, camp.name AS campaign_name
        FROM email_drafts d
        JOIN companies c ON c.id = d.company_id
        LEFT JOIN campaigns camp ON camp.id = d.campaign_id
        WHERE 1 = 1
    """
    params: list[Any] = []
    if status:
        sql += " AND d.status = ?"
        params.append(status)
    if campaign_id is not None:
        sql += " AND d.campaign_id = ?"
        params.append(campaign_id)
    sql += " ORDER BY d.id DESC LIMIT ?"
    params.append(limit)
    with get_connection() as conn:
        ensure_v2_schema(conn)
        return [dict(r) for r in conn.execute(sql, params).fetchall()]


@leads_router.get("/outreach/auto-status")
def api_auto_status() -> dict[str, Any]:
    return {
        "enabled": auto_send_enabled(),
        "postal_address_set": bool(sender_postal_address()),
        "daily_send_limit": int(os.getenv("GMAIL_DAILY_SEND_LIMIT", "50")),
    }


@leads_router.post("/outreach/auto-run")
def api_auto_run(min_score: int = Query(60, ge=0, le=100)) -> dict[str, Any]:
    with get_connection() as conn:
        ensure_v2_schema(conn)
        try:
            return run_auto_outreach(conn, min_score=min_score)
        except RuntimeError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
