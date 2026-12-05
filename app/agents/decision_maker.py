from __future__ import annotations

from typing import Any

from app.agents.ollama_client import OllamaClient

DEFAULT_ROLES_BY_SERVICE: dict[str, list[str]] = {
    "Cloud Application Development": ["CTO", "VP Engineering", "Head of Cloud"],
    "Cybersecurity": ["CISO", "CTO", "IT Director"],
    "Business Analytics": ["Head of Data", "CIO", "VP Analytics"],
    "Custom Software Development": ["CTO", "VP Engineering", "Head of Technology"],
    "SaaS Development": ["Founder", "CEO", "CTO"],
    "Mobile Application Development": ["Head of Mobile", "CTO", "VP Product"],
    "Business Consulting": ["CEO", "COO", "Head of Operations"],
    "IT Consulting": ["CIO", "IT Director", "Head of IT"],
    "SEO": ["Head of Marketing", "VP Growth", "CEO"],
}


def identify_decision_makers(
    conn: Any,
    *,
    company_id: int,
    company_name: str,
    matched_services: list[str],
    ollama_client: OllamaClient | None = None,
) -> dict[str, Any]:
    """Return publicly named leaders from SQLite contacts; never invent person names."""
    rows = conn.execute(
        """
        SELECT person_name, job_title, source_url
        FROM contacts
        WHERE company_id = ? AND person_name IS NOT NULL AND TRIM(person_name) != ''
        """,
        (company_id,),
    ).fetchall()

    named_contacts = [
        {
            "person_name": r["person_name"],
            "job_title": r["job_title"] or "Executive",
            "source_url": r["source_url"],
            "status": "PUBLISHED",
        }
        for r in rows
    ]

    recommended_roles: list[str] = []
    for svc in matched_services:
        for role in DEFAULT_ROLES_BY_SERVICE.get(svc, []):
            if role not in recommended_roles:
                recommended_roles.append(role)
    if not recommended_roles:
        recommended_roles = ["CEO", "CTO", "Head of Technology", "Head of Operations"]

    return {
        "company_name": company_name,
        "named_decision_makers": named_contacts,
        "target_roles_without_named_person": [] if named_contacts else recommended_roles[:4],
        "note": (
            "Named contacts sourced strictly from official public pages."
            if named_contacts
            else "No named executives found on crawled public pages; returning target roles only without inventing identities."
        ),
    }
