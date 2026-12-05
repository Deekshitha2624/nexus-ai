from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from app.campaigns.models import CampaignCreateRequest
from app.campaigns.orchestrator import (
    cancel_campaign,
    create_campaign,
    pause_campaign,
    start_campaign_run,
)
from app.campaigns.schema import ensure_v2_schema
from app.database import get_connection, init_db, utc_now
from app.discovery.duckduckgo import SearchHit
from app.intelligence.qualifier_v2 import classify_business_model_and_qualify
from app.main import app
from app.outreach.email_generator import (
    find_eligible_contact_for_company,
    generate_personalized_draft_for_company,
)
from app.outreach.gmail_service import (
    connect_gmail,
    create_mime_raw,
    send_approved_drafts,
    sync_gmail_replies,
)


def test_business_model_qualification_prevents_agency_inflation(tmp_path: Path) -> None:
    db_file = tmp_path / "qual_v2.db"
    init_db(db_file)
    now = utc_now()
    with get_connection(db_file) as conn:
        ensure_v2_schema(conn)
        cid = int(
            conn.execute(
                """
                INSERT INTO companies (
                    company_name, normalized_name, official_domain, country, industry,
                    employee_count, employee_count_status, research_status, created_at, updated_at
                ) VALUES ('Agency Co', 'agency co', 'agency.in', 'IN', 'Software Development', 60, 'EXPLICIT', 'RESEARCHED', ?, ?)
                """,
                (now, now),
            ).lastrowid
        )
        ev_id = int(
            conn.execute(
                "INSERT INTO evidence (company_id, source_url, source_type, evidence_category, extracted_text, extracted_at) VALUES (?, 'https://agency.in', 'website', 'services', 'Offshore software development company in India', ?)",
                (cid, now),
            ).lastrowid
        )
        conn.commit()

        mock_ollama = MagicMock()
        mock_ollama.model = "llama3:latest"
        mock_ollama.chat.return_value = {
            "parsed": {
                "business_model": "SOFTWARE_DEVELOPMENT_AGENCY",
                "icp_fit": 16,
                "industry_fit": 14,
                "service_fit": 22,
                "business_intent": 15,
                "evidence_strength": 16,
                "recommended_service": "Custom Software Development",
                "reason": "Sells software development",
                "supporting_evidence_ids": [ev_id],
                "confidence": "HIGH",
            }
        }
        res = classify_business_model_and_qualify(conn, cid, min_score=60, ollama_client=mock_ollama)
        assert res["business_model"] == "SOFTWARE_DEVELOPMENT_AGENCY"
        # Capped service_fit (<=8) and business_intent (0 because no signals)
        assert res["score_breakdown"]["service_fit"] <= 8
        assert res["score_breakdown"]["business_intent"] == 0
        assert res["qualified"] is False


def test_email_generation_missing_contact_and_mocked_gmail_send_and_reply(tmp_path: Path) -> None:
    db_file = tmp_path / "gmail_flow.db"
    init_db(db_file)
    now = utc_now()
    with get_connection(db_file) as conn:
        ensure_v2_schema(conn)
        c_no_email = int(
            conn.execute(
                "INSERT INTO companies (company_name, normalized_name, official_domain, country, industry, created_at, updated_at) VALUES ('NoEmail Inc', 'noemail', 'noemail.com', 'US', 'Fintech', ?, ?)",
                (now, now),
            ).lastrowid
        )
        assert find_eligible_contact_for_company(conn, c_no_email) is None
        no_ct_res = generate_personalized_draft_for_company(conn, campaign_id=None, company_id=c_no_email)
        assert no_ct_res["status"] == "NO_ELIGIBLE_CONTACT"

        c_ok = int(
            conn.execute(
                "INSERT INTO companies (company_name, normalized_name, official_domain, country, industry, created_at, updated_at) VALUES ('FinBuyer Inc', 'finbuyer', 'finbuyer.com', 'US', 'Fintech', ?, ?)",
                (now, now),
            ).lastrowid
        )
        ev_id = int(
            conn.execute(
                "INSERT INTO evidence (company_id, source_url, source_type, evidence_category, extracted_text, extracted_at) VALUES (?, 'https://finbuyer.com/news', 'website', 'news', 'Expanding cloud analytics platform', ?)",
                (c_ok, now),
            ).lastrowid
        )
        conn.execute(
            "INSERT INTO contacts (company_id, person_name, job_title, email, email_status, source_url, date_found) VALUES (?, 'Maya Lin', 'CTO', 'maya@finbuyer.com', 'PUBLICLY_LISTED', 'https://finbuyer.com/team', ?)",
            (c_ok, now),
        )
        conn.commit()

        mock_ollama = MagicMock()
        mock_ollama.model = "llama3:latest"
        mock_ollama.chat.return_value = {
            "parsed": {
                "subject": "Cloud analytics at FinBuyer Inc",
                "body": "Hi Maya, noticed your cloud analytics expansion. If not relevant, reply unsubscribe.",
                "personalization_reason": "Grounded in news page",
                "supporting_evidence_ids": [ev_id],
            }
        }
        gen = generate_personalized_draft_for_company(conn, campaign_id=None, company_id=c_ok, ollama_client=mock_ollama)
        assert gen["status"] == "GENERATED"
        draft_id = gen["draft_id"]

        # Approve draft
        conn.execute("UPDATE email_drafts SET status = 'APPROVED', approved_at = ? WHERE id = ?", (now, draft_id))
        conn.commit()

        # Mock Gmail API service
        mock_gmail = MagicMock()
        mock_gmail.users().getProfile().execute.return_value = {"emailAddress": "outreach@tectha.com"}
        mock_gmail.users().messages().send().execute.return_value = {"id": "msg-101", "threadId": "thr-201"}
        mock_gmail.users().threads().get().execute.return_value = {
            "messages": [
                {"id": "msg-101", "payload": {"headers": [{"name": "From", "value": "outreach@tectha.com"}]}},
                {"id": "msg-102", "snippet": "Thanks, let's schedule a call next week.", "payload": {"headers": [{"name": "From", "value": "maya@finbuyer.com"}]}},
            ]
        }

        status = connect_gmail(conn, service=mock_gmail)
        assert status["status"] == "CONNECTED"
        assert status["email_address"] == "outreach@tectha.com"

        raw = create_mime_raw(to_email="maya@finbuyer.com", subject="Test", body="Hello")
        assert isinstance(raw, str) and len(raw) > 10

        send_res = send_approved_drafts(conn, service=mock_gmail)
        assert send_res["sent"] == 1

        # Re-running send must prevent duplicate sends
        dup_res = send_approved_drafts(conn, service=mock_gmail)
        assert dup_res["sent"] == 0

        # Sync replies
        sync_res = sync_gmail_replies(conn, service=mock_gmail)
        assert sync_res["replied"] == 1
        msg_row = conn.execute("SELECT status, reply_status, gmail_message_id FROM outreach_messages WHERE draft_id = ?", (draft_id,)).fetchone()
        assert msg_row["status"] == "REPLIED"
        assert msg_row["gmail_message_id"] == "msg-101"


def test_campaign_orchestration_dedup_partial_completion_and_api_endpoints(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db_file = tmp_path / "v2_e2e.db"
    monkeypatch.setenv("DATABASE_PATH", str(db_file))
    init_db(db_file)
    now = utc_now()

    with get_connection(db_file) as conn:
        ensure_v2_schema(conn)
        # Pre-existing company that must NOT be counted as a new discovery
        conn.execute(
            "INSERT INTO companies (company_name, normalized_name, official_domain, country, created_at, updated_at) VALUES ('Existing Corp', 'existing corp', 'existing.com', 'US', ?, ?)",
            (now, now),
        )
        conn.commit()
        camp = create_campaign(
            conn,
            CampaignCreateRequest(
                name="US Fintech Test",
                target_lead_count=2,
                countries=["US"],
                industries=["Fintech"],
                max_discovery_attempts=1,
            ),
        )
        cid = camp["id"]

    def fake_search(query: str, region: str) -> list[SearchHit]:
        return [
            SearchHit("duckduckgo", query, "Existing Corp", "https://existing.com/", "Already in DB", "existing.com", utc_now()),
            SearchHit("duckduckgo", query, "NewFin Corp", "https://newfin.com/", "Fintech product company", "newfin.com", utc_now()),
        ]

    mock_ollama = MagicMock()
    mock_ollama.model = "llama3:latest"
    mock_ollama.chat.return_value = {
        "parsed": {
            "business_model": "PRODUCT_COMPANY",
            "icp_fit": 16,
            "industry_fit": 14,
            "service_fit": 18,
            "business_intent": 12,
            "evidence_strength": 12,
            "recommended_service": "Cloud Application Development",
            "reason": "Product fintech company",
            "supporting_evidence_ids": [],
            "confidence": "MEDIUM",
        }
    }

    res = start_campaign_run(
        cid,
        db_path=db_file,
        run_in_background=False,
        search_fn=fake_search,
        ollama_client=mock_ollama,
        delay_seconds=0.0,
        skip_network_research=True,
    )
    # Only 1 new company discovered (existing.com skipped), target was 2 -> PARTIALLY_COMPLETED
    assert res["companies_discovered"] == 1
    assert res["status"] == "PARTIALLY_COMPLETED"
    assert "found" in (res["completion_reason"] or "").lower()

    with TestClient(app) as client:
        assert client.get("/api/campaigns").status_code == 200
        assert client.get(f"/api/campaigns/{cid}/progress").status_code == 200
        assert client.get(f"/api/campaigns/{cid}/companies").status_code == 200
        assert client.get("/api/gmail/status").status_code == 200
        assert client.get("/api/dashboard/outreach-metrics").status_code == 200
        assert client.get("/api/system/status").status_code == 200
        p = client.post(f"/api/campaigns/{cid}/pause")
        assert p.status_code == 200
        c = client.post(f"/api/campaigns/{cid}/cancel")
        assert c.status_code == 200
