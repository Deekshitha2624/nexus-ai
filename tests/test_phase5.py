from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

from app.agents.decision_maker import identify_decision_makers
from app.agents.research_controller import run_controller_for_company
from app.database import get_connection, init_db, utc_now
from app.intelligence.scoring import compute_lead_score
from app.intelligence.validation import filter_valid_evidence_ids
from app.research.crawler import CrawledPage


def test_unknown_employee_count_prevents_high_priority_classification() -> None:
    capped = compute_lead_score(
        icp_fit=18,
        industry_fit=14,
        service_fit=22,
        business_intent=18,
        evidence_strength=18,
        employee_count_status="UNKNOWN",
        evidence_count=5,
    )
    assert capped.total_score == 90
    assert capped.classification == "POTENTIAL"

    verified = compute_lead_score(
        icp_fit=18,
        industry_fit=14,
        service_fit=22,
        business_intent=18,
        evidence_strength=18,
        employee_count_status="EXPLICIT",
        evidence_count=5,
        employee_count=120,
    )
    assert verified.classification == "HIGH PRIORITY"

    empty = compute_lead_score(
        icp_fit=20,
        industry_fit=15,
        service_fit=25,
        business_intent=20,
        evidence_strength=20,
        employee_count_status="UNKNOWN",
        evidence_count=0,
    )
    assert empty.total_score == 0
    assert empty.classification == "LOW PRIORITY"


def test_filter_valid_evidence_ids_rejects_invented_ids() -> None:
    assert filter_valid_evidence_ids([10, "20", 999, None, "abc"], {10, 20, 30}) == [10, 20]


def test_decision_maker_never_invents_person_names(tmp_path: Path) -> None:
    db_file = tmp_path / "dm.db"
    init_db(db_file)
    now = utc_now()
    with get_connection(db_file) as conn:
        cid = int(
            conn.execute(
                "INSERT INTO companies (company_name, normalized_name, official_domain, country, created_at, updated_at) VALUES ('Acme', 'acme', 'acme.in', 'IN', ?, ?)",
                (now, now),
            ).lastrowid
        )
        conn.commit()

        dm_empty = identify_decision_makers(
            conn,
            company_id=cid,
            company_name="Acme",
            matched_services=["Cybersecurity"],
        )
        assert dm_empty["named_decision_makers"] == []
        assert "CISO" in dm_empty["target_roles_without_named_person"]

        conn.execute(
            "INSERT INTO contacts (company_id, person_name, job_title, source_url, date_found) VALUES (?, 'Riya Verma', 'CTO', 'https://acme.in/team', ?)",
            (cid, now),
        )
        conn.commit()
        dm_found = identify_decision_makers(
            conn,
            company_id=cid,
            company_name="Acme",
            matched_services=["Cybersecurity"],
        )
        assert len(dm_found["named_decision_makers"]) == 1
        assert dm_found["named_decision_makers"][0]["person_name"] == "Riya Verma"


def test_research_controller_conditional_iteration_and_bounded_loop(tmp_path: Path) -> None:
    db_file = tmp_path / "controller.db"
    init_db(db_file)
    now = utc_now()
    with get_connection(db_file) as conn:
        cid = int(
            conn.execute(
                """
                INSERT INTO companies (
                    company_name, normalized_name, official_domain, website_url,
                    country, industry, employee_count, employee_count_status, created_at, updated_at
                ) VALUES ('Acme Cloud', 'acme cloud', 'acmecloud.in', 'https://acmecloud.in/', 'IN', 'SaaS', 80, 'EXPLICIT', ?, ?)
                """,
                (now, now),
            ).lastrowid
        )
        ev_id = int(
            conn.execute(
                "INSERT INTO evidence (company_id, source_url, source_type, evidence_category, extracted_text, extracted_at) VALUES (?, 'https://acmecloud.in/', 'website', 'homepage', 'SaaS platform on AWS', ?)",
                (cid, now),
            ).lastrowid
        )
        conn.commit()

        mock_ollama = MagicMock()
        mock_ollama.model = "llama3:latest"
        mock_ollama.chat.side_effect = [
            # Iter 1 planner -> requests additional research
            {"parsed": {"pages_to_inspect": ["/about"], "source_categories": ["official_website"], "needs_additional_research": True, "rationale": "Need /about"}},
            # Iter 2 planner -> stops
            {"parsed": {"pages_to_inspect": [], "source_categories": [], "needs_additional_research": False, "rationale": "Sufficient"}},
            # Agent 2 company intel
            {"parsed": {"description": "B2B SaaS on AWS", "industry": "SaaS", "business_model": "B2B SaaS", "products": [], "services": ["SaaS"], "technologies": ["AWS"], "geography": "IN", "employee_count": "80", "facts": [{"statement": "Runs on AWS", "evidence_ids": [ev_id]}]}},
            # Agent 3 signal analyst (skipped if no stored_signals, so not called here!)
            # Agent 4 service matcher
            {"parsed": {"matches": [{"service_name": "Cloud Application Development", "confidence": "MEDIUM", "explanation": "Uses AWS", "missing_information": "Architecture depth", "evidence_ids": [ev_id]}]}},
            # Agent 6 qualification
            {"parsed": {"icp_fit": 16, "industry_fit": 14, "service_fit": 18, "business_intent": 8, "evidence_strength": 14, "explanation": "Solid evidence."}},
        ]

        mock_crawler = MagicMock()
        mock_crawler._fetch.return_value = (
            CrawledPage(url="https://acmecloud.in/about", status_code=200, html="<html><body><p>About Acme Cloud AWS SaaS</p></body></html>", page_category="about"),
            None,
        )

        res = run_controller_for_company(
            conn,
            cid,
            ollama_client=mock_ollama,
            crawler=mock_crawler,
            max_iterations=3,
        )

        assert res["iterations_run"] == 2
        assert res["additional_pages_fetched"] == 1
        assert res["total_score"] == 70
        assert res["classification"] == "POTENTIAL"
        assert "Cloud Application Development" in res["matched_services"]
        assert conn.execute("SELECT COUNT(*) FROM ai_research_plans WHERE company_id = ?", (cid,)).fetchone()[0] == 2
        assert conn.execute("SELECT COUNT(*) FROM lead_scores WHERE company_id = ?", (cid,)).fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM ai_assessments WHERE company_id = ?", (cid,)).fetchone()[0] == 1
