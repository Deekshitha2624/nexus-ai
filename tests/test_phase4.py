from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock
from urllib.robotparser import RobotFileParser

import pandas as pd

from app.database import get_connection, init_db, utc_now
from app.exports.signals_export import export_signals_reports
from app.research.crawler import WebsiteCrawler
from app.signals.analyzer import (
    analyze_company_signals_with_ollama,
    sanitize_assessment_payload,
    validate_evidence_ids,
)
from app.signals.detector import detect_signals_from_text
from app.signals.schema import ensure_phase4_schema
from app.sources.greenhouse import (
    discover_greenhouse_boards,
    fetch_greenhouse_jobs,
    is_valid_board_token,
    parse_greenhouse_jobs,
)
from app.sources.lever import discover_lever_boards, fetch_lever_jobs, parse_lever_jobs


def test_greenhouse_adapter_parsing() -> None:
    payload = {
        "jobs": [
            {
                "id": 101,
                "title": "Senior Cloud Engineer",
                "absolute_url": "https://boards.greenhouse.io/acme/jobs/101",
                "departments": [{"name": "Platform Engineering"}],
                "location": {"name": "Bengaluru, India"},
                "updated_at": "2026-11-15T10:00:00Z",
                "content": "<p>Build AWS and Kubernetes infrastructure with Python.</p>",
            }
        ]
    }
    jobs = parse_greenhouse_jobs(payload, "acme")
    assert len(jobs) == 1
    assert jobs[0].ats_provider == "greenhouse"
    assert jobs[0].external_job_id == "101"
    assert jobs[0].seniority == "Senior"
    assert "AWS" in jobs[0].skills
    assert "Kubernetes" in jobs[0].skills
    assert jobs[0].posted_at == "2026-11-15T10:00:00Z"


def test_lever_adapter_parsing() -> None:
    payload = [
        {
            "id": "abc-123",
            "text": "Lead Cybersecurity Engineer",
            "hostedUrl": "https://jobs.lever.co/acme/abc-123",
            "createdAt": 1730000000000,
            "categories": {"team": "Security", "location": "Remote", "commitment": "Full-time"},
            "descriptionPlain": "Manage SOC 2 and ISO 27001 compliance on GCP.",
        }
    ]
    jobs = parse_lever_jobs(payload, "acme")
    assert len(jobs) == 1
    assert jobs[0].ats_provider == "lever"
    assert jobs[0].department == "Security"
    assert jobs[0].employment_type == "Full-time"
    assert "SOC 2" in jobs[0].skills
    assert jobs[0].posted_at is not None


def test_career_page_board_discovery() -> None:
    html = """
    <html><body>
      <a href="https://boards.greenhouse.io/mindfire-tech">Join us</a>
      <iframe src="https://jobs.lever.co/sogo-india/embed"></iframe>
    </body></html>
    """
    gh = discover_greenhouse_boards(html, "https://example.in/careers")
    lv = discover_lever_boards(html, "https://example.in/careers")
    assert [b.board_token for b in gh] == ["mindfire-tech"]
    assert [b.board_token for b in lv] == ["sogo-india"]
    assert gh[0].source_url == "https://example.in/careers"


def test_invalid_board_identifiers() -> None:
    assert is_valid_board_token("embed") is False
    assert is_valid_board_token("bad token!") is False
    assert is_valid_board_token("acme-corp") is True

    gh_jobs, gh_err = fetch_greenhouse_jobs("bad token!")
    lv_jobs, lv_err = fetch_lever_jobs("embed")
    assert gh_jobs == [] and gh_err is not None
    assert lv_jobs == [] and lv_err is not None


def test_duplicate_job_postings_and_sqlite_persistence(tmp_path: Path) -> None:
    db_file = tmp_path / "phase4.db"
    init_db(db_file)
    now = utc_now()
    with get_connection(db_file) as conn:
        ensure_phase4_schema(conn)
        cur = conn.execute(
            """
            INSERT INTO companies (company_name, normalized_name, official_domain, country, created_at, updated_at)
            VALUES ('Acme SaaS', 'acme saas', 'acmesaas.in', 'IN', ?, ?)
            """,
            (now, now),
        )
        cid = int(cur.lastrowid)
        for _ in range(2):
            conn.execute(
                """
                INSERT OR IGNORE INTO job_postings (
                    company_id, ats_provider, external_job_id, job_title, job_url, retrieved_at
                ) VALUES (?, 'greenhouse', '999', 'Backend Engineer', 'https://boards.greenhouse.io/acme/jobs/999', ?)
                """,
                (cid, now),
            )
        conn.commit()
        count = conn.execute("SELECT COUNT(*) FROM job_postings WHERE company_id = ?", (cid,)).fetchone()[0]
        assert count == 1


def test_signal_extraction_evidence_url_and_fact_vs_inference() -> None:
    text = (
        "We are innovative and world-class. "
        "In 2026 we achieved SOC 2 Type II compliance and completed a cloud migration to AWS with Kubernetes."
    )
    sigs = detect_signals_from_text(
        company_id=1,
        text=text,
        source_url="https://acmesaas.in/news/soc2",
        source_title="SOC 2 Announcement",
        publication_date="2026-10-01",
        evidence_id=42,
    )
    cats = {s.signal_category for s in sigs}
    assert "Cybersecurity and Compliance Initiative" in cats
    assert "Cloud Migration / Infrastructure Modernization" in cats
    assert all(s.source_url == "https://acmesaas.in/news/soc2" for s in sigs)
    assert all(s.classification == "FACT" for s in sigs)
    assert all(s.evidence_id == 42 for s in sigs)


def test_invalid_evidence_id_rejection() -> None:
    assert validate_evidence_ids([1, "2", 999, "bad"], {1, 2, 3}) == [1, 2]
    sanitized = sanitize_assessment_payload(
        {
            "strongest_signals": ["SOC 2 compliance"],
            "relevant_services": [
                {"service_name": "Cybersecurity", "reason": "SOC 2", "evidence_ids": [1]},
                {"service_name": "SEO", "reason": "Fabricated", "evidence_ids": [999]},
            ],
            "facts": [{"statement": "SOC 2", "evidence_ids": [1, 999]}],
            "inferences": [{"statement": "Unsupported", "evidence_ids": [888]}],
        },
        valid_evidence_ids={1},
    )
    assert len(sanitized["relevant_services"]) == 1
    assert sanitized["relevant_services"][0]["service_name"] == "Cybersecurity"
    assert sanitized["facts"][0]["evidence_ids"] == [1]
    assert sanitized["inferences"] == []


def test_ollama_failure_handling(tmp_path: Path) -> None:
    db_file = tmp_path / "ollama_fail.db"
    init_db(db_file)
    now = utc_now()
    with get_connection(db_file) as conn:
        ensure_phase4_schema(conn)
        cid = int(
            conn.execute(
                "INSERT INTO companies (company_name, normalized_name, official_domain, country, created_at, updated_at) VALUES ('Acme', 'acme', 'acme.in', 'IN', ?, ?)",
                (now, now),
            ).lastrowid
        )
        conn.execute(
            "INSERT INTO evidence (company_id, source_url, source_type, evidence_category, extracted_text, extracted_at) VALUES (?, 'https://acme.in', 'website', 'about', 'Cloud SaaS company', ?)",
            (cid, now),
        )
        conn.commit()

        broken_client = MagicMock()
        broken_client.model = "llama3:latest"
        broken_client.chat.side_effect = RuntimeError("Ollama offline")

        res = analyze_company_signals_with_ollama(conn, cid, ollama_client=broken_client)
        assert res["status"] == "OLLAMA_ERROR"
        assert "Ollama offline" in res["assessment"]["limitations"]


def test_csv_and_excel_exports(tmp_path: Path) -> None:
    db_file = tmp_path / "export.db"
    init_db(db_file)
    now = utc_now()
    with get_connection(db_file) as conn:
        ensure_phase4_schema(conn)
        cid = int(
            conn.execute(
                "INSERT INTO companies (company_name, normalized_name, official_domain, country, industry, created_at, updated_at) VALUES ('Acme', 'acme', 'acme.in', 'IN', 'SaaS', ?, ?)",
                (now, now),
            ).lastrowid
        )
        ev_id = int(
            conn.execute(
                "INSERT INTO evidence (company_id, source_url, source_type, evidence_category, extracted_text, extracted_at) VALUES (?, 'https://acme.in/news', 'website', 'news', 'SOC 2 certified', ?)",
                (cid, now),
            ).lastrowid
        )
        conn.execute(
            """
            INSERT INTO business_signals (
                company_id, signal_category, signal_strength, summary, explanation,
                evidence_ids, evidence_id, evidence_excerpt, source_url, classification, detected_at
            ) VALUES (?, 'Cybersecurity and Compliance Initiative', 'HIGH', 'SOC 2', 'Explicit', '[1]', ?, 'SOC 2 certified', 'https://acme.in/news', 'FACT', ?)
            """,
            (cid, ev_id, now),
        )
        conn.commit()

    out_dir = tmp_path / "exports"
    paths = export_signals_reports(db_path=db_file, output_dir=out_dir)
    assert Path(paths["business_signals_csv"]).exists()
    assert Path(paths["excel_workbook"]).exists()

    df = pd.read_csv(paths["business_signals_csv"])
    assert len(df) == 1
    assert df.loc[0, "classification"] == "FACT"
    assert df.loc[0, "source_url"] == "https://acme.in/news"


def test_robots_txt_access_restriction() -> None:
    crawler = WebsiteCrawler()
    rp = RobotFileParser()
    rp.parse(["User-agent: *", "Disallow: /"])
    crawler._robots_cache["https://blocked.example.com"] = rp
    assert crawler.can_fetch("https://blocked.example.com/careers") is False
