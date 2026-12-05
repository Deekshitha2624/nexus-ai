from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from urllib.parse import urljoin

from app.agents.company_analyst import analyze_company_intelligence
from app.agents.decision_maker import identify_decision_makers
from app.agents.ollama_client import OllamaClient
from app.agents.qualification_agent import qualify_company
from app.agents.research_planner import plan_company_research
from app.agents.service_matcher import match_services
from app.agents.signal_analyst import analyze_business_signals
from app.config import get_settings
from app.database import get_connection, init_db, utc_now
from app.intelligence.validation import build_evidence_context
from app.research.crawler import WebsiteCrawler
from app.research.page_extractor import extract_page_content
from app.signals.schema import ensure_phase4_schema


def run_controller_for_company(
    conn: Any,
    company_id: int,
    *,
    ollama_client: OllamaClient,
    crawler: WebsiteCrawler | None = None,
    max_iterations: int = 3,
    max_text_chars: int = 6000,
) -> dict[str, Any]:
    """Agent 7 (Research Controller): conditional, bounded iterative research & analysis."""
    ensure_phase4_schema(conn)
    company_row = conn.execute("SELECT * FROM companies WHERE id = ?", (company_id,)).fetchone()
    if not company_row:
        raise ValueError(f"Company {company_id} not found")

    iterations_run = 0
    additional_pages_fetched = 0
    active_crawler = crawler or WebsiteCrawler(max_pages=4)

    for iteration in range(1, max_iterations + 1):
        iterations_run = iteration
        plan = plan_company_research(conn, company_row, iteration=iteration, ollama_client=ollama_client)

        if not plan.needs_additional_research or not plan.pages_to_inspect or iteration >= max_iterations:
            conn.execute(
                """
                INSERT INTO research_tasks (
                    company_id, task_type, status, iteration, created_at, updated_at
                ) VALUES (?, 'PLAN_COMPLETE', 'COMPLETED', ?, ?, ?)
                """,
                (company_id, iteration, utc_now(), utc_now()),
            )
            conn.commit()
            break

        # Conditional additional research: fetch planned pages not already in evidence
        existing_urls = {
            r["source_url"].rstrip("/")
            for r in conn.execute("SELECT source_url FROM evidence WHERE company_id = ?", (company_id,)).fetchall()
        }
        base_url = company_row["website_url"] or f"https://{company_row['official_domain']}/"
        fetched_this_round = 0
        for rel_path in plan.pages_to_inspect[:3]:
            target_url = urljoin(base_url, rel_path)
            if target_url.rstrip("/") in existing_urls:
                continue
            page, _err = active_crawler._fetch(target_url)
            if page:
                extracted = extract_page_content(page.html, page.url, page.page_category)
                if extracted.main_text:
                    conn.execute(
                        """
                        INSERT INTO evidence (
                            company_id, source_url, source_type, evidence_category,
                            extracted_text, fact_type, extracted_at
                        ) VALUES (?, ?, 'controller_followup', ?, ?, 'FACT', ?)
                        """,
                        (company_id, page.url, page.page_category, extracted.main_text[:1200], utc_now()),
                    )
                    fetched_this_round += 1
                    additional_pages_fetched += 1

        conn.execute(
            """
            INSERT INTO research_tasks (
                company_id, task_type, status, iteration, created_at, updated_at
            ) VALUES (?, 'FOLLOWUP_CRAWL', ?, ?, ?, ?)
            """,
            (company_id, "COMPLETED" if fetched_this_round > 0 else "NO_NEW_PAGES", iteration, utc_now(), utc_now()),
        )
        conn.commit()
        if fetched_this_round == 0:
            break

    # Refresh company row & build bounded evidence context for Analysts 2-6
    company_row = conn.execute("SELECT * FROM companies WHERE id = ?", (company_id,)).fetchone()
    evidence_context, valid_ids = build_evidence_context(conn, company_id, max_chars=max_text_chars)

    intel = analyze_company_intelligence(
        company_name=company_row["company_name"],
        domain=company_row["official_domain"] or "",
        country=company_row["country"],
        evidence_context=evidence_context,
        valid_evidence_ids=valid_ids,
        ollama_client=ollama_client,
    )

    stored_signals = [
        dict(r)
        for r in conn.execute(
            "SELECT signal_category, summary, classification, evidence_id FROM business_signals WHERE company_id = ?",
            (company_id,),
        ).fetchall()
    ]
    sig_analysis = analyze_business_signals(
        company_name=company_row["company_name"],
        stored_signals=stored_signals,
        evidence_context=evidence_context,
        valid_evidence_ids=valid_ids,
        ollama_client=ollama_client,
    )

    svc_matches = match_services(
        conn,
        company_id=company_id,
        company_name=company_row["company_name"],
        evidence_context=evidence_context,
        valid_evidence_ids=valid_ids,
        ollama_client=ollama_client,
    )

    dm = identify_decision_makers(
        conn,
        company_id=company_id,
        company_name=company_row["company_name"],
        matched_services=[m["service_name"] for m in svc_matches],
        ollama_client=ollama_client,
    )

    score = qualify_company(
        conn,
        company_row=company_row,
        company_intel=intel,
        signal_analysis=sig_analysis,
        service_matches=svc_matches,
        decision_makers=dm,
        valid_evidence_ids=valid_ids,
        ollama_client=ollama_client,
    )

    return {
        "company_id": company_id,
        "company_name": company_row["company_name"],
        "domain": company_row["official_domain"],
        "iterations_run": iterations_run,
        "additional_pages_fetched": additional_pages_fetched,
        "evidence_count": len(valid_ids),
        "signal_strength": sig_analysis["signal_strength"],
        "matched_services": [m["service_name"] for m in svc_matches],
        "named_decision_makers": len(dm["named_decision_makers"]),
        "total_score": score.total_score,
        "classification": score.classification,
        "explanation": score.explanation,
    }


def run_phase5_agentic_pipeline(db_path: Path | None = None) -> list[dict[str, Any]]:
    settings = get_settings()
    resolved_db = init_db(db_path or settings.database_path)
    ollama = OllamaClient(settings)
    crawler = WebsiteCrawler(
        max_pages=4,
        timeout_seconds=settings.http_timeout_seconds,
        crawl_delay_seconds=settings.crawl_delay_seconds,
    )

    results: list[dict[str, Any]] = []
    with get_connection(resolved_db) as conn:
        rows = conn.execute("SELECT id FROM companies ORDER BY id ASC").fetchall()
        for row in rows:
            results.append(
                run_controller_for_company(
                    conn,
                    int(row["id"]),
                    ollama_client=ollama,
                    crawler=crawler,
                    max_iterations=settings.max_research_iterations,
                    max_text_chars=settings.max_text_length_per_llm_call,
                )
            )
    return results


def main() -> None:
    report = run_phase5_agentic_pipeline()
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
