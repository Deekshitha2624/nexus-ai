from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from app.campaigns.schema import ensure_v2_schema
from app.database import get_connection, init_db, utc_now
from app.main import app
from app.outreach.gmail_service import send_approved_drafts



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
