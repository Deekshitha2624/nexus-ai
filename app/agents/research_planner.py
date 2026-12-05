from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from app.agents.ollama_client import OllamaClient
from app.database import utc_now

ALLOWED_PAGES = [
    "/about",
    "/about-us",
    "/company",
    "/services",
    "/products",
    "/solutions",
    "/contact",
    "/contact-us",
    "/team",
    "/leadership",
    "/careers",
    "/jobs",
    "/news",
    "/blog",
]


@dataclass
class ResearchPlan:
    missing_fields: list[str]
    pages_to_inspect: list[str]
    source_categories: list[str]
    needs_additional_research: bool
    rationale: str


def plan_company_research(
    conn: Any,
    company_row: Any,
    *,
    iteration: int,
    ollama_client: OllamaClient,
) -> ResearchPlan:
    company_id = int(company_row["id"])
    missing: list[str] = []
    if not company_row["description"]:
        missing.append("description")
    if not company_row["services"]:
        missing.append("services")
    if company_row["employee_count_status"] == "UNKNOWN":
        missing.append("employee_count")
    if not company_row["headquarters"]:
        missing.append("headquarters")

    contacts_count = conn.execute("SELECT COUNT(*) FROM contacts WHERE company_id = ?", (company_id,)).fetchone()[0]
    signals_count = conn.execute("SELECT COUNT(*) FROM business_signals WHERE company_id = ?", (company_id,)).fetchone()[0]
    ev_count = conn.execute("SELECT COUNT(*) FROM evidence WHERE company_id = ?", (company_id,)).fetchone()[0]

    if contacts_count == 0:
        missing.append("contacts")
    if signals_count == 0:
        missing.append("business_signals")

    # If site is already blocked by robots.txt, do not request further web crawling.
    if company_row["research_status"] in ("BLOCKED_ROBOTS", "UNREACHABLE"):
        plan = ResearchPlan(
            missing_fields=missing,
            pages_to_inspect=[],
            source_categories=[],
            needs_additional_research=False,
            rationale=f"Website status is {company_row['research_status']}; cannot crawl further without violating access rules.",
        )
        _save_plan(conn, company_id, iteration, plan)
        return plan

    prompt = f"""You are Agent 1 (Company Research Planner) for NEXUS AI.
Company: {company_row['company_name']} ({company_row['official_domain']})
Research iteration: {iteration}
Stored evidence count: {ev_count}
Missing fields: {missing or ['none']}
Allowed website paths: {ALLOWED_PAGES}

Decide whether additional website research is necessary right now and which pages/source categories to inspect.
If evidence count >= 4 and only employee_count is missing, additional website crawling is usually NOT needed unless /about or /careers was not checked.

Return valid JSON only:
{{
  "pages_to_inspect": ["/about", "/careers"],
  "source_categories": ["official_website", "careers"],
  "needs_additional_research": true,
  "rationale": "..."
}}"""

    try:
        resp = ollama_client.chat(
            [
                {"role": "system", "content": "You are a research planner. Output valid JSON only."},
                {"role": "user", "content": prompt},
            ],
            json_mode=True,
            temperature=0.0,
        )
        parsed = resp.get("parsed") or {}
        pages = [p for p in (parsed.get("pages_to_inspect") or []) if isinstance(p, str) and p.startswith("/")][:6]
        cats = [str(c) for c in (parsed.get("source_categories") or []) if c][:5]
        needs_more = bool(parsed.get("needs_additional_research")) and len(missing) > 0
        rationale = str(parsed.get("rationale") or "Planned based on missing fields.")
    except Exception as exc:
        pages = ["/about", "/services", "/contact", "/careers"] if ev_count < 2 else []
        cats = ["official_website"] if pages else []
        needs_more = ev_count < 2
        rationale = f"Deterministic fallback plan (Ollama error: {exc})."

    plan = ResearchPlan(
        missing_fields=missing,
        pages_to_inspect=pages,
        source_categories=cats,
        needs_additional_research=needs_more,
        rationale=rationale,
    )
    _save_plan(conn, company_id, iteration, plan)
    return plan


def _save_plan(conn: Any, company_id: int, iteration: int, plan: ResearchPlan) -> None:
    conn.execute(
        """
        INSERT INTO ai_research_plans (
            company_id, iteration, missing_fields, pages_to_inspect,
            source_categories, rationale, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (
            company_id,
            iteration,
            json.dumps(plan.missing_fields),
            json.dumps(plan.pages_to_inspect),
            json.dumps(plan.source_categories),
            plan.rationale,
            utc_now(),
        ),
    )
    conn.commit()
