from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from app.config import get_settings
from app.database import get_connection, init_db, utc_now
from app.research.contact_extractor import (
    ExtractedEmail,
    ExtractedLeader,
    ExtractedPhone,
    extract_emails_and_phones,
    extract_leadership,
)
from app.research.crawler import WebsiteCrawler
from app.research.page_extractor import extract_page_content


def research_single_company(
    conn: Any,
    company_row: Any,
    crawler: WebsiteCrawler,
) -> dict[str, Any]:
    company_id = int(company_row["id"])
    company_name = company_row["company_name"]
    domain = company_row["official_domain"]
    website_url = company_row["website_url"] or f"https://{domain}/"
    now = utc_now()

    pages, errors = crawler.crawl_company(website_url, domain)
    if not pages:
        status = "BLOCKED_ROBOTS" if any("robots.txt" in e for e in errors) else "UNREACHABLE"
        conn.execute(
            "UPDATE companies SET research_status = ?, updated_at = ? WHERE id = ?",
            (status, now, company_id),
        )
        conn.execute(
            """
            INSERT INTO source_usage_logs (
                source_name, action, query_or_url, status, records_returned, error_message, logged_at
            ) VALUES ('official_website', 'crawl', ?, 'ERROR', 0, ?, ?)
            """,
            (website_url, "; ".join(errors) if errors else "No pages fetched", now),
        )
        conn.commit()
        return {
            "company_id": company_id,
            "company_name": company_name,
            "domain": domain,
            "pages_crawled": 0,
            "emails_found": [],
            "phones_found": [],
            "leaders_found": [],
            "services": [],
            "technologies": [],
            "research_status": status,
            "errors": errors,
        }

    descriptions: list[str] = []
    services_set: list[str] = []
    products_set: list[str] = []
    tech_set: list[str] = []
    headquarters: str | None = None
    all_emails: dict[str, ExtractedEmail] = {}
    all_phones: dict[str, ExtractedPhone] = {}
    all_leaders: dict[tuple[str, str], ExtractedLeader] = {}

    for page in pages:
        extracted = extract_page_content(page.html, page.url, page.page_category)
        if extracted.description and len(descriptions) < 2:
            descriptions.append(extracted.description)
        for s in extracted.services:
            if s not in services_set:
                services_set.append(s)
        for p in extracted.products:
            if p not in products_set:
                products_set.append(p)
        for t in extracted.technologies:
            if t not in tech_set:
                tech_set.append(t)
        if not headquarters and extracted.headquarters:
            headquarters = extracted.headquarters

        if extracted.main_text:
            conn.execute(
                """
                INSERT INTO evidence (
                    company_id, source_url, source_type, evidence_category,
                    extracted_text, fact_type, extracted_at
                ) VALUES (?, ?, 'official_website', ?, ?, 'FACT', ?)
                """,
                (company_id, page.url, page.page_category, extracted.main_text[:1200], now),
            )

        emails, phones = extract_emails_and_phones(page.html, page.url)
        for em in emails:
            if em.email not in all_emails:
                all_emails[em.email] = em
        for ph in phones:
            if ph.phone not in all_phones:
                all_phones[ph.phone] = ph

        leaders = extract_leadership(page.html, page.url, page.page_category)
        for ld in leaders:
            key = (ld.person_name.lower(), ld.job_title.lower())
            if key not in all_leaders:
                all_leaders[key] = ld

    # Persist contacts without duplicates
    existing_emails = {
        r["email"].lower()
        for r in conn.execute("SELECT email FROM contacts WHERE company_id = ? AND email IS NOT NULL", (company_id,)).fetchall()
    }
    existing_leaders = {
        (r["person_name"] or "").lower()
        for r in conn.execute("SELECT person_name FROM contacts WHERE company_id = ? AND person_name IS NOT NULL", (company_id,)).fetchall()
    }

    for em in all_emails.values():
        if em.email.lower() not in existing_emails:
            conn.execute(
                """
                INSERT INTO contacts (
                    company_id, email, email_source_url, email_status, source_url, date_found
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (company_id, em.email, em.source_url, em.status, em.source_url, now),
            )

    for ph in all_phones.values():
        conn.execute(
            """
            INSERT INTO contacts (
                company_id, phone, phone_source_url, email_status, source_url, date_found
            ) VALUES (?, ?, ?, 'UNKNOWN', ?, ?)
            """,
            (company_id, ph.phone, ph.source_url, ph.source_url, now),
        )

    for ld in all_leaders.values():
        if ld.person_name.lower() not in existing_leaders:
            conn.execute(
                """
                INSERT INTO contacts (
                    company_id, person_name, job_title, email_status, source_url, date_found
                ) VALUES (?, ?, ?, 'UNKNOWN', ?, ?)
                """,
                (company_id, ld.person_name, ld.job_title, ld.source_url, now),
            )

    final_description = descriptions[0] if descriptions else company_row["description"]
    conn.execute(
        """
        UPDATE companies
        SET description = COALESCE(?, description),
            services = ?,
            products = ?,
            technologies = ?,
            headquarters = COALESCE(?, headquarters),
            research_status = 'RESEARCHED',
            updated_at = ?
        WHERE id = ?
        """,
        (
            final_description,
            json.dumps(services_set) if services_set else None,
            json.dumps(products_set) if products_set else None,
            json.dumps(tech_set) if tech_set else None,
            headquarters,
            now,
            company_id,
        ),
    )

    conn.execute(
        """
        INSERT INTO source_usage_logs (
            source_name, action, query_or_url, status, records_returned, error_message, logged_at
        ) VALUES ('official_website', 'crawl', ?, 'OK', ?, ?, ?)
        """,
        (website_url, len(pages), "; ".join(errors) if errors else None, now),
    )
    conn.commit()

    return {
        "company_id": company_id,
        "company_name": company_name,
        "domain": domain,
        "pages_crawled": len(pages),
        "crawled_urls": [p.url for p in pages],
        "emails_found": [{"email": e.email, "source_url": e.source_url} for e in all_emails.values()],
        "phones_found": [{"phone": p.phone, "source_url": p.source_url} for p in all_phones.values()],
        "leaders_found": [
            {"name": l.person_name, "title": l.job_title, "source_url": l.source_url}
            for l in all_leaders.values()
        ],
        "services": services_set,
        "technologies": tech_set,
        "research_status": "RESEARCHED",
        "errors": errors,
    }


def run_phase3_research(db_path: Path | None = None) -> list[dict[str, Any]]:
    settings = get_settings()
    resolved_db = init_db(db_path or settings.database_path)
    crawler = WebsiteCrawler(
        max_pages=settings.max_pages_per_company,
        timeout_seconds=settings.http_timeout_seconds,
        crawl_delay_seconds=settings.crawl_delay_seconds,
    )
    summaries: list[dict[str, Any]] = []
    with get_connection(resolved_db) as conn:
        rows = conn.execute("SELECT * FROM companies ORDER BY id ASC").fetchall()
        for row in rows:
            summaries.append(research_single_company(conn, row, crawler))
    return summaries


def main() -> None:
    results = run_phase3_research()
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
