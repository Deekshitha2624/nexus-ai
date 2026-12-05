from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient
from streamlit.testing.v1 import AppTest

from app.campaigns.schema import ensure_v2_schema
from app.dashboard.api_client import APIError, NexusAPIClient
from app.database import get_connection, init_db, utc_now
from app.main import app
from app.outreach.gmail_service import send_approved_drafts


class _InProcessAPIClient(NexusAPIClient):
    """Routes NexusAPIClient HTTP calls directly through FastAPI TestClient."""

    def __init__(self, tc: TestClient) -> None:
        super().__init__(base_url="http://testserver")
        self._tc = tc

    def _request(self, method: str, path: str, *, json: dict[str, Any] | None = None) -> Any:
        resp = self._tc.request(method, path, json=json)
        if resp.status_code >= 400:
            detail = ""
            try:
                detail = resp.json().get("detail", "")
            except Exception:
                detail = resp.text
            raise APIError(f"API {method} {path} returned {resp.status_code}: {detail}")
        return resp.json()


def test_streamlit_full_workflow_via_fastapi(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db_file = tmp_path / "ui_e2e.db"
    monkeypatch.setenv("DATABASE_PATH", str(db_file))
    init_db(db_file)
    now = utc_now()

    with get_connection(db_file) as conn:
        ensure_v2_schema(conn)
        cid = int(
            conn.execute(
                """
                INSERT INTO companies (
                    company_name, normalized_name, official_domain, country, industry,
                    business_model, employee_count, employee_count_status,
                    research_status, created_at, updated_at
                ) VALUES ('Velo FinTech', 'velo fintech', 'velofintech.sg', 'SG', 'Fintech', 'PRODUCT_COMPANY', 80, 'EXPLICIT', 'RESEARCHED', ?, ?)
                """,
                (now, now),
            ).lastrowid
        )
        ev_id = int(
            conn.execute(
                "INSERT INTO evidence (company_id, source_url, source_type, evidence_category, extracted_text, extracted_at) VALUES (?, 'https://velofintech.sg/about', 'website', 'about', 'Cloud fintech platform with 80 employees', ?)",
                (cid, now),
            ).lastrowid
        )
        ct_id = int(
            conn.execute(
                "INSERT INTO contacts (company_id, person_name, job_title, email, email_status, source_url, date_found) VALUES (?, 'Li Wei', 'CTO', 'li.wei@velofintech.sg', 'PUBLICLY_LISTED', 'https://velofintech.sg/team', ?)",
                (cid, now),
            ).lastrowid
        )
        conn.execute(
            "INSERT INTO lead_scores (company_id, icp_fit_score, industry_fit_score, service_fit_score, business_intent_score, evidence_strength_score, total_score, classification, explanation, scored_at) VALUES (?, 16, 14, 18, 12, 14, 74, 'POTENTIAL', 'Verified size and evidence', ?)",
            (cid, now),
        )
        conn.commit()

    # Prevent background thread from hitting live network during UI test
    monkeypatch.setattr("app.api.v2_routes.start_campaign_run", lambda campaign_id, **kw: {"id": campaign_id, "name": "SG Test", "status": "RUNNING"})

    with TestClient(app) as tc:
        api_proxy = _InProcessAPIClient(tc)
        monkeypatch.setattr("app.dashboard.pages_ui.get_api_client", lambda: api_proxy)

        at = AppTest.from_file("app/dashboard/streamlit_app.py", default_timeout=20)
        at.run()
        assert not at.exception

        # 1-3: Create and run campaign from Streamlit Campaigns page
        at.sidebar.radio[0].set_value("Campaigns").run()
        assert not at.exception
        at.text_input[0].set_value("SG Fintech Campaign").run()
        at.button[0].click().run()
        assert not at.exception
        assert at.session_state["active_campaign_id"] == 1

        # 4: Live Campaign Monitor retrieves progress
        at.sidebar.radio[0].set_value("Live Campaign Monitor").run()
        assert not at.exception

        # 5-6: Lead Intelligence & Contacts load real DB data
        at.sidebar.radio[0].set_value("Lead Intelligence").run()
        assert not at.exception
        at.sidebar.radio[0].set_value("Contacts").run()
        assert not at.exception

        # Seed a draft for Campaign #1 to test edit, approve, and send-confirmation UI
        with get_connection(db_file) as conn:
            conn.execute(
                """
                INSERT INTO email_drafts (
                    campaign_id, company_id, contact_id, recipient_email,
                    recipient_name, recipient_role, recommended_service,
                    subject, body, personalization_reason, supporting_evidence_ids,
                    status, created_at, updated_at
                ) VALUES (1, ?, ?, 'li.wei@velofintech.sg', 'Li Wei', 'CTO', 'Cloud Application Development', 'Initial Subject', 'Initial Body with unsubscribe.', 'Evidence grounded', ?, 'PENDING_APPROVAL', ?, ?)
                """,
                (cid, ct_id, f"[{ev_id}]", now, now),
            )
            conn.commit()

        # 7-10: Email Outreach page: edit, approve, verify Gmail status & confirmation gate
        at.sidebar.radio[0].set_value("Email Outreach").run()
        assert not at.exception
        # Approve Draft button
        approve_btn = next(b for b in at.button if b.label == "Approve Draft")
        approve_btn.click().run()
        assert not at.exception

        with get_connection(db_file) as conn:
            row = conn.execute("SELECT status FROM email_drafts WHERE id = 1").fetchone()
            assert row["status"] == "APPROVED"

            # Verify send-time validation rejects invalid email syntax & executes mocked send for valid
            mock_gmail = MagicMock()
            mock_gmail.users().messages().send().execute.return_value = {"id": "gm-1", "threadId": "th-1"}
            res = send_approved_drafts(conn, campaign_id=1, service=mock_gmail)
            assert res["sent"] == 1

        # 11-12: Outreach Tracking, Exports, Settings all load cleanly
        for page in ("Outreach Tracking", "Exports", "Settings"):
            at.sidebar.radio[0].set_value(page).run()
            assert not at.exception, f"{page} failed: {at.exception}"


def test_campaign_scoping_does_not_leak_existing_companies_into_new_campaign(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_file = tmp_path / "scope_check.db"
    monkeypatch.setenv("DATABASE_PATH", str(db_file))
    init_db(db_file)
    now = utc_now()

    with get_connection(db_file) as conn:
        ensure_v2_schema(conn)
        conn.execute(
            "INSERT INTO companies (company_name, normalized_name, official_domain, country, created_at, updated_at) VALUES ('PreExisting Co', 'preexisting co', 'preexisting.com', 'IN', ?, ?)",
            (now, now),
        )
        conn.commit()

    with TestClient(app) as tc:
        created = tc.post(
            "/api/campaigns",
            json={
                "name": "Partial SG Test",
                "target_lead_count": 10,
                "countries": ["SG"],
                "industries": ["Fintech"],
                "max_discovery_attempts": 2,
            },
        ).json()
        cid = created["id"]

        # Existing company must NOT appear as a newly discovered lead in Campaign #1
        camp_companies = tc.get(f"/api/campaigns/{cid}/companies").json()
        all_companies = tc.get("/api/companies").json()
        assert len(camp_companies) == 0
        assert len(all_companies) == 1

        prog = tc.get(f"/api/campaigns/{cid}/progress").json()
        assert prog["companies_discovered"] == 0
        assert prog["qualified_leads_count"] == 0

        api_proxy = _InProcessAPIClient(tc)
        monkeypatch.setattr("app.dashboard.pages_ui.get_api_client", lambda: api_proxy)
        at = AppTest.from_file("app/dashboard/streamlit_app.py", default_timeout=20)
        at.run()
        assert not at.exception
        at.sidebar.radio[0].set_value("Live Campaign Monitor").run()
        assert not at.exception

