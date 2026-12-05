from __future__ import annotations

import json
from typing import Any

from app.dashboard.schema import ensure_phase6_schema
from app.database import utc_now
from app.discovery.identity_validator import ensure_identity_columns
from app.signals.schema import ensure_phase4_schema


def prepare_all_schemas(conn: Any) -> None:
    ensure_identity_columns(conn)
    ensure_phase4_schema(conn)
    ensure_phase6_schema(conn)


def get_overview_metrics(conn: Any) -> dict[str, Any]:
    prepare_all_schemas(conn)
    total_companies = conn.execute("SELECT COUNT(*) FROM companies").fetchone()[0]
    verified_identity = conn.execute(
        "SELECT COUNT(*) FROM companies WHERE identity_status = 'VERIFIED'"
    ).fetchone()[0]
    researched = conn.execute(
        "SELECT COUNT(*) FROM companies WHERE research_status = 'RESEARCHED'"
    ).fetchone()[0]
    awaiting_review = conn.execute(
        """
        SELECT COUNT(*) FROM companies c
        LEFT JOIN lead_scores ls ON ls.company_id = c.id
        LEFT JOIN manual_reviews mr ON mr.company_id = c.id
        WHERE (ls.classification = 'REVIEW' OR c.employee_count_status = 'UNKNOWN' OR c.identity_status = 'REVIEW')
          AND COALESCE(mr.review_status, 'PENDING') IN ('PENDING', 'NEEDS_MORE_RESEARCH')
        """
    ).fetchone()[0]

    qual_counts = {"HIGH PRIORITY": 0, "POTENTIAL": 0, "REVIEW": 0, "LOW PRIORITY": 0}
    for r in conn.execute("SELECT classification, COUNT(*) AS c FROM lead_scores GROUP BY classification").fetchall():
        qual_counts[r["classification"]] = r["c"]

    total_contacts = conn.execute("SELECT COUNT(*) FROM contacts").fetchone()[0]
    total_signals = conn.execute("SELECT COUNT(*) FROM business_signals").fetchone()[0]
    total_evidence = conn.execute("SELECT COUNT(*) FROM evidence").fetchone()[0]
    total_runs = conn.execute("SELECT COUNT(*) FROM discovery_runs").fetchone()[0]

    country_dist = [
        dict(r) for r in conn.execute("SELECT country, COUNT(*) AS count FROM companies GROUP BY country ORDER BY count DESC").fetchall()
    ]
    industry_dist = [
        dict(r) for r in conn.execute("SELECT COALESCE(industry, 'UNKNOWN') AS industry, COUNT(*) AS count FROM companies GROUP BY industry ORDER BY count DESC").fetchall()
    ]
    service_dist = [
        dict(r) for r in conn.execute("SELECT service_name, COUNT(*) AS count FROM service_matches GROUP BY service_name ORDER BY count DESC").fetchall()
    ]
    recent_runs = [
        dict(r) for r in conn.execute("SELECT * FROM discovery_runs ORDER BY id DESC LIMIT 10").fetchall()
    ]
    recent_tasks = [
        dict(r)
        for r in conn.execute(
            """
            SELECT rt.*, c.company_name
            FROM research_tasks rt
            LEFT JOIN companies c ON c.id = rt.company_id
            ORDER BY rt.id DESC LIMIT 12
            """
        ).fetchall()
    ]
    recent_failures = [
        dict(r)
        for r in conn.execute(
            "SELECT source_name, action, query_or_url, error_message, logged_at FROM source_usage_logs WHERE status = 'ERROR' ORDER BY id DESC LIMIT 15"
        ).fetchall()
    ]

    return {
        "total_companies": total_companies,
        "verified_identity": verified_identity,
        "researched": researched,
        "awaiting_review": awaiting_review,
        "qualification_counts": qual_counts,
        "total_contacts": total_contacts,
        "total_signals": total_signals,
        "total_evidence": total_evidence,
        "total_runs": total_runs,
        "country_dist": country_dist,
        "industry_dist": industry_dist,
        "service_dist": service_dist,
        "recent_runs": recent_runs,
        "recent_tasks": recent_tasks,
        "recent_failures": recent_failures,
    }


def get_companies_table(
    conn: Any,
    *,
    search: str = "",
    country: str = "All",
    industry: str = "All",
    classification: str = "All",
) -> list[dict[str, Any]]:
    prepare_all_schemas(conn)
    rows = conn.execute(
        """
        SELECT c.*, ls.total_score, ls.classification, mr.review_status
        FROM companies c
        LEFT JOIN lead_scores ls ON ls.company_id = c.id
        LEFT JOIN manual_reviews mr ON mr.company_id = c.id
        ORDER BY COALESCE(ls.total_score, -1) DESC, c.id ASC
        """
    ).fetchall()

    results: list[dict[str, Any]] = []
    q = search.strip().lower()
    for r in rows:
        item = dict(r)
        if q and q not in (item["company_name"] or "").lower() and q not in (item["official_domain"] or "").lower():
            continue
        if country != "All" and item["country"] != country:
            continue
        if industry != "All" and (item["industry"] or "UNKNOWN") != industry:
            continue
        if classification != "All" and (item["classification"] or "UNSCORED") != classification:
            continue
        results.append(item)
    return results


def get_company_detail(conn: Any, company_id: int) -> dict[str, Any] | None:
    prepare_all_schemas(conn)
    comp = conn.execute("SELECT * FROM companies WHERE id = ?", (company_id,)).fetchone()
    if not comp:
        return None
    contacts = [dict(r) for r in conn.execute("SELECT * FROM contacts WHERE company_id = ? ORDER BY id ASC", (company_id,)).fetchall()]
    signals = [dict(r) for r in conn.execute("SELECT * FROM business_signals WHERE company_id = ? ORDER BY id ASC", (company_id,)).fetchall()]
    plans = [dict(r) for r in conn.execute("SELECT * FROM ai_research_plans WHERE company_id = ? ORDER BY iteration ASC", (company_id,)).fetchall()]
    tasks = [dict(r) for r in conn.execute("SELECT * FROM research_tasks WHERE company_id = ? ORDER BY id ASC", (company_id,)).fetchall()]
    matches = [dict(r) for r in conn.execute("SELECT * FROM service_matches WHERE company_id = ? ORDER BY id ASC", (company_id,)).fetchall()]
    score_row = conn.execute("SELECT * FROM lead_scores WHERE company_id = ?", (company_id,)).fetchone()
    assessment_row = conn.execute("SELECT * FROM ai_assessments WHERE company_id = ? ORDER BY id DESC LIMIT 1", (company_id,)).fetchone()
    review_row = conn.execute("SELECT * FROM manual_reviews WHERE company_id = ?", (company_id,)).fetchone()
    evidence_rows = [dict(r) for r in conn.execute("SELECT * FROM evidence WHERE company_id = ? ORDER BY id DESC LIMIT 25", (company_id,)).fetchall()]

    return {
        "company": dict(comp),
        "contacts": contacts,
        "signals": signals,
        "plans": plans,
        "tasks": tasks,
        "service_matches": matches,
        "lead_score": dict(score_row) if score_row else None,
        "ai_assessment": dict(assessment_row) if assessment_row else None,
        "manual_review": dict(review_row) if review_row else None,
        "evidence": evidence_rows,
    }


def get_contacts_filtered(
    conn: Any,
    *,
    country: str = "All",
    company_name: str = "All",
    department: str = "All",
    availability: str = "All",
) -> list[dict[str, Any]]:
    prepare_all_schemas(conn)
    rows = conn.execute(
        """
        SELECT ct.*, c.company_name, c.country, c.official_domain
        FROM contacts ct
        JOIN companies c ON c.id = ct.company_id
        ORDER BY c.id ASC, ct.id ASC
        """
    ).fetchall()
    out: list[dict[str, Any]] = []
    for r in rows:
        item = dict(r)
        if country != "All" and item["country"] != country:
            continue
        if company_name != "All" and item["company_name"] != company_name:
            continue
        if department != "All" and (item["department"] or "N/A") != department:
            continue
        if availability == "Has Email" and not item["email"]:
            continue
        if availability == "Has Phone" and not item["phone"]:
            continue
        if availability == "Named Person" and not item["person_name"]:
            continue
        out.append(item)
    return out


def get_signals_filtered(
    conn: Any,
    *,
    country: str = "All",
    industry: str = "All",
    category: str = "All",
    service: str = "All",
    classification: str = "All",
    strength: str = "All",
) -> list[dict[str, Any]]:
    prepare_all_schemas(conn)
    rows = conn.execute(
        """
        SELECT bs.*, c.company_name, c.country, c.industry
        FROM business_signals bs
        JOIN companies c ON c.id = bs.company_id
        ORDER BY bs.id DESC
        """
    ).fetchall()
    out: list[dict[str, Any]] = []
    for r in rows:
        item = dict(r)
        if country != "All" and item["country"] != country:
            continue
        if industry != "All" and (item["industry"] or "UNKNOWN") != industry:
            continue
        if category != "All" and item["signal_category"] != category:
            continue
        if classification != "All" and item["classification"] != classification:
            continue
        if strength != "All" and (item["confidence"] or "MEDIUM") != strength:
            continue
        rel = json.loads(item["related_services"] or "[]") if item["related_services"] else []
        if service != "All" and service not in rel:
            continue
        out.append(item)
    return out


def get_agentic_history(conn: Any) -> list[dict[str, Any]]:
    prepare_all_schemas(conn)
    rows = conn.execute(
        """
        SELECT c.id AS company_id, c.company_name, c.official_domain, c.research_status,
               (SELECT COUNT(*) FROM ai_research_plans p WHERE p.company_id = c.id) AS iterations,
               (SELECT COUNT(*) FROM research_tasks t WHERE t.company_id = c.id AND t.status = 'COMPLETED') AS tasks_completed,
               (SELECT COUNT(*) FROM research_tasks t WHERE t.company_id = c.id AND t.status = 'FAILED') AS tasks_failed,
               (SELECT COUNT(*) FROM evidence e WHERE e.company_id = c.id) AS evidence_count,
               (SELECT rationale FROM ai_research_plans p WHERE p.company_id = c.id ORDER BY p.iteration DESC LIMIT 1) AS latest_rationale,
               ls.total_score, ls.classification, aa.evidence_strength, aa.assessed_at
        FROM companies c
        LEFT JOIN lead_scores ls ON ls.company_id = c.id
        LEFT JOIN ai_assessments aa ON aa.company_id = c.id
        ORDER BY c.id ASC
        """
    ).fetchall()
    return [dict(r) for r in rows]


def get_review_queue(
    conn: Any,
    *,
    review_status: str = "All",
    reason_filter: str = "All",
) -> list[dict[str, Any]]:
    prepare_all_schemas(conn)
    rows = conn.execute(
        """
        SELECT c.*, ls.total_score, ls.classification, aa.evidence_strength,
               mr.review_status, mr.reviewer_notes, mr.reviewed_at,
               (SELECT COUNT(*) FROM service_matches sm WHERE sm.company_id = c.id) AS service_match_count,
               (SELECT COUNT(*) FROM business_signals bs WHERE bs.company_id = c.id) AS signal_count
        FROM companies c
        LEFT JOIN lead_scores ls ON ls.company_id = c.id
        LEFT JOIN ai_assessments aa ON aa.company_id = c.id
        LEFT JOIN manual_reviews mr ON mr.company_id = c.id
        ORDER BY c.id ASC
        """
    ).fetchall()

    queue: list[dict[str, Any]] = []
    for r in rows:
        item = dict(r)
        reasons: list[str] = []
        if item["identity_status"] != "VERIFIED":
            reasons.append("Incomplete identity verification")
        if item["employee_count_status"] == "UNKNOWN":
            reasons.append("Unknown employee count")
        if item["evidence_strength"] in (None, "WEAK"):
            reasons.append("Weak or limited evidence")
        if item["service_match_count"] > 0 and item["signal_count"] == 0:
            reasons.append("Service matches without buying-intent signals")
        if item["classification"] == "REVIEW":
            reasons.append("AI classification is REVIEW")
        if not reasons:
            continue

        item["review_reasons"] = reasons
        item["effective_review_status"] = item["review_status"] or "PENDING"

        if review_status != "All" and item["effective_review_status"] != review_status:
            continue
        if reason_filter != "All" and reason_filter not in reasons:
            continue
        queue.append(item)
    return queue


def save_manual_review(
    conn: Any,
    *,
    company_id: int,
    review_status: str,
    reviewer_notes: str = "",
) -> None:
    """Persist manual review without overwriting original AI assessments or lead_scores."""
    prepare_all_schemas(conn)
    if review_status not in ("PENDING", "APPROVED", "REJECTED", "NEEDS_MORE_RESEARCH"):
        raise ValueError(f"Invalid review status: {review_status}")
    now = utc_now()
    conn.execute(
        """
        INSERT INTO manual_reviews (company_id, review_status, reviewer_notes, reviewed_at, updated_at)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(company_id) DO UPDATE SET
            review_status = excluded.review_status,
            reviewer_notes = excluded.reviewer_notes,
            reviewed_at = excluded.reviewed_at,
            updated_at = excluded.updated_at
        """,
        (company_id, review_status, reviewer_notes.strip(), now, now),
    )
    conn.commit()
