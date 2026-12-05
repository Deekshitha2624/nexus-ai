from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from app.agents.ollama_client import OllamaClient
from app.agents.research_controller import run_controller_for_company
from app.config import get_settings
from app.dashboard.queries import prepare_all_schemas
from app.database import get_connection, init_db, utc_now
from app.discovery.identity_validator import validate_company_identity
from app.discovery.runner import run_phase2_discovery
from app.exports.complete_export import export_complete_intelligence
from app.research.crawler import WebsiteCrawler
from app.research.runner import research_single_company
from app.signals.detector import collect_company_signals
from app.sources.companies_house import search_companies_house
from app.sources.mca import search_india_mca
from app.sources.sec_edgar import search_sec_edgar_company

EXPANSION_ORDER = ["SG", "US", "GB", "CA", "AU", "AE"]
BUYER_INDUSTRIES = [
    "Fintech",
    "Healthcare Technology",
    "Logistics and Supply Chain",
    "E-commerce",
    "Manufacturing",
    "EdTech",
]


def _verify_registry_for_company(conn: Any, company_row: Any) -> dict[str, Any]:
    country = company_row["country"]
    name = company_row["company_name"]
    cid = int(company_row["id"])
    now = utc_now()

    if country == "US":
        res = search_sec_edgar_company(name)
        if res.get("status") == "VERIFIED":
            conn.execute(
                "UPDATE companies SET registry_id = ?, registry_source = 'sec_edgar', updated_at = ? WHERE id = ?",
                (res["cik"], now, cid),
            )
            conn.execute(
                """
                INSERT INTO evidence (company_id, source_url, source_type, evidence_category, extracted_text, fact_type, extracted_at)
                VALUES (?, ?, 'sec_edgar', 'registry', ?, 'FACT', ?)
                """,
                (cid, res["filing_url"], f"SEC EDGAR verified CIK {res['cik']} ({res.get('sic_description') or 'N/A'})", now),
            )
            conn.commit()
        return res

    if country == "GB":
        res = search_companies_house(name)
        if res.get("status") == "VERIFIED":
            conn.execute(
                "UPDATE companies SET registry_id = ?, registry_source = 'companies_house', updated_at = ? WHERE id = ?",
                (res["company_number"], now, cid),
            )
            conn.execute(
                """
                INSERT INTO evidence (company_id, source_url, source_type, evidence_category, extracted_text, fact_type, extracted_at)
                VALUES (?, ?, 'companies_house', 'registry', ?, 'FACT', ?)
                """,
                (cid, res["profile_url"], f"Companies House #{res['company_number']} ({res.get('company_status')})", now),
            )
            conn.commit()
        return res

    if country == "IN":
        return search_india_mca(name)

    return {"status": "SKIPPED", "reason": f"No dedicated registry adapter configured for {country}"}


def run_phase7_expansion(
    *,
    countries: list[str] | None = None,
    companies_per_country: int = 5,
    db_path: Path | None = None,
    run_agentic: bool = True,
) -> dict[str, Any]:
    settings = get_settings()
    resolved_db = init_db(db_path or settings.database_path)
    target_countries = countries or ["SG", "US"]

    crawler = WebsiteCrawler(
        max_pages=settings.max_pages_per_company,
        timeout_seconds=settings.http_timeout_seconds,
        crawl_delay_seconds=settings.crawl_delay_seconds,
    )
    ollama = OllamaClient(settings) if run_agentic else None

    country_reports: list[dict[str, Any]] = []
    for code in target_countries:
        disc = run_phase2_discovery(
            countries=[code],
            industries=BUYER_INDUSTRIES,
            max_companies=companies_per_country,
            db_path=resolved_db,
        )
        new_ids = [c["id"] for c in disc["companies"]]
        processed: list[dict[str, Any]] = []

        with get_connection(resolved_db) as conn:
            prepare_all_schemas(conn)
            for cid in new_ids:
                row = conn.execute("SELECT * FROM companies WHERE id = ?", (cid,)).fetchone()
                if not row:
                    continue
                id_res = validate_company_identity(conn, row, timeout_seconds=settings.http_timeout_seconds)
                row = conn.execute("SELECT * FROM companies WHERE id = ?", (cid,)).fetchone()
                reg_res = _verify_registry_for_company(conn, row)
                web_res = research_single_company(conn, row, crawler)
                sig_res = collect_company_signals(conn, row, crawler, timeout_seconds=settings.http_timeout_seconds)

                ai_res: dict[str, Any] = {}
                if ollama is not None:
                    ai_res = run_controller_for_company(
                        conn,
                        cid,
                        ollama_client=ollama,
                        crawler=crawler,
                        max_iterations=settings.max_research_iterations,
                        max_text_chars=settings.max_text_length_per_llm_call,
                    )

                processed.append(
                    {
                        "company_id": cid,
                        "company_name": id_res.after_name,
                        "domain": id_res.official_domain,
                        "country": code,
                        "identity_status": id_res.identity_status,
                        "registry_status": reg_res.get("status"),
                        "pages_crawled": web_res["pages_crawled"],
                        "signals_added": sig_res["signals_added"],
                        "score": ai_res.get("total_score"),
                        "classification": ai_res.get("classification"),
                    }
                )

        country_reports.append(
            {
                "country": code,
                "discovered": disc["companies_discovered"],
                "errors": disc["errors"],
                "companies": processed,
            }
        )

    exports = export_complete_intelligence(db_path=resolved_db)
    return {"countries": country_reports, "exports": exports}


def main() -> None:
    parser = argparse.ArgumentParser(description="NEXUS AI Phase 7 Country Expansion Runner")
    parser.add_argument("--countries", nargs="+", default=["SG", "US"], help="Country codes in expansion order")
    parser.add_argument("--per-country", type=int, default=5, help="Max companies per country")
    args = parser.parse_args()
    report = run_phase7_expansion(countries=args.countries, companies_per_country=args.per_country)
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
