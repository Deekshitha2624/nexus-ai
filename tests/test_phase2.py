from __future__ import annotations

import os
from pathlib import Path

import pytest

from app.database import get_connection
from app.discovery.deduplicator import (
    infer_company_name_from_result,
    is_excluded_domain,
    normalize_company_name,
    normalize_domain,
)
from app.discovery.query_builder import build_discovery_queries
from app.discovery.runner import run_phase2_discovery


LIVE_SKIP = pytest.mark.skipif(
    os.getenv("NEXUS_LIVE") != "1",
    reason="live test: set NEXUS_LIVE=1 with Ollama running and internet access",
)


def test_query_builder_generates_targeted_india_queries() -> None:
    queries = build_discovery_queries(countries=["IN"], industries=["SaaS", "Fintech"], max_queries=5)
    assert len(queries) == 2
    assert queries[0].country_code == "IN"
    assert "India" in queries[0].query
    assert "SaaS" in queries[0].query
    assert "Fintech" in queries[1].query


def test_domain_and_company_deduplication_helpers() -> None:
    assert normalize_domain("https://www.Example.IN/about") == "example.in"
    assert normalize_domain("http://sub.domain.co.uk/contact") == "sub.domain.co.uk"
    assert is_excluded_domain("clutch.co") is True
    assert is_excluded_domain("in.linkedin.com") is True
    assert is_excluded_domain("zoho.com") is False

    assert normalize_company_name("Acme Solutions Pvt. Ltd.") == "acme solutions"
    assert infer_company_name_from_result("Freshworks | Modern SaaS Software", "freshworks.com") == "Freshworks"


@LIVE_SKIP
def test_phase2_live_discovery_india_10_companies(tmp_path: Path) -> None:
    db_file = tmp_path / "phase2_india.db"
    result = run_phase2_discovery(countries=["IN"], max_companies=10, db_path=db_file)

    assert result["status"] == "COMPLETED", f"Discovery failed: {result['errors']}"
    assert result["companies_discovered"] > 0
    assert result["companies_discovered"] <= 10

    with get_connection(db_file) as conn:
        company_rows = conn.execute("SELECT * FROM companies").fetchall()
        discovery_rows = conn.execute("SELECT * FROM discovery_results").fetchall()
        log_rows = conn.execute("SELECT * FROM source_usage_logs WHERE source_name='duckduckgo'").fetchall()

    assert len(company_rows) == result["companies_discovered"]
    assert len(discovery_rows) >= len(company_rows)
    assert len(log_rows) >= 1
    for row in company_rows:
        assert row["country"] == "IN"
        assert row["official_domain"]
        assert row["employee_count_status"] == "UNKNOWN"
        assert not is_excluded_domain(row["official_domain"])
