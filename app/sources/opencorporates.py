from __future__ import annotations

import os
from typing import Any

import httpx


def search_opencorporates(
    company_name: str,
    *,
    jurisdiction_code: str | None = None,
    timeout_seconds: float = 15.0,
) -> dict[str, Any]:
    """Optional OpenCorporates adapter; does not depend on paid tokens."""
    token = os.getenv("OPENCORPORATES_API_TOKEN", "").strip()
    params: dict[str, Any] = {"q": company_name, "per_page": 3}
    if jurisdiction_code:
        params["jurisdiction_code"] = jurisdiction_code.lower()
    if token:
        params["api_token"] = token

    try:
        with httpx.Client(timeout=timeout_seconds, follow_redirects=True) as client:
            resp = client.get("https://api.opencorporates.com/v0.4/companies/search", params=params)
            if resp.status_code in (401, 403, 429):
                return {"status": "UNAVAILABLE", "error": f"OpenCorporates API returned HTTP {resp.status_code}"}
            if resp.status_code != 200:
                return {"status": "ERROR", "error": f"OpenCorporates HTTP {resp.status_code}"}
            companies = ((resp.json().get("results") or {}).get("companies") or [])
            if not companies:
                return {"status": "NOT_FOUND"}
            comp = companies[0].get("company") or {}
            return {
                "status": "VERIFIED",
                "company_name": comp.get("name"),
                "company_number": comp.get("company_number"),
                "jurisdiction_code": comp.get("jurisdiction_code"),
                "incorporation_date": comp.get("incorporation_date"),
                "company_status": comp.get("current_status"),
                "registry_url": comp.get("opencorporates_url"),
            }
    except Exception as exc:
        return {"status": "ERROR", "error": str(exc)}
