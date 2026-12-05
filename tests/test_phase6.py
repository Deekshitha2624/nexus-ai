from __future__ import annotations

import time
from pathlib import Path

import openpyxl
import pandas as pd
import pytest
from streamlit.testing.v1 import AppTest

from app.dashboard.queries import (
    get_agentic_history,
    get_company_detail,
    get_contacts_filtered,
    get_overview_metrics,
    get_review_queue,
    get_signals_filtered,
    save_manual_review,
)
from app.database import get_connection, init_db, utc_now
from app.discovery.duckduckgo import SearchHit
from app.discovery.job_manager import (
    get_job_status,
    pause_discovery_job,
    resume_discovery_job,
    start_discovery_job,
    stop_discovery_job,
)
from app.exports.complete_export import export_complete_intelligence
from app.signals.schema import ensure_phase4_schema


def _seed_sample_db(db_file: Path) -> int:
    init_db(db_file)
    now = utc_now()
    with get_connection(db_file) as conn:
        ensure_phase4_schema(conn)
        c1 = int(
            conn.execute(
                """
                INSERT INTO companies (
                    company_name, normalized_name, official_domain, website_url,
                    country, industry, employee_count, employee_count_status,
                    research_status, created_at, updated_at
                ) VALUES ('Alpha SaaS Pvt Ltd', 'alpha saas', 'alphasaas.in', 'https://alphasaas.in/', 'IN', 'SaaS', 120, 'EXPLICIT', 'RESEARCHED', ?, ?)
                """,
                (now, now),
            ).lastrowid
        )
        c2 = int(
            conn.execute(
                """
                INSERT INTO companies (
                    company_name, normalized_name, official_domain, website_url,
                    country, industry, employee_count_status,
                    research_status, created_at, updated_at
                ) VALUES ('Beta Tech', 'beta tech', 'betatech.in', 'https://betatech.in/', 'IN', 'Software Development', 'UNKNOWN', 'RESEARCHED', ?, ?)
                """,
                (now, now),
            ).lastrowid
        )
        ev1 = int(
            conn.execute(
                "INSERT INTO evidence (company_id, source_url, source_type, evidence_category, extracted_text, extracted_at) VALUES (?, 'https://alphasaas.in/about', 'website', 'about', 'Cloud SaaS with 120 employees', ?)",
                (c1, now),
            ).lastrowid
        )
        conn.execute(
            "INSERT INTO contacts (company_id, person_name, job_title, department, email, email_status, source_url, date_found) VALUES (?, 'Asha Rao', 'CTO', 'Engineering', 'asha@alphasaas.in', 'PUBLICLY_LISTED', 'https://alphasaas.in/team', ?)",
            (c1, now),
        )
        conn.execute(
            """
            INSERT INTO business_signals (
                company_id, signal_category, signal_strength, summary, explanation,
                evidence_ids, evidence_id, evidence_excerpt, source_url, related_services,
                classification, confidence, detected_at
            ) VALUES (?, 'Cloud Migration', 'HIGH', 'AWS migration', 'Explicit', ?, ?, 'Migrating to AWS', 'https://alphasaas.in/news', '["Cloud Application Development"]', 'FACT', 'HIGH', ?)
            """,
            (c1, f"[{ev1}]", ev1, now),
        )
        conn.execute(
            "INSERT INTO lead_scores (company_id, icp_fit_score, industry_fit_score, service_fit_score, business_intent_score, evidence_strength_score, total_score, classification, explanation, scored_at) VALUES (?, 18, 14, 20, 15, 15, 82, 'HIGH PRIORITY', 'Verified size and evidence', ?)",
            (c1, now),
        )
        conn.execute(
            "INSERT INTO lead_scores (company_id, icp_fit_score, industry_fit_score, service_fit_score, business_intent_score, evidence_strength_score, total_score, classification, explanation, scored_at) VALUES (?, 8, 12, 12, 6, 10, 48, 'REVIEW', 'Unknown size', ?)",
            (c2, now),
        )
        conn.execute(
            "INSERT INTO ai_assessments (company_id, model_name, icp_fit, buying_intent, evidence_strength, summary, facts_json, inferences_json, supporting_evidence_ids, assessed_at) VALUES (?, 'llama3:latest', 'REVIEW', 'UNKNOWN', 'MODERATE', 'Original AI summary', '[]', '[]', '[]', ?)",
            (c2, now),
        )
        conn.commit()
    return c2


def test_all_9_dashboard_pages_load(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db_file = tmp_path / "p6_ui.db"
    monkeypatch.setenv("DATABASE_PATH", str(db_file))
    init_db(db_file)
    from fastapi.testclient import TestClient
    from app.main import app
    from tests.test_v2_dashboard import _InProcessAPIClient

    with TestClient(app) as tc:
        api_proxy = _InProcessAPIClient(tc)
        monkeypatch.setattr("app.dashboard.pages_ui.get_api_client", lambda: api_proxy)

        at = AppTest.from_file("app/dashboard/streamlit_app.py", default_timeout=20)
        at.run()
        assert not at.exception
        expected_pages = [
            "Overview",
            "Campaigns",
            "Live Campaign Monitor",
            "Lead Intelligence",
            "Contacts",
            "Email Outreach",
            "Outreach Tracking",
            "Exports",
            "Settings",
        ]
        assert list(at.sidebar.radio[0].options) == expected_pages
        for page_name in expected_pages:
            at.sidebar.radio[0].set_value(page_name).run()
            assert not at.exception, f"Page '{page_name}' raised exception: {at.exception}"


def test_metrics_detail_filters_and_manual_review_preservation(tmp_path: Path) -> None:
    db_file = tmp_path / "p6.db"
    c2_id = _seed_sample_db(db_file)

    with get_connection(db_file) as conn:
        metrics = get_overview_metrics(conn)
        assert metrics["total_companies"] == 2
        assert metrics["qualification_counts"]["HIGH PRIORITY"] == 1
        assert metrics["qualification_counts"]["REVIEW"] == 1

        detail = get_company_detail(conn, 1)
        assert detail is not None
        assert detail["lead_score"]["total_score"] == 82
        assert detail["contacts"][0]["email"] == "asha@alphasaas.in"

        ct_filtered = get_contacts_filtered(conn, availability="Has Email")
        assert len(ct_filtered) == 1
        sig_filtered = get_signals_filtered(conn, classification="FACT", service="Cloud Application Development")
        assert len(sig_filtered) == 1
        assert sig_filtered[0]["source_url"] == "https://alphasaas.in/news"

        queue = get_review_queue(conn)
        assert any(q["id"] == c2_id for q in queue)

        save_manual_review(conn, company_id=c2_id, review_status="APPROVED", reviewer_notes="Verified manually")
        ai_row = conn.execute("SELECT summary, icp_fit FROM ai_assessments WHERE company_id = ?", (c2_id,)).fetchone()
        assert ai_row["summary"] == "Original AI summary"
        assert ai_row["icp_fit"] == "REVIEW"


def test_discovery_job_start_pause_resume_stop_and_concurrency(tmp_path: Path) -> None:
    db_file = tmp_path / "jobs.db"
    counter = {"n": 0}

    def fake_search(query: str, region: str) -> list[SearchHit]:
        counter["n"] += 1
        time.sleep(0.05)
        return [
            SearchHit(
                source_name="duckduckgo",
                search_query=query,
                title=f"Company {counter['n']}",
                url=f"https://comp{counter['n']}.in/",
                snippet="Real snippet",
                domain=f"comp{counter['n']}.in",
                retrieved_at=utc_now(),
            )
        ]

    run_id = start_discovery_job(
        countries=["IN"],
        industries=["SaaS", "Fintech", "EdTech", "Cybersecurity", "Logistics", "Manufacturing"],
        max_companies=10,
        db_path=db_file,
        search_fn=fake_search,
        delay_seconds=0.0,
        run_in_background=True,
    )

    with pytest.raises(RuntimeError, match="already"):
        start_discovery_job(
            countries=["IN"],
            industries=["SaaS"],
            max_companies=2,
            db_path=db_file,
            search_fn=fake_search,
            delay_seconds=0.0,
            run_in_background=True,
        )

    pause_discovery_job(run_id, db_path=db_file)
    for _ in range(30):
        with get_connection(db_file) as conn:
            st = get_job_status(conn, run_id)
        if st and st["status"] in ("PAUSED", "COMPLETED"):
            break
        time.sleep(0.05)

    assert st is not None
    assert st["status"] in ("PAUSED", "COMPLETED")
    if st["status"] == "PAUSED":
        resume_discovery_job(run_id, db_path=db_file, search_fn=fake_search, delay_seconds=0.0, run_in_background=True)
        stop_discovery_job(run_id, db_path=db_file)
        for _ in range(30):
            with get_connection(db_file) as conn:
                st2 = get_job_status(conn, run_id)
            if st2 and st2["status"] in ("STOPPED", "COMPLETED"):
                break
            time.sleep(0.05)
        assert st2 is not None
        assert st2["status"] in ("STOPPED", "COMPLETED")


def test_complete_exports_8_files_and_8_excel_sheets(tmp_path: Path) -> None:
    db_file = tmp_path / "export6.db"
    _seed_sample_db(db_file)
    out_dir = tmp_path / "exports"

    res = export_complete_intelligence(db_path=db_file, output_dir=out_dir)
    expected_files = [
        "all_companies.csv",
        "qualified_leads.csv",
        "review_queue.csv",
        "company_contacts.csv",
        "business_signals.csv",
        "company_evidence.csv",
        "agent_research_history.csv",
        "nexus_complete_lead_intelligence.xlsx",
    ]
    for fname in expected_files:
        assert Path(res["files"][fname]).exists()

    all_df = pd.read_csv(res["files"]["all_companies.csv"])
    qual_df = pd.read_csv(res["files"]["qualified_leads.csv"])
    assert len(all_df) == 2
    # Only Alpha SaaS (score 82, HIGH PRIORITY) meets threshold >= 60; Beta Tech (score 48, REVIEW) is excluded
    assert len(qual_df) == 1
    assert qual_df.loc[0, "Company Name"] == "Alpha SaaS Pvt Ltd"
    assert "https://alphasaas.in/about" in str(qual_df.loc[0, "Evidence URLs"])
    assert all_df.loc[1, "Employee Count"] == "UNKNOWN"

    wb = openpyxl.load_workbook(res["files"]["nexus_complete_lead_intelligence.xlsx"])
    assert wb.sheetnames == [
        "Overview",
        "Companies",
        "Qualification",
        "Contacts",
        "Business Signals",
        "Evidence",
        "Agent History",
        "Review Queue",
    ]
    assert wb["Companies"].freeze_panes == "A2"
