from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urljoin, urlparse

import trafilatura
from bs4 import BeautifulSoup

from app.database import utc_now
from app.research.crawler import CrawledPage, WebsiteCrawler
from app.sources.greenhouse import (
    DiscoveredBoard,
    ExtractedJobPosting,
    discover_greenhouse_boards,
    fetch_greenhouse_jobs,
)
from app.sources.lever import discover_lever_boards, fetch_lever_jobs

SIGNAL_PATHS = ("/careers", "/jobs", "/news", "/blog", "/press", "/announcements", "/about")

GENERIC_MARKETING_RE = re.compile(
    r"\b(we are innovative|world-class|cutting-edge|best-in-class|industry-leading|next-generation solutions)\b",
    re.IGNORECASE,
)

PUB_DATE_RE = re.compile(
    r"\b(\d{4}-\d{2}-\d{2}|(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s+\d{1,2},\s+\d{4})\b",
    re.IGNORECASE,
)


@dataclass
class SignalRule:
    category: str
    pattern: re.Pattern[str]
    related_services: list[str]
    classification: str  # FACT or INFERENCE
    confidence: str
    summary_template: str


SIGNAL_RULES: list[SignalRule] = [
    SignalRule(
        category="Cloud Migration / Infrastructure Modernization",
        pattern=re.compile(r"\b(cloud migration|migrating to (?:aws|azure|gcp|cloud)|kubernetes|terraform|infrastructure modernization|cloud-native)\b", re.I),
        related_services=["Cloud Application Development", "IT Consulting"],
        classification="FACT",
        confidence="MEDIUM",
        summary_template="Publicly references cloud infrastructure or migration technology",
    ),
    SignalRule(
        category="AI, Data, Analytics, or Automation Initiative",
        pattern=re.compile(r"\b(launched .{0,30}ai|generative ai|machine learning platform|data warehouse|snowflake|databricks|business intelligence|workflow automation)\b", re.I),
        related_services=["Business Analytics", "Custom Software Development", "SaaS Development"],
        classification="FACT",
        confidence="MEDIUM",
        summary_template="Publicly documents AI, analytics, or automation capabilities/initiatives",
    ),
    SignalRule(
        category="Cybersecurity and Compliance Initiative",
        pattern=re.compile(r"\b(soc\s*2|iso\s*27001|gdpr|hipaa|penetration testing|zero trust|cybersecurity|security compliance)\b", re.I),
        related_services=["Cybersecurity", "IT Consulting"],
        classification="FACT",
        confidence="HIGH",
        summary_template="Publicly documents security or compliance standards/initiatives",
    ),
    SignalRule(
        category="New Product or SaaS Launch",
        pattern=re.compile(r"\b(announces? launch|new product|launched our|introducing .{2,40}platform|version \d+\.\d+|saas platform)\b", re.I),
        related_services=["SaaS Development", "Custom Software Development", "SEO"],
        classification="FACT",
        confidence="MEDIUM",
        summary_template="Publicly announces or describes a software/SaaS product release",
    ),
    SignalRule(
        category="Mobile Application Development",
        pattern=re.compile(r"\b(ios app|android app|mobile application|react native|flutter|app store|google play)\b", re.I),
        related_services=["Mobile Application Development", "Custom Software Development"],
        classification="FACT",
        confidence="MEDIUM",
        summary_template="Publicly references mobile application development or mobile apps",
    ),
    SignalRule(
        category="Geographic or Operational Expansion",
        pattern=re.compile(r"\b(new office|expanding into|expanded operations|opened .{0,25}office|global expansion)\b", re.I),
        related_services=["Business Consulting", "IT Consulting", "Cloud Application Development"],
        classification="FACT",
        confidence="MEDIUM",
        summary_template="Publicly documents geographic or operational expansion",
    ),
    SignalRule(
        category="Digital Transformation / Modernization",
        pattern=re.compile(r"\b(digital transformation|legacy modernization|erp implementation|e-commerce modernization)\b", re.I),
        related_services=["Business Consulting", "Custom Software Development", "IT Consulting"],
        classification="FACT",
        confidence="MEDIUM",
        summary_template="Publicly documents digital transformation or modernization activity",
    ),
]


@dataclass
class DetectedSignal:
    company_id: int
    signal_category: str
    summary: str
    evidence_excerpt: str
    source_url: str
    source_title: str
    publication_date: str | None
    related_services: list[str]
    evidence_id: int
    classification: str  # FACT | INFERENCE | UNKNOWN
    confidence: str
    explanation: str


def _extract_publication_date(html: str, text: str) -> str | None:
    soup = BeautifulSoup(html or "", "lxml")
    for meta_attr in (
        {"property": "article:published_time"},
        {"name": "pubdate"},
        {"name": "publish_date"},
        {"name": "date"},
    ):
        tag = soup.find("meta", attrs=meta_attr)
        if tag and tag.get("content"):
            return tag["content"].strip()[:32]
    time_tag = soup.find("time")
    if time_tag:
        dt = time_tag.get("datetime") or time_tag.get_text(" ", strip=True)
        if dt:
            return dt.strip()[:32]
    m = PUB_DATE_RE.search((text or "")[:800])
    return m.group(1) if m else None


def _extract_excerpt(text: str, start: int, end: int, radius: int = 120) -> str:
    lo = max(0, start - radius)
    hi = min(len(text), end + radius)
    excerpt = re.sub(r"\s+", " ", text[lo:hi]).strip()
    return excerpt[:360]


def _classify_job_services(title: str, desc: str) -> tuple[str, list[str]]:
    combined = f"{title} {desc}".lower()
    if any(k in combined for k in ("security", "cyber", "soc 2", "infosec")):
        return "Hiring for Security Team", ["Cybersecurity", "IT Consulting"]
    if any(k in combined for k in ("cloud", "devops", "sre", "kubernetes", "aws", "azure")):
        return "Hiring for Cloud / DevOps Team", ["Cloud Application Development", "IT Consulting"]
    if any(k in combined for k in ("data", "analytics", "ml", "machine learning", "bi ", "snowflake")):
        return "Hiring for Data / Analytics Team", ["Business Analytics", "Custom Software Development"]
    if any(k in combined for k in ("mobile", "android", "ios", "flutter", "react native")):
        return "Hiring for Mobile Engineering Team", ["Mobile Application Development"]
    if any(k in combined for k in ("software", "developer", "engineer", "full stack", "backend", "frontend")):
        return "Hiring for Software Engineering Team", ["Custom Software Development", "SaaS Development"]
    return "General Technical / Operations Hiring", ["IT Consulting"]


def detect_signals_from_text(
    *,
    company_id: int,
    text: str,
    source_url: str,
    source_title: str,
    publication_date: str | None,
    evidence_id: int,
) -> list[DetectedSignal]:
    if not text:
        return []
    signals: list[DetectedSignal] = []
    seen_cats: set[str] = set()

    for rule in SIGNAL_RULES:
        m = rule.pattern.search(text)
        if not m:
            continue
        excerpt = _extract_excerpt(text, m.start(), m.end())
        if GENERIC_MARKETING_RE.search(excerpt) and len(excerpt) < 90:
            continue
        if rule.category in seen_cats:
            continue
        seen_cats.add(rule.category)
        signals.append(
            DetectedSignal(
                company_id=company_id,
                signal_category=rule.category,
                summary=rule.summary_template,
                evidence_excerpt=excerpt,
                source_url=source_url,
                source_title=source_title,
                publication_date=publication_date,
                related_services=rule.related_services,
                evidence_id=evidence_id,
                classification=rule.classification,
                confidence=rule.confidence,
                explanation=f"Matched explicit phrase '{m.group(0)}' on {source_url}.",
            )
        )
    return signals


def collect_company_signals(
    conn: Any,
    company_row: Any,
    crawler: WebsiteCrawler,
    *,
    timeout_seconds: float = 15.0,
) -> dict[str, Any]:
    company_id = int(company_row["id"])
    domain = company_row["official_domain"]
    website_url = company_row["website_url"] or f"https://{domain}/"
    now = utc_now()

    crawled_pages: list[CrawledPage] = []
    crawl_errors: list[str] = []

    # Crawl signal-relevant pages politely (homepage + careers/jobs/news/blog/press/announcements/about)
    home_page, home_err = crawler._fetch(website_url)
    if home_page:
        crawled_pages.append(home_page)
        discovered_links = crawler._discover_priority_links(home_page.html, home_page.url, domain)
        candidate_urls = [
            url
            for url, cat, _score in discovered_links
            if cat in ("careers", "jobs", "news", "blog", "press", "announcements", "about", "about-us", "company")
        ]
        for path in SIGNAL_PATHS:
            u = urljoin(home_page.url, path)
            if u not in candidate_urls:
                candidate_urls.append(u)

        visited = {home_page.url.rstrip("/")}
        for url in candidate_urls:
            if len(crawled_pages) >= crawler.max_pages:
                break
            if url.rstrip("/") in visited:
                continue
            visited.add(url.rstrip("/"))
            page, err = crawler._fetch(url)
            if page:
                crawled_pages.append(page)
            elif err and "404" not in err:
                crawl_errors.append(f"{url}: {err}")
    elif home_err:
        crawl_errors.append(f"{website_url}: {home_err}")

    # 1. Discover Greenhouse & Lever boards from crawled HTML
    boards: dict[tuple[str, str], DiscoveredBoard] = {}
    for page in crawled_pages:
        for b in discover_greenhouse_boards(page.html, page.url) + discover_lever_boards(page.html, page.url):
            boards[(b.ats_provider, b.board_token.lower())] = b

    postings_added = 0
    board_errors: list[str] = []
    if not boards:
        conn.execute(
            """
            INSERT OR IGNORE INTO career_boards (
                company_id, ats_provider, board_token, board_url,
                discovery_method, source_url, status, checked_at
            ) VALUES (?, 'NONE', NULL, NULL, 'website_careers_scan', ?, 'NOT_FOUND', ?)
            """,
            (company_id, website_url, now),
        )
    else:
        for b in boards.values():
            if b.ats_provider == "greenhouse":
                jobs, err = fetch_greenhouse_jobs(b.board_token, timeout_seconds=timeout_seconds)
            else:
                jobs, err = fetch_lever_jobs(b.board_token, timeout_seconds=timeout_seconds)

            status = "DISCOVERED" if not err else "ERROR"
            if err:
                board_errors.append(err)
            conn.execute(
                """
                INSERT INTO career_boards (
                    company_id, ats_provider, board_token, board_url,
                    discovery_method, source_url, status, error_message, checked_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(company_id, ats_provider, board_token) DO UPDATE SET
                    status = excluded.status,
                    error_message = excluded.error_message,
                    checked_at = excluded.checked_at
                """,
                (company_id, b.ats_provider, b.board_token, b.board_url, b.discovery_method, b.source_url, status, err, now),
            )
            conn.execute(
                """
                INSERT INTO source_usage_logs (
                    source_name, action, query_or_url, status, records_returned, error_message, logged_at
                ) VALUES (?, 'fetch_jobs', ?, ?, ?, ?, ?)
                """,
                (b.ats_provider, b.board_url, "ERROR" if err else "OK", len(jobs), err, now),
            )

            for job in jobs:
                cur = conn.execute(
                    """
                    INSERT OR IGNORE INTO job_postings (
                        company_id, ats_provider, external_job_id, job_title,
                        department, location, employment_type, description,
                        skills_json, seniority, job_url, source_board_url,
                        posted_at, retrieved_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        company_id,
                        job.ats_provider,
                        job.external_job_id,
                        job.job_title,
                        job.department,
                        job.location,
                        job.employment_type,
                        job.description,
                        json.dumps(job.skills),
                        job.seniority,
                        job.job_url,
                        job.source_board_url,
                        job.posted_at,
                        now,
                    ),
                )
                if cur.rowcount > 0:
                    postings_added += 1

    # 2. Extract FACT and INFERENCE signals from stored job postings
    job_rows = conn.execute(
        "SELECT * FROM job_postings WHERE company_id = ?",
        (company_id,),
    ).fetchall()

    signals_created: list[DetectedSignal] = []
    role_bucket_counts: dict[str, list[tuple[int, str, list[str]]]] = {}

    for j in job_rows:
        ev_text = f"Job posting ({j['ats_provider']}): {j['job_title']} | Dept: {j['department'] or 'N/A'} | Location: {j['location'] or 'N/A'}"
        ev_cur = conn.execute(
            """
            INSERT INTO evidence (
                company_id, source_url, source_type, evidence_category,
                extracted_text, fact_type, extracted_at
            ) VALUES (?, ?, ?, 'job_posting', ?, 'FACT', ?)
            """,
            (company_id, j["job_url"], j["ats_provider"], ev_text, now),
        )
        ev_id = int(ev_cur.lastrowid)
        cat, rel_services = _classify_job_services(j["job_title"], j["description"] or "")
        role_bucket_counts.setdefault(cat, []).append((ev_id, j["job_url"], rel_services))

        signals_created.append(
            DetectedSignal(
                company_id=company_id,
                signal_category=cat,
                summary=f"Advertised role: {j['job_title']}",
                evidence_excerpt=ev_text,
                source_url=j["job_url"],
                source_title=f"{j['ats_provider'].title()} Job Posting",
                publication_date=j["posted_at"],
                related_services=rel_services,
                evidence_id=ev_id,
                classification="FACT",
                confidence="HIGH",
                explanation="Public job posting confirms the role was advertised; not proof of outsourcing intent.",
            )
        )

    for cat, items in role_bucket_counts.items():
        if len(items) >= 2:
            ev_id, first_url, rel_services = items[0]
            signals_created.append(
                DetectedSignal(
                    company_id=company_id,
                    signal_category=f"{cat} (Hiring Pattern)",
                    summary=f"Multiple open roles ({len(items)}) in {cat}",
                    evidence_excerpt=f"{len(items)} active postings including {first_url}",
                    source_url=first_url,
                    source_title="Aggregated Job Postings",
                    publication_date=None,
                    related_services=rel_services,
                    evidence_id=ev_id,
                    classification="INFERENCE",
                    confidence="MEDIUM",
                    explanation=f"Multiple ({len(items)}) openings suggest internal investment in this area; does not prove external vendor need.",
                )
            )

    # 3. Extract FACT signals from crawled news/press/blog/careers/about pages
    for page in crawled_pages:
        soup = BeautifulSoup(page.html, "lxml")
        title = (soup.title.string or "").strip()[:160] if soup.title and soup.title.string else page.url
        main_text = trafilatura.extract(page.html, include_comments=False, include_tables=False) or ""
        if not main_text:
            main_text = soup.get_text(" ", strip=True)
        main_text = re.sub(r"\s+", " ", main_text).strip()
        if not main_text:
            continue

        pub_date = _extract_publication_date(page.html, main_text)
        ev_cur = conn.execute(
            """
            INSERT INTO evidence (
                company_id, source_url, source_type, evidence_category,
                extracted_text, fact_type, extracted_at
            ) VALUES (?, ?, 'official_website_signals', ?, ?, 'FACT', ?)
            """,
            (company_id, page.url, page.page_category, main_text[:1200], now),
        )
        ev_id = int(ev_cur.lastrowid)
        signals_created.extend(
            detect_signals_from_text(
                company_id=company_id,
                text=main_text[:5000],
                source_url=page.url,
                source_title=title,
                publication_date=pub_date,
                evidence_id=ev_id,
            )
        )

    # 4. Persist signals deduplicated
    saved_count = 0
    for sig in signals_created:
        cur = conn.execute(
            """
            INSERT OR IGNORE INTO business_signals (
                company_id, signal_category, signal_strength, summary, explanation,
                evidence_ids, evidence_id, evidence_excerpt, source_url, source_title,
                publication_date, related_services, classification, confidence, detected_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                sig.company_id,
                sig.signal_category,
                sig.confidence,
                sig.summary,
                sig.explanation,
                json.dumps([sig.evidence_id]),
                sig.evidence_id,
                sig.evidence_excerpt,
                sig.source_url,
                sig.source_title,
                sig.publication_date,
                json.dumps(sig.related_services),
                sig.classification,
                sig.confidence,
                now,
            ),
        )
        if cur.rowcount > 0:
            saved_count += 1

    conn.commit()
    return {
        "company_id": company_id,
        "pages_crawled": len(crawled_pages),
        "boards_discovered": len(boards),
        "postings_added": postings_added,
        "signals_added": saved_count,
        "errors": crawl_errors + board_errors,
    }
