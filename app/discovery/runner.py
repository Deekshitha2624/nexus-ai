from __future__ import annotations

import argparse
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.config import TARGET_INDUSTRIES, TARGET_SERVICES, get_settings
from app.database import get_connection, init_db, utc_now
from app.discovery.deduplicator import (
    infer_company_name_from_result,
    normalize_company_name,
)
from app.discovery.duckduckgo import DuckDuckGoDiscovery, SearchHit
from app.discovery.query_builder import DiscoveryQuery, build_discovery_queries


@dataclass
class StoredCompanyRecord:
    company_id: int
    company_name: str
    official_domain: str
    website_url: str
    country: str
    industry: str
    source_url: str
    search_query: str


def _upsert_company_from_hit(
    conn: Any,
    hit: SearchHit,
    dq: DiscoveryQuery,
    run_id: int,
) -> int:
    now = utc_now()
    company_name = infer_company_name_from_result(hit.title, hit.domain)
    normalized_name = normalize_company_name(company_name) or hit.domain.split(".")[0]
    website_url = f"https://{hit.domain}/"

    existing = conn.execute(
        """
        SELECT id FROM companies
        WHERE official_domain = ? OR (normalized_name = ? AND country = ?)
        """,
        (hit.domain, normalized_name, dq.country_code),
    ).fetchone()

    if existing:
        company_id = int(existing["id"])
        conn.execute(
            "UPDATE companies SET updated_at = ? WHERE id = ?",
            (now, company_id),
        )
    else:
        cur = conn.execute(
            """
            INSERT INTO companies (
                company_name, normalized_name, official_domain, website_url,
                country, industry, description, employee_count_status,
                research_status, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, 'UNKNOWN', 'DISCOVERED', ?, ?)
            """,
            (
                company_name,
                normalized_name,
                hit.domain,
                website_url,
                dq.country_code,
                dq.industry,
                hit.snippet[:500] if hit.snippet else None,
                now,
                now,
            ),
        )
        company_id = int(cur.lastrowid)

        conn.execute(
            """
            INSERT OR IGNORE INTO company_domains (company_id, domain, is_primary, source_url, created_at)
            VALUES (?, ?, 1, ?, ?)
            """,
            (company_id, hit.domain, hit.url, now),
        )

        if hit.snippet:
            conn.execute(
                """
                INSERT INTO evidence (
                    company_id, source_url, source_type, evidence_category,
                    extracted_text, fact_type, extracted_at
                ) VALUES (?, ?, 'duckduckgo_snippet', 'discovery', ?, 'FACT', ?)
                """,
                (company_id, hit.url, hit.snippet, hit.retrieved_at),
            )

    conn.execute(
        """
        INSERT OR IGNORE INTO discovery_results (
            run_id, company_id, source_name, search_query,
            result_title, result_url, snippet, domain, retrieved_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            run_id,
            company_id,
            hit.source_name,
            hit.search_query,
            hit.title,
            hit.url,
            hit.snippet,
            hit.domain,
            hit.retrieved_at,
        ),
    )
    return company_id


def run_phase2_discovery(
    *,
    countries: list[str] | None = None,
    industries: list[str] | None = None,
    max_companies: int = 10,
    db_path: Path | None = None,
) -> dict[str, Any]:
    settings = get_settings()
    resolved_db = init_db(db_path or settings.database_path)
    target_countries = countries or ["IN"]
    target_industries = industries or TARGET_INDUSTRIES[:8]

    queries = build_discovery_queries(
        target_countries,
        target_industries,
        max_queries=max(6, max_companies),
    )
    ddg = DuckDuckGoDiscovery(
        delay_seconds=settings.crawl_delay_seconds,
        timeout_seconds=int(settings.http_timeout_seconds),
    )

    started_at = utc_now()
    with get_connection(resolved_db) as conn:
        cur = conn.execute(
            """
            INSERT INTO discovery_runs (
                status, target_countries, target_industries, target_services,
                min_employees, max_employees, max_companies, started_at
            ) VALUES ('RUNNING', ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                json.dumps(target_countries),
                json.dumps(target_industries),
                json.dumps(TARGET_SERVICES),
                settings.min_employees,
                settings.max_employees,
                max_companies,
                started_at,
            ),
        )
        run_id = int(cur.lastrowid)
        conn.execute(
            """
            INSERT INTO sources (source_name, source_type, is_enabled, status, updated_at)
            VALUES ('duckduckgo', 'search', 1, 'READY', ?)
            ON CONFLICT(source_name) DO UPDATE SET status = 'READY', updated_at = excluded.updated_at
            """,
            (started_at,),
        )
        conn.commit()

    stored_companies: list[StoredCompanyRecord] = []
    seen_domains: set[str] = set()
    errors: list[str] = []

    for idx, dq in enumerate(queries):
        if len(stored_companies) >= max_companies:
            break
        if idx > 0 and ddg.delay_seconds > 0:
            import time
            time.sleep(ddg.delay_seconds)

        try:
            region = "in-en" if dq.country_code == "IN" else "wt-wt"
            hits = ddg.search_query(dq.query, max_results=8, region=region)
            with get_connection(resolved_db) as conn:
                conn.execute(
                    """
                    INSERT INTO source_usage_logs (
                        run_id, source_name, action, query_or_url,
                        status, records_returned, logged_at
                    ) VALUES (?, 'duckduckgo', 'search', ?, 'OK', ?, ?)
                    """,
                    (run_id, dq.query, len(hits), utc_now()),
                )
                for hit in hits:
                    if len(stored_companies) >= max_companies:
                        break
                    if hit.domain in seen_domains:
                        continue
                    seen_domains.add(hit.domain)
                    company_id = _upsert_company_from_hit(conn, hit, dq, run_id)
                    stored_companies.append(
                        StoredCompanyRecord(
                            company_id=company_id,
                            company_name=infer_company_name_from_result(hit.title, hit.domain),
                            official_domain=hit.domain,
                            website_url=f"https://{hit.domain}/",
                            country=dq.country_code,
                            industry=dq.industry,
                            source_url=hit.url,
                            search_query=dq.query,
                        )
                    )
                conn.commit()
        except Exception as exc:
            err_msg = f"Query '{dq.query}' failed: {exc}"
            errors.append(err_msg)
            with get_connection(resolved_db) as conn:
                conn.execute(
                    """
                    INSERT INTO source_usage_logs (
                        run_id, source_name, action, query_or_url,
                        status, records_returned, error_message, logged_at
                    ) VALUES (?, 'duckduckgo', 'search', ?, 'ERROR', 0, ?, ?)
                    """,
                    (run_id, dq.query, str(exc), utc_now()),
                )
                conn.commit()

    finished_at = utc_now()
    final_status = "COMPLETED" if stored_companies or not errors else "FAILED"
    with get_connection(resolved_db) as conn:
        conn.execute(
            """
            UPDATE discovery_runs
            SET status = ?, companies_discovered = ?, error_message = ?, finished_at = ?
            WHERE id = ?
            """,
            (
                final_status,
                len(stored_companies),
                "; ".join(errors) if errors else None,
                finished_at,
                run_id,
            ),
        )
        if errors and not stored_companies:
            conn.execute(
                "UPDATE sources SET status = 'ERROR', last_error = ?, updated_at = ? WHERE source_name = 'duckduckgo'",
                ("; ".join(errors), finished_at),
            )
        conn.commit()

    return {
        "run_id": run_id,
        "status": final_status,
        "database_path": str(resolved_db),
        "companies_discovered": len(stored_companies),
        "errors": errors,
        "companies": [
            {
                "id": c.company_id,
                "company_name": c.company_name,
                "official_domain": c.official_domain,
                "website_url": c.website_url,
                "country": c.country,
                "industry": c.industry,
                "source_url": c.source_url,
                "search_query": c.search_query,
            }
            for c in stored_companies
        ],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="NEXUS AI Phase 2 Discovery Runner")
    parser.add_argument("--country", nargs="+", default=["IN"], help="Target country codes")
    parser.add_argument("--limit", type=int, default=10, help="Max companies to discover")
    args = parser.parse_args()

    result = run_phase2_discovery(countries=args.country, max_companies=args.limit)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
