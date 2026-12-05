from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.campaigns.schema import ensure_v2_schema
from app.database import get_connection, init_db, utc_now
from app.leads.verification import evaluate_leads, host_belongs_to, normalize_host, summarize_leads
from app.main import app


def _seed(db_file: Path) -> dict[str, int]:
    init_db(db_file)
    now = utc_now()
    ids: dict[str, int] = {}
    with get_connection(db_file) as conn:
        ensure_v2_schema(conn)

        def company(key: str, name: str, domain: str | None, identity: str, cls: str, score: int) -> None:
            cur = conn.execute(
                """INSERT INTO companies (company_name, normalized_name, official_domain, website_url,
                   country, identity_status, created_at, updated_at)
                   VALUES (?, ?, ?, ?, 'IN', ?, ?, ?)""",
                (name, name.lower(), domain, f"https://{domain}" if domain else None, identity, now, now),
            )
            cid = int(cur.lastrowid)
            ids[key] = cid
            conn.execute(
                """INSERT INTO lead_scores (company_id, classification, total_score, explanation, scored_at)
                   VALUES (?, ?, ?, 'seeded', ?)""",
                (cid, cls, score, now),
            )

        company("verified", "Acme Software", "acme.in", "VERIFIED", "HIGH PRIORITY", 82)
        company("third_party", "Gmail Co", "gmailco.com", "VERIFIED", "POTENTIAL", 75)
        company("identity_review", "Shaky Labs", "shaky.io", "REVIEW", "HIGH PRIORITY", 90)
        company("no_domain", "Nameless Ltd", None, "VERIFIED", "POTENTIAL", 70)

        conn.execute(
            """INSERT INTO evidence (company_id, source_url, source_type, evidence_category, extracted_text, extracted_at)
               VALUES (?, 'https://acme.in/about', 'WEBSITE', 'PRODUCT', 'We build billing software.', ?)""",
            (ids["verified"], now),
        )
        conn.execute(
            """INSERT INTO evidence (company_id, source_url, source_type, evidence_category, extracted_text, extracted_at)
               VALUES (?, 'https://clutch.co/profile/gmailco', 'DIRECTORY', 'REPUTATION', 'Listed on a directory.', ?)""",
            (ids["third_party"], now),
        )
        conn.execute(
            """INSERT INTO contacts (company_id, person_name, job_title, email, email_source_url,
               email_status, source_url, date_found)
               VALUES (?, 'Asha Rao', 'CTO', 'hello@acme.in', 'https://acme.in/contact', 'PUBLICLY_LISTED',
               'https://acme.in/contact', ?)""",
            (ids["verified"], now),
        )
        conn.execute(
            """INSERT INTO contacts (company_id, email, email_status, source_url, date_found)
               VALUES (?, 'sales@gmailco.com', 'PUBLICLY_LISTED', 'https://clutch.co/profile/gmailco', ?)""",
            (ids["third_party"], now),
        )
        conn.commit()
    return ids


def test_host_matching_handles_www_subdomains_and_lookalikes() -> None:
    assert normalize_host("https://www.Acme.in/about") == "acme.in"
    assert host_belongs_to("blog.acme.in", "acme.in")
    assert not host_belongs_to("acme.in.evil.com", "acme.in")
    assert not host_belongs_to("notacme.in", "acme.in")
    assert not host_belongs_to(None, "acme.in")


def test_only_fully_evidenced_companies_are_verified(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db_file = tmp_path / "leads.db"
    monkeypatch.setenv("DATABASE_PATH", str(db_file))
    ids = _seed(db_file)
    with get_connection(db_file) as conn:
        leads = {lead["id"]: lead for lead in evaluate_leads(conn, min_score=60)}

    acme = leads[ids["verified"]]
    assert acme["verified"] is True
    assert acme["contact_ready"] is True
    assert acme["failed_checks"] == []

    third = leads[ids["third_party"]]
    assert third["verified"] is False
    assert third["failed_checks"] == ["own_site"]
    assert third["contact_ready"] is False

    shaky = leads[ids["identity_review"]]
    assert shaky["verified"] is False
    assert "identity" in shaky["failed_checks"]

    nameless = leads[ids["no_domain"]]
    assert nameless["verified"] is False
    assert "domain" in nameless["failed_checks"]
    assert "own_site" in nameless["failed_checks"]

    summary = summarize_leads(list(leads.values()))
    assert summary["companies_total"] == 4
    assert summary["verified"] == 1
    assert summary["contact_ready"] == 1


def test_min_score_gates_qualification(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db_file = tmp_path / "leads_score.db"
    monkeypatch.setenv("DATABASE_PATH", str(db_file))
    ids = _seed(db_file)
    with get_connection(db_file) as conn:
        leads = {lead["id"]: lead for lead in evaluate_leads(conn, min_score=85)}
    assert leads[ids["verified"]]["verified"] is False
    assert "qualified" in leads[ids["verified"]]["failed_checks"]


def test_leads_api_filters_and_detail(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db_file = tmp_path / "leads_api.db"
    monkeypatch.setenv("DATABASE_PATH", str(db_file))
    ids = _seed(db_file)

    with TestClient(app) as tc:
        default = tc.get("/api/leads").json()
        assert default["total"] == 1
        assert default["items"][0]["company_name"] == "Acme Software"

        everything = tc.get("/api/leads", params={"verified_only": "false"}).json()
        assert everything["total"] == 4

        ready = tc.get("/api/leads", params={"contact_ready": "true"}).json()
        assert [item["id"] for item in ready["items"]] == [ids["verified"]]

        searched = tc.get("/api/leads", params={"verified_only": "false", "q": "gmail"}).json()
        assert [item["id"] for item in searched["items"]] == [ids["third_party"]]

        detail = tc.get(f"/api/leads/{ids['verified']}").json()
        assert detail["verified"] is True
        assert detail["evidence"][0]["source_url"] == "https://acme.in/about"
        assert {c["key"] for c in detail["checks"]} == {"identity", "domain", "qualified", "own_site", "sourced_email"}

        assert tc.get("/api/leads/999999").status_code == 404

        summary = tc.get("/api/leads/summary").json()
        assert summary["leads"]["verified"] == 1
        assert summary["pipeline"]["drafts_pending_approval"] == 0


def test_dashboard_is_served_without_streamlit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_PATH", str(tmp_path / "web.db"))
    with TestClient(app) as tc:
        page = tc.get("/")
        assert page.status_code == 200
        assert "NEXUS AI" in page.text
        assert "/static/app.js" in page.text
        assert tc.get("/static/app.js").status_code == 200
        assert tc.get("/static/styles.css").status_code == 200
        assert tc.get("/api/drafts?status=PENDING_APPROVAL").json() == []
