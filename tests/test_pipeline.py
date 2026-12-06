from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

from app.campaigns.schema import ensure_v2_schema
from app.database import get_connection, init_db, utc_now
from app.discovery import queue as queue_mod
from app.discovery import queue_worker
from app.discovery.queue import enqueue, ensure_queue_schema, next_batch, record_rejections
from app.outreach.email_validation import ensure_email_schema
from app.discovery.sources.base import make_candidate
from app.discovery.sources.csv_import import import_rows
from app.discovery.sources.google_places import GooglePlacesSource
from app.discovery.sources.web_search import WebSearchSource
from app.leads.daily import daily_report
from app.outreach import email_validation
from app.outreach.email_validation import validate_email
from app.outreach.warmup import effective_daily_cap


@pytest.fixture()
def db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    db_file = tmp_path / "pipeline.db"
    monkeypatch.setenv("DATABASE_PATH", str(db_file))
    monkeypatch.setenv("GMAIL_DAILY_SEND_LIMIT", "50")
    init_db(db_file)
    with get_connection(db_file) as conn:
        ensure_v2_schema(conn)
        ensure_queue_schema(conn)
        ensure_email_schema(conn)
    return db_file


def _cand(domain: str, name: str | None = None, source: str = "csv_import"):
    c, reason = make_candidate(domain_or_url=domain, name=name, source=source, country="IN")
    assert reason == "ok", reason
    return c


def test_candidate_rules_reject_directories_and_bad_domains() -> None:
    assert make_candidate(domain_or_url="not a domain", source="x")[1] == "invalid_domain"
    assert make_candidate(domain_or_url="https://www.clutch.co/x", source="x")[1] == "excluded_domain"
    cand, reason = make_candidate(domain_or_url="https://www.Acme.in/about", source="x")
    assert reason == "ok" and cand.domain == "acme.in"


def test_csv_import_separates_accepted_and_rejected_rows() -> None:
    rows = [
        {"Company Name": "Acme", "Website": "https://acme.in", "Country": "in"},
        {"Company Name": "Bad", "Website": "", "Country": "IN"},
        {"Company Name": "Dir", "Website": "https://clutch.co/profile/x", "Country": "IN"},
    ]
    result = import_rows(rows)
    assert [c.domain for c in result["accepted"]] == ["acme.in"]
    assert [r["reason"] for r in result["rejected"]] == ["invalid_domain", "excluded_domain"]


def test_queue_never_requeues_same_or_known_company(db: Path) -> None:
    with get_connection(db) as conn:
        first = enqueue(conn, [_cand("acme.in", "Acme"), _cand("beta.in", "Beta")])
        again = enqueue(conn, [_cand("acme.in", "Acme")])
        assert first["ADDED"] == 2
        assert again["DUPLICATE_IN_QUEUE"] == 1
        times = conn.execute("SELECT times_seen FROM discovery_queue WHERE domain = 'acme.in'").fetchone()["times_seen"]
        assert times == 2
        conn.execute(
            "INSERT INTO companies (company_name, normalized_name, official_domain, website_url, country, created_at, updated_at) VALUES ('Known', 'known', 'known.in', 'https://known.in', 'IN', ?, ?)",
            (utc_now(), utc_now()),
        )
        conn.commit()
        known = enqueue(conn, [_cand("known.in", "Known")])
        assert known["KNOWN_COMPANY"] == 1
        assert len(next_batch(conn, 10)) == 2


def test_process_queue_researches_and_drafts_only_sendable_contacts(db: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(queue_worker, "validate_company_identity", lambda conn, row, **k: None)
    monkeypatch.setattr(queue_worker, "research_single_company", lambda conn, row, crawler: {})
    monkeypatch.setattr(queue_worker, "collect_company_signals", lambda conn, row, crawler, **k: None)
    monkeypatch.setattr(queue_worker, "classify_business_model_and_qualify", lambda conn, cid, **k: {"qualified": True})
    monkeypatch.setattr(queue_worker, "generate_personalized_draft_for_company", lambda conn, **k: None)

    contact = {"email": "hello@acme.in"}
    monkeypatch.setattr(queue_worker, "find_eligible_contact_for_company", lambda conn, cid: contact)
    monkeypatch.setattr(email_validation, "mx_lookup", lambda domain: "MX_OK" if domain == "acme.in" else "NO_MX")

    with get_connection(db) as conn:
        enqueue(conn, [_cand("acme.in", "Acme"), _cand("noMX.in", "NoMX")])
        campaign = conn.execute(
            "INSERT INTO campaigns (name, status, target_lead_count, min_score, max_discovery_attempts, max_pages_per_company, require_contact, control_signal, created_at, updated_at) VALUES ('d','COMPLETED',0,60,0,6,1,'RUN',?,?)",
            (utc_now(), utc_now()),
        ).lastrowid
        conn.commit()

        contact_by_domain = {"acme.in": {"email": "hello@acme.in"}, "nomx.in": {"email": "hi@nomx.in"}}
        monkeypatch.setattr(
            queue_worker, "find_eligible_contact_for_company",
            lambda conn, cid: contact_by_domain[conn.execute("SELECT official_domain FROM companies WHERE id = ?", (cid,)).fetchone()[0]],
        )
        stats = queue_worker.process_queue(conn, limit=10, crawler=None, ollama=None, campaign_id=campaign)
        statuses = {r["domain"]: r["status"] for r in conn.execute("SELECT domain, status FROM discovery_queue").fetchall()}

    assert stats["RESEARCHED"] == 2
    assert stats["DRAFTED"] == 1
    assert stats["EMAIL_NO_MX"] == 1
    assert statuses == {"acme.in": "RESEARCHED", "nomx.in": "RESEARCHED"}


def test_failed_candidate_is_marked_and_batch_continues(db: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(conn, row, **k):
        if row["official_domain"] == "bad.in":
            raise RuntimeError("site refused connection")

    monkeypatch.setattr(queue_worker, "validate_company_identity", boom)
    monkeypatch.setattr(queue_worker, "research_single_company", lambda conn, row, crawler: {})
    monkeypatch.setattr(queue_worker, "collect_company_signals", lambda conn, row, crawler, **k: None)
    monkeypatch.setattr(queue_worker, "classify_business_model_and_qualify", lambda conn, cid, **k: {"qualified": False})
    with get_connection(db) as conn:
        enqueue(conn, [_cand("bad.in", "Bad"), _cand("good.in", "Good")])
        stats = queue_worker.process_queue(conn, limit=10, crawler=None, ollama=None)
        rows = {r["domain"]: (r["status"], r["error"]) for r in conn.execute("SELECT domain, status, error FROM discovery_queue").fetchall()}
    assert stats == {"FAILED": 1, "RESEARCHED": 1}
    assert rows["bad.in"][0] == "FAILED" and "refused" in rows["bad.in"][1]
    assert rows["good.in"][0] == "RESEARCHED"


def test_email_validation_syntax_role_and_cache(db: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []
    monkeypatch.setattr(email_validation, "mx_lookup", lambda d: calls.append(d) or "MX_OK")
    with get_connection(db) as conn:
        assert validate_email(conn, "not-an-email")["status"] == "INVALID_SYNTAX"
        first = validate_email(conn, "Info@Acme.in")
        second = validate_email(conn, "info@acme.in")
    assert first["status"] == "MX_OK" and first["role_account"] is True
    assert second["cached"] is True
    assert calls == ["acme.in"]


def test_warmup_ramps_and_respects_configured_limit(db: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from datetime import date, timedelta

    today = date(2026, 12, 6)
    with get_connection(db) as conn:
        assert effective_daily_cap(conn, today=today)["cap"] == 20
        cid = conn.execute(
            "INSERT INTO companies (company_name, normalized_name, official_domain, website_url, country, created_at, updated_at) VALUES ('W','w','w.in','https://w.in','IN',?,?)",
            (utc_now(), utc_now()),
        ).lastrowid
        conn.execute(
            "INSERT INTO outreach_messages (draft_id, company_id, recipient_email, subject, status, sent_at, created_at, updated_at) VALUES (NULL, ?, 'x@w.in', 's', 'SENT', ?, ?, ?)",
            (cid, (today - timedelta(days=1)).isoformat() + "T10:00:00+00:00", utc_now(), utc_now()),
        )
        conn.commit()
        one_day = effective_daily_cap(conn, today=today)
        assert one_day["days_active"] == 1 and one_day["warmup_ramp"] == 30 and one_day["cap"] == 30
        monkeypatch.setenv("GMAIL_DAILY_SEND_LIMIT", "25")
        assert effective_daily_cap(conn, today=today)["cap"] == 25


def test_daily_report_flags_shortfall_with_reasons(db: Path) -> None:
    with get_connection(db) as conn:
        enqueue(conn, [_cand("acme.in", "Acme")])
        record_rejections(conn, "web_search", [("clutch.co", "excluded_domain"), ("x.in", "invalid_domain")])
        report = daily_report(conn)
    discovered = next(o for o in report["objectives"] if o["key"] == "candidates_discovered")
    assert discovered["target"] == 300
    assert discovered["actual"] == 1
    assert discovered["status"] == "SHORT"
    assert "excluded_domain" in discovered["note"] or "rejected" in discovered["note"]
    assert {o["key"] for o in report["objectives"]} >= {"verified", "likely", "contact_ready", "emails_sent"}
    assert all(o["status"] == "MEASURED" for o in report["objectives"] if o["key"] in ("verified", "likely", "contact_ready"))


class _FakeDDG:
    def __init__(self, hits):
        self.hits = hits

    def search_query(self, query, *, max_results=8, region="wt-wt"):
        return self.hits


def test_web_search_source_filters_directories(monkeypatch: pytest.MonkeyPatch) -> None:
    hits = [
        SimpleNamespace(title="Acme Software - Billing", url="https://acme.in/", domain="acme.in", snippet="", source_name="ddg", search_query="q", retrieved_at=""),
        SimpleNamespace(title="Top 10 SaaS companies in India", url="https://listicle.example/top", domain="listicle.example", snippet="", source_name="ddg", search_query="q", retrieved_at=""),
        SimpleNamespace(title="Clutch profile", url="https://clutch.co/profile/x", domain="clutch.co", snippet="", source_name="ddg", search_query="q", retrieved_at=""),
    ]
    accepted, rejected = WebSearchSource(_FakeDDG(hits)).fetch("saas india", country="IN")
    assert [c.domain for c in accepted] == ["acme.in"]
    assert {d for d, _ in rejected} >= {"clutch.co"}


def test_google_places_keeps_only_places_with_websites() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["X-Goog-Api-Key"] == "test-key"
        return httpx.Response(200, json={"places": [
            {"id": "p1", "displayName": {"text": "Acme Pvt Ltd"}, "websiteUri": "https://www.acme.in/"},
            {"id": "p2", "displayName": {"text": "Corner Shop"}},
        ]})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    accepted, rejected = GooglePlacesSource("test-key", client=client).fetch("saas chennai")
    assert [c.domain for c in accepted] == ["acme.in"]
    assert rejected == [("", "no_website")]


def test_google_places_requires_key() -> None:
    with pytest.raises(ValueError):
        GooglePlacesSource(None)


def test_pipeline_api_import_daily_and_cap(db: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.main import app

    monkeypatch.setenv("AUTO_SEND_ENABLED", "false")
    with TestClient(app) as tc:
        res = tc.post("/api/pipeline/import", json={"source": "crm_export", "candidates": [
            {"domain": "https://www.acme.in", "name": "Acme", "country": "IN"},
            {"domain": "clutch.co", "name": "Dir", "country": "IN"},
        ]})
        assert res.status_code == 200
        body = res.json()
        assert body["added"] == 1
        assert body["rejected"][0]["reason"] == "excluded_domain"

        daily = tc.get("/api/pipeline/daily").json()
        discovered = next(o for o in daily["objectives"] if o["key"] == "candidates_discovered")
        assert discovered["actual"] == 1 and discovered["target"] == 300
        assert tc.get("/api/pipeline/outreach-cap").json()["cap"] == 20
        assert tc.get("/api/pipeline/status").json()["running"] is False


def test_candidate_without_country_is_still_researchable(db: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(queue_worker, "validate_company_identity", lambda conn, row, **k: None)
    monkeypatch.setattr(queue_worker, "research_single_company", lambda conn, row, crawler: {})
    monkeypatch.setattr(queue_worker, "collect_company_signals", lambda conn, row, crawler, **k: None)
    monkeypatch.setattr(queue_worker, "classify_business_model_and_qualify", lambda conn, cid, **k: {"qualified": False})
    with get_connection(db) as conn:
        cand, _ = make_candidate(domain_or_url="nocountry.co", source="csv_import")
        enqueue(conn, [cand])
        stats = queue_worker.process_queue(conn, limit=5, crawler=None, ollama=None)
        country = conn.execute("SELECT country FROM companies WHERE official_domain = 'nocountry.co'").fetchone()["country"]
    assert stats == {"RESEARCHED": 1}
    assert country == "UNKNOWN"


def test_run_cycle_end_to_end_with_fake_search_and_research(db: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.discovery import cycle

    hits = [
        SimpleNamespace(title="Acme Billing Software", url="https://acme.in/", domain="acme.in", snippet="", source_name="ddg", search_query="q", retrieved_at=""),
        SimpleNamespace(title="Top 10 billing tools", url="https://blog.example/top", domain="blog.example", snippet="", source_name="ddg", search_query="q", retrieved_at=""),
        SimpleNamespace(title="Acme Billing Software", url="https://acme.in/", domain="acme.in", snippet="", source_name="ddg", search_query="q", retrieved_at=""),
    ]
    monkeypatch.setattr(queue_worker, "validate_company_identity", lambda conn, row, **k: None)
    monkeypatch.setattr(queue_worker, "research_single_company", lambda conn, row, crawler: {})
    monkeypatch.setattr(queue_worker, "collect_company_signals", lambda conn, row, crawler, **k: None)
    monkeypatch.setattr(queue_worker, "classify_business_model_and_qualify", lambda conn, cid, **k: {"qualified": False})
    monkeypatch.setattr(cycle, "WebsiteCrawler", lambda **k: None)
    monkeypatch.setattr(cycle, "OllamaClient", lambda s: None)

    summary = cycle.run_cycle(
        countries=["IN"], industries=["billing software"], max_queries=2, process_limit=10,
        ddg=_FakeDDG(hits), delay_seconds=0,
    )
    assert summary["queries_run"] >= 1
    assert summary["added"] == 1
    assert summary["processing"]["RESEARCHED"] == 1

    with get_connection(db) as conn:
        report = daily_report(conn)
        events = {r["event"] for r in conn.execute("SELECT event FROM pipeline_events").fetchall()}
        company = conn.execute("SELECT company_name, country FROM companies WHERE official_domain = 'acme.in'").fetchone()
    assert {"ADDED", "REJECTED", "RESEARCHED", "DUPLICATE_IN_QUEUE"} <= events
    assert report["queue"]["researched"] == 1
    assert company["country"] == "IN"
