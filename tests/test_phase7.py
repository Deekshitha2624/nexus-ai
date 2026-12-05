from __future__ import annotations

from app.discovery.phase7_expansion import BUYER_INDUSTRIES, EXPANSION_ORDER
from app.sources.companies_house import search_companies_house
from app.sources.mca import search_india_mca
from app.sources.opencorporates import search_opencorporates


def test_expansion_order_and_buyer_industries() -> None:
    assert EXPANSION_ORDER == ["SG", "US", "GB", "CA", "AU", "AE"]
    assert "Fintech" in BUYER_INDUSTRIES
    assert "Software Development" not in BUYER_INDUSTRIES


def test_optional_registry_adapters_fail_gracefully_without_keys() -> None:
    mca = search_india_mca("Mindfire Solutions")
    assert mca["status"] == "UNAVAILABLE"

    ch = search_companies_house("Example Ltd")
    assert ch["status"] in ("DISABLED_NO_KEY", "VERIFIED", "NOT_FOUND", "ERROR")

    oc = search_opencorporates("Example Ltd", jurisdiction_code="sg", timeout_seconds=5.0)
    assert oc["status"] in ("UNAVAILABLE", "VERIFIED", "NOT_FOUND", "ERROR")
