from __future__ import annotations

import os
import sqlite3
from pathlib import Path

import pytest

from fastapi.testclient import TestClient

from app.agents.ollama_client import OllamaClient
from app.database import EXPECTED_TABLES, get_connection, get_db_health, init_db
from app.main import app


LIVE_SKIP = pytest.mark.skipif(
    os.getenv("NEXUS_LIVE") != "1",
    reason="live test: set NEXUS_LIVE=1 with Ollama running and internet access",
)


def test_sqlite_schema_creates_all_16_tables(tmp_path: Path) -> None:
    db_file = tmp_path / "test_nexus.db"
    init_db(db_file)
    health = get_db_health(db_file)
    assert health["ok"] is True
    assert health["table_count"] == 16
    assert health["missing_tables"] == []
    for table in EXPECTED_TABLES:
        assert table in health["row_counts"]
    assert health["row_counts"]["application_settings"] >= 10


def test_sqlite_enforces_unique_domain_and_foreign_keys(tmp_path: Path) -> None:
    db_file = tmp_path / "constraints.db"
    init_db(db_file)
    with get_connection(db_file) as conn:
        conn.execute(
            """
            INSERT INTO companies (company_name, normalized_name, official_domain, country, created_at, updated_at)
            VALUES ('Acme Pvt Ltd', 'acme pvt ltd', 'acme.in', 'IN', '2026-01-01', '2026-01-01')
            """
        )
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                """
                INSERT INTO companies (company_name, normalized_name, official_domain, country, created_at, updated_at)
                VALUES ('Acme Duplicate', 'acme duplicate', 'acme.in', 'IN', '2026-01-01', '2026-01-01')
                """
            )
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                """
                INSERT INTO evidence (company_id, source_url, source_type, evidence_category, extracted_text, extracted_at)
                VALUES (99999, 'https://acme.in', 'website', 'identity', 'test', '2026-01-01')
                """
            )


@LIVE_SKIP
def test_ollama_health_and_llama3_live_response() -> None:
    client = OllamaClient()
    health = client.check_health()
    assert health.running is True, health.error
    assert health.model_available is True, health.error
    assert "llama3:latest" in health.available_models

    res = client.test_connection()
    assert res["model"] == "llama3:latest"
    assert isinstance(res["parsed"], dict)
    assert res["parsed"].get("status") == "ok"


@LIVE_SKIP
def test_fastapi_endpoints(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_PATH", str(tmp_path / "phase1_api.db"))
    with TestClient(app) as client:
        health_resp = client.get("/health")
        assert health_resp.status_code == 200
        health_data = health_resp.json()
        assert health_data["status"] == "ok"
        assert health_data["database"]["table_count"] >= 16
        assert health_data["database"]["missing_tables"] == []
        assert health_data["ollama"]["model_available"] is True

        settings_resp = client.get("/settings")
        assert settings_resp.status_code == 200
        settings_data = settings_resp.json()
        assert "IN" in settings_data["target_countries"]
        assert len(settings_data["target_industries"]) == 12
        assert len(settings_data["target_services"]) == 9

        ollama_resp = client.post("/ollama/test")
        assert ollama_resp.status_code == 200
        assert ollama_resp.json()["parsed"]["status"] == "ok"
