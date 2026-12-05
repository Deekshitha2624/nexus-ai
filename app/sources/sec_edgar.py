from __future__ import annotations

from typing import Any

import httpx

from app.config import get_settings


def search_sec_edgar_company(
    company_name: str,
    *,
    timeout_seconds: float = 15.0,
) -> dict[str, Any]:
    """Verify US public company via SEC EDGAR company_tickers.json + submissions API."""
    settings = get_settings()
    headers = {"User-Agent": settings.sec_edgar_user_agent, "Accept": "application/json"}
    try:
        with httpx.Client(timeout=timeout_seconds, follow_redirects=True) as client:
            resp = client.get("https://www.sec.gov/files/company_tickers.json", headers=headers)
            if resp.status_code != 200:
                return {"status": "ERROR", "error": f"SEC EDGAR tickers HTTP {resp.status_code}"}
            tickers = resp.json()
            target = company_name.lower().strip()
            match_entry = None
            for entry in tickers.values():
                title = (entry.get("title") or "").lower()
                if target and (target == title or target in title):
                    match_entry = entry
                    break
            if not match_entry:
                return {"status": "NOT_FOUND"}

            cik_padded = str(match_entry["cik_str"]).zfill(10)
            sub_resp = client.get(f"https://data.sec.gov/submissions/CIK{cik_padded}.json", headers=headers)
            if sub_resp.status_code != 200:
                return {"status": "ERROR", "error": f"SEC submissions HTTP {sub_resp.status_code}", "cik": cik_padded}
            sub = sub_resp.json()
            return {
                "status": "VERIFIED",
                "company_name": sub.get("name") or match_entry.get("title"),
                "cik": cik_padded,
                "sic_description": sub.get("sicDescription"),
                "state_of_incorporation": sub.get("stateOfIncorporation"),
                "filing_url": f"https://www.sec.gov/edgar/browse/?CIK={cik_padded}",
            }
    except Exception as exc:
        return {"status": "ERROR", "error": str(exc)}
