from __future__ import annotations

from typing import Any

import httpx

from app.config import get_settings


def search_companies_house(
    company_name: str,
    *,
    timeout_seconds: float = 15.0,
) -> dict[str, Any]:
    """Optional UK Companies House adapter (requires COMPANIES_HOUSE_API_KEY)."""
    api_key = get_settings().companies_house_api_key
    if not api_key:
        return {"status": "DISABLED_NO_KEY", "error": "COMPANIES_HOUSE_API_KEY not configured."}

    try:
        with httpx.Client(timeout=timeout_seconds, follow_redirects=True) as client:
            resp = client.get(
                "https://api.company-information.service.gov.uk/search/companies",
                params={"q": company_name, "items_per_page": 3},
                auth=(api_key, ""),
            )
            if resp.status_code != 200:
                return {"status": "ERROR", "error": f"Companies House HTTP {resp.status_code}"}
            items = resp.json().get("items") or []
            if not items:
                return {"status": "NOT_FOUND"}
            top = items[0]
            num = top.get("company_number", "")
            return {
                "status": "VERIFIED",
                "company_name": top.get("title"),
                "company_number": num,
                "company_status": top.get("company_status"),
                "registered_office_address": top.get("address_snippet"),
                "date_of_incorporation": top.get("date_of_creation"),
                "profile_url": f"https://find-and-update.company-information.service.gov.uk/company/{num}",
            }
    except Exception as exc:
        return {"status": "ERROR", "error": str(exc)}
