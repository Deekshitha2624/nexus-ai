from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, HTTPException

from app.agents.ollama_client import OllamaClient
from app.campaigns.models import (
    BatchApproveRequest,
    CampaignCreateRequest,
    EmailDraftUpdateRequest,
    SuppressionRequest,
)
from app.campaigns.orchestrator import (
    cancel_campaign,
    create_campaign,
    get_campaign,
    pause_campaign,
    start_campaign_run,
)
from app.campaigns.schema import ensure_v2_schema
from app.dashboard.queries import get_company_detail, get_overview_metrics, get_review_queue
from app.database import get_connection, get_db_health, utc_now
from app.outreach.email_generator import generate_personalized_draft_for_company
from app.outreach.gmail_service import (
    connect_gmail,
    disconnect_gmail,
    get_gmail_status,
    send_approved_drafts,
    sync_gmail_replies,
)

v2_router = APIRouter(prefix="/api")


# --- Campaigns ---
@v2_router.post("/campaigns")
def api_create_campaign(req: CampaignCreateRequest) -> dict[str, Any]:
    with get_connection() as conn:
        return create_campaign(conn, req)


@v2_router.get("/campaigns")
def api_list_campaigns() -> list[dict[str, Any]]:
    with get_connection() as conn:
        ensure_v2_schema(conn)
        rows = conn.execute("SELECT * FROM campaigns ORDER BY id DESC").fetchall()
        return [dict(r) for r in rows]


@v2_router.get("/campaigns/{campaign_id}")
def api_get_campaign(campaign_id: int) -> dict[str, Any]:
    with get_connection() as conn:
        camp = get_campaign(conn, campaign_id)
        if not camp:
            raise HTTPException(status_code=404, detail="Campaign not found")
        return camp


@v2_router.post("/campaigns/{campaign_id}/run")
def api_run_campaign(campaign_id: int) -> dict[str, Any]:
    try:
        return start_campaign_run(campaign_id, run_in_background=True)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@v2_router.post("/campaigns/{campaign_id}/pause")
def api_pause_campaign(campaign_id: int) -> dict[str, Any]:
    with get_connection() as conn:
        try:
            return pause_campaign(conn, campaign_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc


@v2_router.post("/campaigns/{campaign_id}/resume")
def api_resume_campaign(campaign_id: int) -> dict[str, Any]:
    try:
        return start_campaign_run(campaign_id, run_in_background=True)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@v2_router.post("/campaigns/{campaign_id}/cancel")
def api_cancel_campaign(campaign_id: int) -> dict[str, Any]:
    with get_connection() as conn:
        try:
            return cancel_campaign(conn, campaign_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc


@v2_router.get("/campaigns/{campaign_id}/progress")
def api_campaign_progress(campaign_id: int) -> dict[str, Any]:
    with get_connection() as conn:
        camp = get_campaign(conn, campaign_id)
        if not camp:
            raise HTTPException(status_code=404, detail="Campaign not found")
        stages = [
            dict(r)
            for r in conn.execute(
                "SELECT stage, status, COUNT(*) AS count FROM campaign_companies WHERE campaign_id = ? GROUP BY stage, status",
                (campaign_id,),
            ).fetchall()
        ]
        contacts_found = conn.execute(
            """
            SELECT COUNT(*) FROM contacts ct
            JOIN campaign_companies cc ON cc.company_id = ct.company_id
            WHERE cc.campaign_id = ?
            """,
            (campaign_id,),
        ).fetchone()[0]
        drafts_generated = conn.execute(
            "SELECT COUNT(*) FROM email_drafts WHERE campaign_id = ?",
            (campaign_id,),
        ).fetchone()[0]
        verified_identity_count = conn.execute(
            """
            SELECT COUNT(*) FROM campaign_companies cc
            JOIN companies c ON c.id = cc.company_id
            WHERE cc.campaign_id = ? AND c.identity_status = 'VERIFIED'
            """,
            (campaign_id,),
        ).fetchone()[0]
        emails_sent_count = conn.execute(
            "SELECT COUNT(*) FROM outreach_messages WHERE campaign_id = ? AND status IN ('SENT', 'REPLIED')",
            (campaign_id,),
        ).fetchone()[0]
        attempts_used = conn.execute(
            """
            SELECT COUNT(*) FROM source_usage_logs
            WHERE source_name = 'duckduckgo' AND logged_at >= COALESCE(?, '')
            """,
            (camp.get("started_at") or camp["created_at"],),
        ).fetchone()[0]
        recent_errors = [
            dict(r)
            for r in conn.execute(
                """
                SELECT c.company_name, cc.stage, cc.failure_reason, cc.updated_at
                FROM campaign_companies cc
                JOIN companies c ON c.id = cc.company_id
                WHERE cc.campaign_id = ? AND cc.failure_reason IS NOT NULL
                ORDER BY cc.updated_at DESC LIMIT 10
                """,
                (campaign_id,),
            ).fetchall()
        ]
        rejected_companies = [
            dict(r)
            for r in conn.execute(
                """
                SELECT c.company_name, c.official_domain, ls.total_score, ls.explanation
                FROM campaign_companies cc
                JOIN companies c ON c.id = cc.company_id
                JOIN lead_scores ls ON ls.company_id = c.id
                WHERE cc.campaign_id = ? AND ls.classification = 'LOW PRIORITY'
                ORDER BY ls.total_score ASC
                """,
                (campaign_id,),
            ).fetchall()
        ]
        return {
            "campaign_id": campaign_id,
            "name": camp["name"],
            "status": camp["status"],
            "target_lead_count": camp["target_lead_count"],
            "max_discovery_attempts": camp["max_discovery_attempts"],
            "discovery_attempts_used": min(int(attempts_used), int(camp["max_discovery_attempts"])),
            "companies_discovered": camp["companies_discovered"],
            "verified_identity_count": verified_identity_count,
            "companies_researched": camp["companies_researched"],
            "contacts_found": contacts_found,
            "qualified_leads_count": camp["qualified_leads_count"],
            "rejected_count": camp["rejected_count"],
            "review_count": camp["review_count"],
            "no_contact_count": camp["no_contact_count"],
            "drafts_generated": drafts_generated,
            "emails_sent_count": emails_sent_count,
            "last_activity_at": camp["updated_at"],
            "completion_reason": camp["completion_reason"],
            "stages": stages,
            "recent_errors": recent_errors,
            "rejected_companies": rejected_companies,
        }


# --- Companies & Contacts ---
@v2_router.get("/companies")
def api_list_companies() -> list[dict[str, Any]]:
    with get_connection() as conn:
        ensure_v2_schema(conn)
        rows = conn.execute(
            """
            SELECT c.*, ls.total_score, ls.classification, ls.explanation AS score_explanation,
                   (SELECT sm.service_name FROM service_matches sm WHERE sm.company_id = c.id ORDER BY sm.id ASC LIMIT 1) AS recommended_service,
                   (SELECT COUNT(*) FROM contacts ct WHERE ct.company_id = c.id AND ct.email IS NOT NULL AND TRIM(ct.email) != '') AS email_count,
                   (SELECT COUNT(*) FROM contacts ct WHERE ct.company_id = c.id AND ct.phone IS NOT NULL AND TRIM(ct.phone) != '') AS phone_count
            FROM companies c LEFT JOIN lead_scores ls ON ls.company_id = c.id
            ORDER BY c.id DESC
            """
        ).fetchall()
        return [dict(r) for r in rows]


@v2_router.get("/companies/{company_id}")
def api_get_company(company_id: int) -> dict[str, Any]:
    with get_connection() as conn:
        detail = get_company_detail(conn, company_id)
        if not detail:
            raise HTTPException(status_code=404, detail="Company not found")
        drafts = [
            dict(r)
            for r in conn.execute(
                "SELECT id, campaign_id, recipient_email, subject, status, recommended_service, created_at FROM email_drafts WHERE company_id = ? ORDER BY id DESC",
                (company_id,),
            ).fetchall()
        ]
        detail["email_drafts"] = drafts
        return detail


@v2_router.get("/campaigns/{campaign_id}/companies")
def api_campaign_companies(campaign_id: int) -> list[dict[str, Any]]:
    with get_connection() as conn:
        ensure_v2_schema(conn)
        rows = conn.execute(
            """
            SELECT c.*, cc.stage, cc.status AS pipeline_status, cc.failure_reason,
                   ls.total_score, ls.classification, ls.explanation AS score_explanation,
                   (SELECT sm.service_name FROM service_matches sm WHERE sm.company_id = c.id ORDER BY sm.id ASC LIMIT 1) AS recommended_service,
                   (SELECT COUNT(*) FROM contacts ct WHERE ct.company_id = c.id AND ct.email IS NOT NULL AND TRIM(ct.email) != '') AS email_count,
                   (SELECT COUNT(*) FROM contacts ct WHERE ct.company_id = c.id AND ct.phone IS NOT NULL AND TRIM(ct.phone) != '') AS phone_count
            FROM campaign_companies cc
            JOIN companies c ON c.id = cc.company_id
            LEFT JOIN lead_scores ls ON ls.company_id = c.id
            WHERE cc.campaign_id = ?
            ORDER BY cc.id ASC
            """,
            (campaign_id,),
        ).fetchall()
        return [dict(r) for r in rows]


@v2_router.get("/contacts")
def api_list_all_contacts() -> list[dict[str, Any]]:
    with get_connection() as conn:
        ensure_v2_schema(conn)
        rows = conn.execute(
            """
            SELECT ct.*, c.company_name, c.country, c.official_domain,
                   ls.total_score, ls.classification
            FROM contacts ct
            JOIN companies c ON c.id = ct.company_id
            LEFT JOIN lead_scores ls ON ls.company_id = c.id
            ORDER BY c.id ASC, ct.id ASC
            """
        ).fetchall()
        return [dict(r) for r in rows]


@v2_router.get("/companies/{company_id}/contacts")
def api_company_contacts(company_id: int) -> list[dict[str, Any]]:
    with get_connection() as conn:
        ensure_v2_schema(conn)
        rows = conn.execute("SELECT * FROM contacts WHERE company_id = ? ORDER BY id ASC", (company_id,)).fetchall()
        return [dict(r) for r in rows]


@v2_router.get("/campaigns/{campaign_id}/contacts")
def api_campaign_contacts(campaign_id: int) -> list[dict[str, Any]]:
    with get_connection() as conn:
        ensure_v2_schema(conn)
        rows = conn.execute(
            """
            SELECT ct.*, c.company_name, c.country, c.official_domain,
                   ls.total_score, ls.classification
            FROM contacts ct
            JOIN campaign_companies cc ON cc.company_id = ct.company_id
            JOIN companies c ON c.id = ct.company_id
            LEFT JOIN lead_scores ls ON ls.company_id = c.id
            WHERE cc.campaign_id = ?
            ORDER BY ct.id ASC
            """,
            (campaign_id,),
        ).fetchall()
        return [dict(r) for r in rows]


# --- Qualification ---
@v2_router.get("/campaigns/{campaign_id}/qualified-leads")
def api_campaign_qualified_leads(campaign_id: int) -> list[dict[str, Any]]:
    with get_connection() as conn:
        ensure_v2_schema(conn)
        camp = get_campaign(conn, campaign_id)
        if not camp:
            raise HTTPException(status_code=404, detail="Campaign not found")
        rows = conn.execute(
            """
            SELECT c.*, ls.total_score, ls.classification, ls.explanation
            FROM campaign_companies cc
            JOIN companies c ON c.id = cc.company_id
            JOIN lead_scores ls ON ls.company_id = c.id
            WHERE cc.campaign_id = ?
              AND ls.total_score >= ?
              AND ls.classification IN ('HIGH PRIORITY', 'POTENTIAL')
            ORDER BY ls.total_score DESC
            """,
            (campaign_id, camp["min_score"]),
        ).fetchall()
        return [dict(r) for r in rows]


@v2_router.get("/campaigns/{campaign_id}/review-queue")
def api_campaign_review_queue(campaign_id: int) -> list[dict[str, Any]]:
    with get_connection() as conn:
        ensure_v2_schema(conn)
        cids = {
            r["company_id"]
            for r in conn.execute("SELECT company_id FROM campaign_companies WHERE campaign_id = ?", (campaign_id,)).fetchall()
        }
        return [item for item in get_review_queue(conn) if item["id"] in cids]


# --- Email Drafts & Sending ---
@v2_router.post("/campaigns/{campaign_id}/generate-emails")
def api_generate_emails(campaign_id: int) -> dict[str, Any]:
    with get_connection() as conn:
        ensure_v2_schema(conn)
        camp = get_campaign(conn, campaign_id)
        if not camp:
            raise HTTPException(status_code=404, detail="Campaign not found")
        qualified = conn.execute(
            """
            SELECT cc.company_id
            FROM campaign_companies cc
            JOIN lead_scores ls ON ls.company_id = cc.company_id
            WHERE cc.campaign_id = ?
              AND ls.total_score >= ?
              AND ls.classification IN ('HIGH PRIORITY', 'POTENTIAL')
            """,
            (campaign_id, camp["min_score"]),
        ).fetchall()
        results = [
            generate_personalized_draft_for_company(conn, campaign_id=campaign_id, company_id=int(r["company_id"]))
            for r in qualified
        ]
        return {"campaign_id": campaign_id, "processed": len(results), "results": results}


@v2_router.get("/campaigns/{campaign_id}/email-drafts")
def api_list_campaign_drafts(campaign_id: int) -> list[dict[str, Any]]:
    with get_connection() as conn:
        ensure_v2_schema(conn)
        rows = conn.execute(
            """
            SELECT ed.*, c.company_name
            FROM email_drafts ed JOIN companies c ON c.id = ed.company_id
            WHERE ed.campaign_id = ?
            ORDER BY ed.id ASC
            """,
            (campaign_id,),
        ).fetchall()
        return [dict(r) for r in rows]


@v2_router.get("/email-drafts/{draft_id}")
def api_get_draft(draft_id: int) -> dict[str, Any]:
    with get_connection() as conn:
        ensure_v2_schema(conn)
        row = conn.execute("SELECT * FROM email_drafts WHERE id = ?", (draft_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Draft not found")
        return dict(row)


@v2_router.patch("/email-drafts/{draft_id}")
def api_update_draft(draft_id: int, req: EmailDraftUpdateRequest) -> dict[str, Any]:
    with get_connection() as conn:
        ensure_v2_schema(conn)
        row = conn.execute("SELECT * FROM email_drafts WHERE id = ?", (draft_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Draft not found")
        if row["status"] == "SENT":
            raise HTTPException(status_code=409, detail="Cannot edit an already sent email")
        conn.execute(
            "UPDATE email_drafts SET subject = COALESCE(?, subject), body = COALESCE(?, body), updated_at = ? WHERE id = ?",
            (req.subject, req.body, utc_now(), draft_id),
        )
        conn.commit()
        return dict(conn.execute("SELECT * FROM email_drafts WHERE id = ?", (draft_id,)).fetchone())


@v2_router.post("/email-drafts/{draft_id}/approve")
def api_approve_draft(draft_id: int) -> dict[str, Any]:
    with get_connection() as conn:
        ensure_v2_schema(conn)
        row = conn.execute("SELECT * FROM email_drafts WHERE id = ?", (draft_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Draft not found")
        if row["status"] == "SENT":
            raise HTTPException(status_code=409, detail="Draft already sent")
        now = utc_now()
        conn.execute("UPDATE email_drafts SET status = 'APPROVED', approved_at = ?, updated_at = ? WHERE id = ?", (now, now, draft_id))
        conn.commit()
        return dict(conn.execute("SELECT * FROM email_drafts WHERE id = ?", (draft_id,)).fetchone())


@v2_router.post("/email-drafts/{draft_id}/reject")
def api_reject_draft(draft_id: int) -> dict[str, Any]:
    with get_connection() as conn:
        ensure_v2_schema(conn)
        row = conn.execute("SELECT * FROM email_drafts WHERE id = ?", (draft_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Draft not found")
        if row["status"] == "SENT":
            raise HTTPException(status_code=409, detail="Cannot reject an already sent email")
        conn.execute("UPDATE email_drafts SET status = 'CANCELLED', updated_at = ? WHERE id = ?", (utc_now(), draft_id))
        conn.commit()
        return dict(conn.execute("SELECT * FROM email_drafts WHERE id = ?", (draft_id,)).fetchone())


@v2_router.post("/campaigns/{campaign_id}/approve-emails")
def api_batch_approve_emails(campaign_id: int, req: BatchApproveRequest) -> dict[str, Any]:
    with get_connection() as conn:
        ensure_v2_schema(conn)
        now = utc_now()
        approved = 0
        for did in req.draft_ids:
            cur = conn.execute(
                "UPDATE email_drafts SET status = 'APPROVED', approved_at = ?, updated_at = ? WHERE id = ? AND campaign_id = ? AND status != 'SENT'",
                (now, now, did, campaign_id),
            )
            approved += cur.rowcount
        conn.commit()
        return {"campaign_id": campaign_id, "approved_count": approved}


@v2_router.post("/campaigns/{campaign_id}/send-approved")
def api_send_approved(campaign_id: int) -> dict[str, Any]:
    with get_connection() as conn:
        ensure_v2_schema(conn)
        try:
            return send_approved_drafts(conn, campaign_id=campaign_id)
        except RuntimeError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc


# --- Gmail & Suppression ---
@v2_router.get("/gmail/status")
def api_gmail_status() -> dict[str, Any]:
    with get_connection() as conn:
        ensure_v2_schema(conn)
        return get_gmail_status(conn)


@v2_router.post("/gmail/connect")
def api_gmail_connect() -> dict[str, Any]:
    with get_connection() as conn:
        ensure_v2_schema(conn)
        try:
            return connect_gmail(conn)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc


@v2_router.post("/gmail/disconnect")
def api_gmail_disconnect() -> dict[str, Any]:
    with get_connection() as conn:
        ensure_v2_schema(conn)
        return disconnect_gmail(conn)


@v2_router.post("/gmail/sync-replies")
def api_gmail_sync_replies() -> dict[str, Any]:
    with get_connection() as conn:
        ensure_v2_schema(conn)
        try:
            return sync_gmail_replies(conn)
        except RuntimeError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc


@v2_router.get("/outreach/messages")
def api_list_outreach_messages() -> list[dict[str, Any]]:
    with get_connection() as conn:
        ensure_v2_schema(conn)
        rows = conn.execute(
            """
            SELECT om.*, c.company_name
            FROM outreach_messages om
            JOIN companies c ON c.id = om.company_id
            ORDER BY om.id DESC
            """
        ).fetchall()
        return [dict(r) for r in rows]


@v2_router.get("/suppression")
def api_list_suppression() -> list[dict[str, Any]]:
    with get_connection() as conn:
        ensure_v2_schema(conn)
        rows = conn.execute("SELECT * FROM suppression_records ORDER BY id DESC").fetchall()
        return [dict(r) for r in rows]


@v2_router.post("/suppression")
def api_add_suppression(req: SuppressionRequest) -> dict[str, Any]:
    with get_connection() as conn:
        ensure_v2_schema(conn)
        email = req.email.strip().lower()
        conn.execute(
            "INSERT OR REPLACE INTO suppression_records (email, reason, source, created_at) VALUES (?, ?, 'api', ?)",
            (email, req.reason, utc_now()),
        )
        conn.execute("UPDATE contacts SET is_suppressed = 1 WHERE LOWER(email) = ?", (email,))
        conn.commit()
        return {"email": email, "status": "SUPPRESSED", "reason": req.reason}


# --- Dashboard & System Metrics ---
@v2_router.get("/dashboard/overview")
def api_dashboard_overview() -> dict[str, Any]:
    with get_connection() as conn:
        ensure_v2_schema(conn)
        return get_overview_metrics(conn)


@v2_router.get("/dashboard/campaign-metrics")
def api_dashboard_campaign_metrics() -> dict[str, Any]:
    with get_connection() as conn:
        ensure_v2_schema(conn)
        rows = conn.execute("SELECT * FROM campaigns ORDER BY id DESC").fetchall()
        return {"total_campaigns": len(rows), "campaigns": [dict(r) for r in rows]}


@v2_router.get("/dashboard/outreach-metrics")
def api_dashboard_outreach_metrics() -> dict[str, Any]:
    with get_connection() as conn:
        ensure_v2_schema(conn)
        drafts = {
            r["status"]: r["c"]
            for r in conn.execute("SELECT status, COUNT(*) AS c FROM email_drafts GROUP BY status").fetchall()
        }
        messages = {
            r["status"]: r["c"]
            for r in conn.execute("SELECT status, COUNT(*) AS c FROM outreach_messages GROUP BY status").fetchall()
        }
        suppressed = conn.execute("SELECT COUNT(*) FROM suppression_records").fetchone()[0]
        return {"drafts_by_status": drafts, "messages_by_status": messages, "suppressed_count": suppressed}


@v2_router.get("/system/status")
def api_system_status() -> dict[str, Any]:
    db_health = get_db_health()
    ollama = OllamaClient().check_health()
    with get_connection() as conn:
        ensure_v2_schema(conn)
        gmail = get_gmail_status(conn)
    return {
        "database": db_health,
        "ollama": {"running": ollama.running, "model_available": ollama.model_available, "model": ollama.model},
        "gmail": gmail,
    }
