"""Pipeline funnel: where companies drop out between discovery and outreach.

Counts are computed from data the orchestrator already stores, so the report is
accurate for past runs too. Use it to see the real bottleneck on your machine.
"""

from __future__ import annotations

from typing import Any

from app.leads.verification import host_belongs_to, normalize_host


def build_funnel(conn: Any, *, campaign_id: int | None = None, min_score: int = 60) -> dict[str, Any]:
    params: list[Any] = []
    scope = ""
    if campaign_id is not None:
        scope = "AND cc.campaign_id = ?"
        params.append(campaign_id)

    discovered = conn.execute(
        f"""
        SELECT COUNT(DISTINCT cc.company_id) FROM campaign_companies cc
        WHERE 1 = 1 {scope}
        """,
        params,
    ).fetchone()[0]

    rows = conn.execute(
        f"""
        SELECT c.id, c.identity_status, c.official_domain, c.identity_source_url,
               ls.total_score, ls.classification,
               (SELECT COUNT(*) FROM email_drafts d WHERE d.company_id = c.id) AS draft_count
        FROM companies c
        LEFT JOIN lead_scores ls ON ls.company_id = c.id
        WHERE c.id IN (
            SELECT cc.company_id FROM campaign_companies cc WHERE 1 = 1 {scope}
        )
        """,
        params,
    ).fetchall() if discovered else []

    domain_by_company = {
        r["id"]: normalize_host(r["official_domain"]) for r in rows
    }
    own_site_companies: set[int] = set()
    for e in conn.execute("SELECT company_id, source_url FROM evidence").fetchall():
        if e["company_id"] in domain_by_company and host_belongs_to(
            normalize_host(e["source_url"]), domain_by_company[e["company_id"]]
        ):
            own_site_companies.add(e["company_id"])
    sourced_email_companies: set[int] = set()
    for ct in conn.execute(
        "SELECT company_id, email, email_status, email_source_url FROM contacts WHERE email IS NOT NULL AND TRIM(email) != ''"
    ).fetchall():
        if ct["company_id"] in domain_by_company and ct["email_status"] == "PUBLICLY_LISTED" and host_belongs_to(
            normalize_host(ct["email_source_url"]), domain_by_company[ct["company_id"]]
        ):
            sourced_email_companies.add(ct["company_id"])
    identity = {"VERIFIED": 0, "REVIEW": 0, "REJECTED": 0}
    stages = {
        "discovered": discovered,
        "homepage_reached": 0,
        "identity_checked": 0,
        "has_own_site_evidence": 0,
        "qualified": 0,
        "has_sourced_email": 0,
        "drafted": 0,
    }
    for r in rows:
        identity[r["identity_status"]] = identity.get(r["identity_status"], 0) + 1
        if r["identity_source_url"]:
            stages["homepage_reached"] += 1
        if r["identity_status"] in ("VERIFIED", "REVIEW", "REJECTED"):
            stages["identity_checked"] += 1
        if r["id"] in own_site_companies:
            stages["has_own_site_evidence"] += 1
        if (r["total_score"] or 0) >= min_score and r["classification"] in ("HIGH PRIORITY", "POTENTIAL"):
            stages["qualified"] += 1
        if r["id"] in sourced_email_companies:
            stages["has_sourced_email"] += 1
        if r["draft_count"] > 0:
            stages["drafted"] += 1

    biggest_drop = None
    ordered = list(stages.items())
    for (name_a, a), (name_b, b) in zip(ordered, ordered[1:]):
        if a > 0 and b < a:
            drop = a - b
            if biggest_drop is None or drop > biggest_drop["lost"]:
                biggest_drop = {"between": f"{name_a} → {name_b}", "lost": drop}

    return {
        "campaign_id": campaign_id,
        "stages": [{"key": k, "count": v} for k, v in stages.items()],
        "identity": identity,
        "biggest_drop": biggest_drop,
        "min_score": min_score,
    }
