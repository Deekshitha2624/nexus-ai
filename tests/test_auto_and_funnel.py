from __future__ import annotations

from pathlib import Path

import pytest

from app.campaigns.schema import ensure_v2_schema
from app.database import get_connection, init_db, utc_now
from app.leads.funnel import build_funnel
from app.leads.verification import evaluate_leads
from app.outreach import auto_send
from tests.test_leads_dashboard import _seed

@pytest.fixture(autouse=True)
def _no_live_dns(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.outreach import email_validation

    monkeypatch.setattr(email_validation, "mx_lookup", lambda domain: "MX_OK")


OPT_OUT_BODY = "Hi Asha, we help teams ship faster.\n\nIf this isn't relevant, please reply 'unsubscribe'."


def _add_likely_company(db_file: Path) -> int:
    """A real-looking company whose name could not be confirmed (identity REVIEW)."""
    now = utc_now()
    with get_connection(db_file) as conn:
        cur = conn.execute(
            """INSERT INTO companies (company_name, normalized_name, official_domain, website_url,
               country, identity_status, created_at, updated_at)
               VALUES ('Beta Works', 'beta works', 'beta.in', 'https://beta.in', 'IN', 'REVIEW', ?, ?)""",
            (now, now),
        )
        cid = int(cur.lastrowid)
        conn.execute(
            "INSERT INTO lead_scores (company_id, classification, total_score, explanation, scored_at) VALUES (?, 'POTENTIAL', 72, 'seeded', ?)",
            (cid, now),
        )
        conn.execute(
            """INSERT INTO evidence (company_id, source_url, source_type, evidence_category, extracted_text, extracted_at)
               VALUES (?, 'https://beta.in/product', 'WEBSITE', 'PRODUCT', 'Field service software.', ?)""",
            (cid, now),
        )
        conn.execute(
            """INSERT INTO contacts (company_id, person_name, email, email_source_url, email_status, source_url, date_found)
               VALUES (?, NULL, 'hi@beta.in', 'https://beta.in/contact', 'PUBLICLY_LISTED', 'https://beta.in/contact', ?)""",
            (cid, now),
        )
        conn.commit()
    return cid


def _add_draft(db_file: Path, company_id: int, email: str, body: str, campaign_id: int) -> int:
    now = utc_now()
    with get_connection(db_file) as conn:
        cur = conn.execute(
            """INSERT INTO email_drafts (campaign_id, company_id, recipient_email, subject, body,
               supporting_evidence_ids, status, created_at, updated_at)
               VALUES (?, ?, ?, 'Quick idea', ?, '[]', 'PENDING_APPROVAL', ?, ?)""",
            (campaign_id, company_id, email, body, now, now),
        )
        conn.commit()
        return int(cur.lastrowid)


def _add_campaign(db_file: Path, ids: dict[str, int]) -> int:
    now = utc_now()
    with get_connection(db_file) as conn:
        cur = conn.execute(
            "INSERT INTO campaigns (name, status, created_at, updated_at) VALUES ('Test', 'COMPLETED', ?, ?)",
            (now, now),
        )
        cid = int(cur.lastrowid)
        for company_id in ids.values():
            conn.execute(
                "INSERT INTO campaign_companies (campaign_id, company_id, stage, status, is_new_discovery, updated_at) VALUES (?, ?, 'DRAFT_GENERATED', 'COMPLETED', 1, ?)",
                (cid, company_id, now),
            )
        conn.commit()
        return cid


def test_likely_tier_needs_domain_own_site_and_qualification(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db_file = tmp_path / "tiers.db"
    monkeypatch.setenv("DATABASE_PATH", str(db_file))
    ids = _seed(db_file)
    beta = _add_likely_company(db_file)
    with get_connection(db_file) as conn:
        leads = {lead["id"]: lead for lead in evaluate_leads(conn, min_score=60)}
    assert leads[ids["verified"]]["tier"] == "VERIFIED"
    assert leads[beta]["tier"] == "LIKELY"
    assert leads[beta]["contact_ready"] is True
    assert leads[beta]["verified"] is False
    assert leads[ids["third_party"]]["tier"] == "UNVERIFIED"
    assert leads[ids["identity_review"]]["tier"] == "UNVERIFIED"


def test_rejected_identity_is_never_promoted_to_likely(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db_file = tmp_path / "rejected.db"
    monkeypatch.setenv("DATABASE_PATH", str(db_file))
    ids = _seed(db_file)
    with get_connection(db_file) as conn:
        conn.execute("UPDATE companies SET identity_status = 'REJECTED' WHERE id = ?", (ids["verified"],))
        conn.commit()
        leads = {lead["id"]: lead for lead in evaluate_leads(conn, min_score=60)}
    assert leads[ids["verified"]]["tier"] == "UNVERIFIED"


def test_funnel_reports_each_stage_and_biggest_drop(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db_file = tmp_path / "funnel.db"
    monkeypatch.setenv("DATABASE_PATH", str(db_file))
    ids = _seed(db_file)
    beta = _add_likely_company(db_file)
    campaign = _add_campaign(db_file, {**ids, "beta": beta})
    with get_connection(db_file) as conn:
        funnel = build_funnel(conn, campaign_id=campaign, min_score=60)
    stages = {s["key"]: s["count"] for s in funnel["stages"]}
    assert stages["discovered"] == 5
    assert stages["has_own_site_evidence"] == 2
    assert stages["qualified"] >= 2
    assert stages["has_sourced_email"] == 2
    assert funnel["identity"]["VERIFIED"] == 3  # acme, gmailco, nameless
    assert funnel["biggest_drop"] is not None


def test_auto_send_is_off_by_default(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db_file = tmp_path / "off.db"
    monkeypatch.setenv("DATABASE_PATH", str(db_file))
    monkeypatch.delenv("AUTO_SEND_ENABLED", raising=False)
    _seed(db_file)
    sent_calls: list[int] = []
    monkeypatch.setattr(auto_send, "send_approved_drafts", lambda *a, **k: sent_calls.append(1) or {})
    with get_connection(db_file) as conn:
        ensure_v2_schema(conn)
        result = auto_send.run_auto_outreach(conn)
    assert result["enabled"] is False
    assert sent_calls == []


def test_auto_send_approves_only_strict_verified_with_opt_out_and_postal_footer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_file = tmp_path / "auto.db"
    monkeypatch.setenv("DATABASE_PATH", str(db_file))
    monkeypatch.setenv("AUTO_SEND_ENABLED", "true")
    monkeypatch.setenv("SENDER_POSTAL_ADDRESS", "12 MG Road, Bengaluru 560001, India")
    ids = _seed(db_file)
    beta = _add_likely_company(db_file)
    campaign = _add_campaign(db_file, {**ids, "beta": beta})
    good = _add_draft(db_file, ids["verified"], "hello@acme.in", OPT_OUT_BODY, campaign)
    no_optout = _add_draft(db_file, ids["verified"], "sales@acme.in", "Just a pitch.", campaign)
    likely = _add_draft(db_file, beta, "hi@beta.in", OPT_OUT_BODY, campaign)
    off_domain = _add_draft(db_file, ids["third_party"], "sales@gmailco.com", OPT_OUT_BODY, campaign)

    sent_ids: list[int] = []

    def fake_send(conn, *, campaign_id=None, service=None):
        rows = conn.execute("SELECT id, status, body FROM email_drafts WHERE status = 'APPROVED'").fetchall()
        sent_ids.extend(r["id"] for r in rows)
        return {"sent": len(rows), "failed": 0}

    monkeypatch.setattr(auto_send, "send_approved_drafts", fake_send)
    with get_connection(db_file) as conn:
        ensure_v2_schema(conn)
        result = auto_send.run_auto_outreach(conn)
        statuses = {r["id"]: r["status"] for r in conn.execute("SELECT id, status FROM email_drafts").fetchall()}
        body = conn.execute("SELECT body FROM email_drafts WHERE id = ?", (good,)).fetchone()["body"]

    assert result["approved"] == 1
    assert statuses[good] == "APPROVED"
    assert statuses[no_optout] == "PENDING_APPROVAL"
    assert statuses[likely] == "PENDING_APPROVAL"
    assert statuses[off_domain] == "PENDING_APPROVAL"
    assert sent_ids == [good]
    assert "12 MG Road" in body


def test_auto_send_requires_postal_address(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db_file = tmp_path / "postal.db"
    monkeypatch.setenv("DATABASE_PATH", str(db_file))
    monkeypatch.setenv("AUTO_SEND_ENABLED", "true")
    monkeypatch.delenv("SENDER_POSTAL_ADDRESS", raising=False)
    _seed(db_file)
    monkeypatch.setattr(auto_send, "send_approved_drafts", lambda *a, **k: pytest.fail("must not send"))
    with get_connection(db_file) as conn:
        ensure_v2_schema(conn)
        result = auto_send.run_auto_outreach(conn)
    assert result["approved"] == 0
    assert "SENDER_POSTAL_ADDRESS" in result["reason"]


def test_funnel_endpoint_is_not_shadowed_by_company_detail_route(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from fastapi.testclient import TestClient

    from app.main import app

    db_file = tmp_path / "endpoint.db"
    monkeypatch.setenv("DATABASE_PATH", str(db_file))
    _seed(db_file)
    with TestClient(app) as tc:
        res = tc.get("/api/leads/funnel", params={"min_score": 60})
        assert res.status_code == 200
        assert res.json()["stages"][0]["key"] == "discovered"
        assert tc.get("/api/outreach/auto-status").json()["enabled"] is False
