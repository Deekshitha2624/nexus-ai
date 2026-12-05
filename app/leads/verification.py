"""Evidence-backed lead verification.

A company is *verified* only when stored evidence supports it. Every decision is
returned as an explicit check with a human-readable detail, so the dashboard
never shows a lead whose status it cannot explain.

Tiers:
  VERIFIED   - all of: identity validated (name confirmed), domain known,
               qualified by scoring, evidence from the company's own domain.
  LIKELY     - same as VERIFIED except the name could not be confirmed
               automatically (identity REVIEW). Real small firms often fail the
               name check, so these are shown separately and never auto-sent.
  UNVERIFIED - anything else. REJECTED identities are never promoted.

Contact-ready: VERIFIED or LIKELY, plus a publicly listed email whose source
page is on the company's own domain.
"""

from __future__ import annotations

from collections import Counter
from typing import Any
from urllib.parse import urlparse

QUALIFYING_CLASSES = ("HIGH PRIORITY", "POTENTIAL")
REQUIRED_CHECKS = ("identity", "domain", "qualified", "own_site")
TIER_ORDER = {"VERIFIED": 0, "LIKELY": 1, "UNVERIFIED": 2}
CHECK_LABELS = {
    "identity": "Identity validated",
    "domain": "Official domain known",
    "qualified": "Qualified by AI scoring",
    "own_site": "Evidence from company's own website",
    "sourced_email": "Public email sourced from own domain",
}


def normalize_host(value: str | None) -> str | None:
    if not value or not str(value).strip():
        return None
    raw = str(value).strip().lower()
    if "://" not in raw:
        raw = "http://" + raw
    host = urlparse(raw).hostname or ""
    if host.startswith("www."):
        host = host[4:]
    return host or None


def host_belongs_to(host: str | None, domain: str | None) -> bool:
    return bool(host and domain and (host == domain or host.endswith("." + domain)))


def _safe_http_url(value: str | None) -> str | None:
    if not value:
        return None
    parsed = urlparse(str(value))
    return str(value) if parsed.scheme in ("http", "https") and parsed.netloc else None


def evaluate_leads(conn: Any, *, min_score: int = 60) -> list[dict[str, Any]]:
    """Return every company with its lead score, evidence and contact checks."""
    companies = conn.execute(
        """
        SELECT c.id, c.company_name, c.official_domain, c.website_url, c.country,
               c.industry, c.headquarters, c.description, c.employee_count,
               c.employee_count_status, c.identity_status, c.identity_notes,
               ls.classification, ls.total_score, ls.explanation
        FROM companies c
        LEFT JOIN lead_scores ls ON ls.company_id = c.id
        ORDER BY COALESCE(ls.total_score, 0) DESC, c.id
        """
    ).fetchall()
    evidence_rows = conn.execute(
        "SELECT id, company_id, source_url, evidence_category, extracted_text FROM evidence"
    ).fetchall()
    contact_rows = conn.execute(
        """
        SELECT id, company_id, person_name, job_title, email, email_source_url,
               email_status, phone, phone_source_url, source_url
        FROM contacts
        """
    ).fetchall()

    evidence_by_company: dict[int, list[Any]] = {}
    for row in evidence_rows:
        evidence_by_company.setdefault(row["company_id"], []).append(row)
    contacts_by_company: dict[int, list[Any]] = {}
    for row in contact_rows:
        contacts_by_company.setdefault(row["company_id"], []).append(row)

    leads: list[dict[str, Any]] = []
    for c in companies:
        domain = normalize_host(c["official_domain"])
        total = int(c["total_score"] or 0)
        classification = c["classification"] or "UNSCORED"
        evidence = evidence_by_company.get(c["id"], [])
        own_evidence = [e for e in evidence if host_belongs_to(normalize_host(e["source_url"]), domain)]
        contacts = contacts_by_company.get(c["id"], [])
        sourced_emails = [
            ct
            for ct in contacts
            if ct["email"]
            and ct["email_status"] == "PUBLICLY_LISTED"
            and host_belongs_to(normalize_host(ct["email_source_url"]), domain)
        ]

        checks = {
            "identity": {
                "passed": c["identity_status"] == "VERIFIED",
                "detail": c["identity_status"] or "NOT_CHECKED",
            },
            "domain": {"passed": bool(domain), "detail": domain or "missing"},
            "qualified": {
                "passed": classification in QUALIFYING_CLASSES and total >= min_score,
                "detail": f"{classification} · {total}/100",
            },
            "own_site": {
                "passed": bool(own_evidence),
                "detail": f"{len(own_evidence)} page(s) on {domain or 'unknown domain'}",
            },
            "sourced_email": {
                "passed": bool(sourced_emails),
                "detail": (
                    f"{len(sourced_emails)} sourced email(s)"
                    if sourced_emails
                    else "no publicly listed email on company domain"
                ),
            },
        }
        others_pass = all(checks[k]["passed"] for k in REQUIRED_CHECKS if k != "identity")
        if checks["identity"]["passed"] and others_pass:
            tier = "VERIFIED"
        elif c["identity_status"] == "REVIEW" and others_pass:
            tier = "LIKELY"
        else:
            tier = "UNVERIFIED"
        verified = tier == "VERIFIED"
        contact_ready = tier in ("VERIFIED", "LIKELY") and checks["sourced_email"]["passed"]
        leads.append(
            {
                "id": c["id"],
                "company_name": c["company_name"],
                "domain": domain,
                "website": _safe_http_url(c["website_url"]),
                "country": c["country"],
                "industry": c["industry"],
                "headquarters": c["headquarters"],
                "description": c["description"],
                "employee_count": c["employee_count"],
                "employee_count_status": c["employee_count_status"],
                "classification": classification,
                "total_score": total,
                "explanation": c["explanation"],
                "tier": tier,
                "verified": verified,
                "contact_ready": contact_ready,
                "checks": [
                    {"key": k, "label": CHECK_LABELS[k], **checks[k]}
                    for k in ("identity", "domain", "qualified", "own_site", "sourced_email")
                ],
                "failed_checks": [k for k in REQUIRED_CHECKS if not checks[k]["passed"]],
                "evidence_count": len(evidence),
                "own_evidence_count": len(own_evidence),
                "contacts": [
                    {
                        "id": ct["id"],
                        "person_name": ct["person_name"],
                        "job_title": ct["job_title"],
                        "email": ct["email"],
                        "email_status": ct["email_status"],
                        "email_source_url": _safe_http_url(ct["email_source_url"]),
                        "phone": ct["phone"],
                        "phone_source_url": _safe_http_url(ct["phone_source_url"]),
                        "source_url": _safe_http_url(ct["source_url"]),
                    }
                    for ct in contacts
                ],
                "evidence": [
                    {
                        "id": e["id"],
                        "source_url": _safe_http_url(e["source_url"]),
                        "category": e["evidence_category"],
                        "excerpt": (e["extracted_text"] or "")[:400],
                    }
                    for e in own_evidence[:10]
                ],
            }
        )
    return leads


def summarize_leads(leads: list[dict[str, Any]]) -> dict[str, Any]:
    """Counts and the most common reasons companies fail verification."""
    failure_reasons: Counter[str] = Counter()
    for lead in leads:
        if lead["tier"] == "UNVERIFIED":
            failure_reasons.update(lead["failed_checks"])
    return {
        "companies_total": len(leads),
        "verified": sum(1 for lead in leads if lead["tier"] == "VERIFIED"),
        "likely": sum(1 for lead in leads if lead["tier"] == "LIKELY"),
        "contact_ready": sum(1 for lead in leads if lead["contact_ready"]),
        "unverified": sum(1 for lead in leads if lead["tier"] == "UNVERIFIED"),
        "failure_reasons": [
            {"check": k, "label": CHECK_LABELS[k], "count": n} for k, n in failure_reasons.most_common()
        ],
    }
