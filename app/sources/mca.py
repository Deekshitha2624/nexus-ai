from __future__ import annotations

from typing import Any


def search_india_mca(company_name: str) -> dict[str, Any]:
    """India MCA adapter: explicitly reports unavailable without bypassing login/CAPTCHA."""
    return {
        "status": "UNAVAILABLE",
        "company_name": company_name,
        "error": "Automated unauthenticated MCA access is unavailable without CAPTCHA/session; continuing with official website and other permitted sources.",
    }
