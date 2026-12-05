from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from app.agents.ollama_client import OllamaClient
from app.config import get_settings
from app.database import get_connection, init_db
from app.research.crawler import WebsiteCrawler
from app.signals.analyzer import analyze_company_signals_with_ollama
from app.signals.detector import collect_company_signals
from app.signals.schema import ensure_phase4_schema


def run_phase4_signals(
    db_path: Path | None = None,
    *,
    run_ollama: bool = True,
) -> dict[str, Any]:
    settings = get_settings()
    resolved_db = init_db(db_path or settings.database_path)
    crawler = WebsiteCrawler(
        max_pages=settings.max_pages_per_company,
        timeout_seconds=settings.http_timeout_seconds,
        crawl_delay_seconds=settings.crawl_delay_seconds,
    )
    ollama = OllamaClient(settings) if run_ollama else None

    per_company: list[dict[str, Any]] = []
    with get_connection(resolved_db) as conn:
        ensure_phase4_schema(conn)
        rows = conn.execute("SELECT * FROM companies ORDER BY id ASC").fetchall()
        for row in rows:
            cid = int(row["id"])
            sig_res = collect_company_signals(
                conn,
                row,
                crawler,
                timeout_seconds=settings.http_timeout_seconds,
            )
            ai_status = "SKIPPED"
            if ollama is not None:
                ai_res = analyze_company_signals_with_ollama(conn, cid, ollama_client=ollama)
                ai_status = ai_res["status"]

            per_company.append(
                {
                    "company_id": cid,
                    "company_name": row["company_name"],
                    "domain": row["official_domain"],
                    "pages_crawled": sig_res["pages_crawled"],
                    "boards_discovered": sig_res["boards_discovered"],
                    "postings_added": sig_res["postings_added"],
                    "signals_added": sig_res["signals_added"],
                    "ai_status": ai_status,
                    "errors": sig_res["errors"],
                }
            )

        summary = build_phase4_summary(conn)

    return {"companies": per_company, "summary": summary}


def build_phase4_summary(conn: Any) -> dict[str, Any]:
    total_companies = conn.execute("SELECT COUNT(*) FROM companies").fetchone()[0]
    boards_discovered = conn.execute(
        "SELECT COUNT(*) FROM career_boards WHERE status = 'DISCOVERED'"
    ).fetchone()[0]
    gh_postings = conn.execute(
        "SELECT COUNT(*) FROM job_postings WHERE ats_provider = 'greenhouse'"
    ).fetchone()[0]
    lever_postings = conn.execute(
        "SELECT COUNT(*) FROM job_postings WHERE ats_provider = 'lever'"
    ).fetchone()[0]
    total_signals = conn.execute("SELECT COUNT(*) FROM business_signals").fetchone()[0]
    grouped = {
        r["classification"]: r["c"]
        for r in conn.execute(
            "SELECT classification, COUNT(*) AS c FROM business_signals GROUP BY classification"
        ).fetchall()
    }
    no_signal_companies = [
        r["company_name"]
        for r in conn.execute(
            """
            SELECT c.company_name FROM companies c
            LEFT JOIN business_signals bs ON bs.company_id = c.id
            WHERE bs.id IS NULL
            ORDER BY c.id
            """
        ).fetchall()
    ]
    failures = [
        dict(r)
        for r in conn.execute(
            "SELECT source_name, query_or_url, error_message, logged_at FROM source_usage_logs WHERE status = 'ERROR' ORDER BY id DESC LIMIT 30"
        ).fetchall()
    ]
    example_signals = [
        dict(r)
        for r in conn.execute(
            """
            SELECT c.company_name, bs.signal_category, bs.classification, bs.summary,
                   bs.evidence_excerpt, bs.source_url, bs.related_services
            FROM business_signals bs
            JOIN companies c ON c.id = bs.company_id
            ORDER BY bs.id ASC
            LIMIT 10
            """
        ).fetchall()
    ]
    return {
        "companies_researched": total_companies,
        "career_boards_discovered": boards_discovered,
        "greenhouse_postings": gh_postings,
        "lever_postings": lever_postings,
        "total_signals": total_signals,
        "signals_by_classification": grouped,
        "companies_with_no_signals": no_signal_companies,
        "source_failures": failures,
        "example_signals": example_signals,
    }


def main() -> None:
    report = run_phase4_signals(run_ollama=True)
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
