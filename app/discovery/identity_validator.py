from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlparse
from urllib.robotparser import RobotFileParser

import httpx
import trafilatura
from bs4 import BeautifulSoup

from app.config import get_settings
from app.database import get_connection, utc_now
from app.discovery.deduplicator import normalize_company_name, normalize_domain

GENERIC_EXACT_NAMES: frozenset[str] = frozenset(
    {
        "home",
        "homepage",
        "welcome",
        "index",
        "about",
        "about us",
        "contact",
        "contact us",
        "contact information",
        "company",
        "company information",
        "software company",
        "official website",
        "services",
        "products",
        "solutions",
        "login",
        "sign in",
        "page not found",
        "404",
        "logo",
    }
)

SEO_PHRASE_RE = re.compile(
    r"\b("
    r"software development company|offshore software development|"
    r"mobile app development company|web development company|"
    r"it consulting company|saas development company|"
    r"best\s+\w+\s+company|top\s+\d+|"
    r"leading\s+\w+\s+provider|contact information"
    r")\b",
    re.IGNORECASE,
)

LEGAL_ENTITY_RE = re.compile(
    r"([A-Z][A-Za-z0-9&.,'\-\s]{2,70}?\b(?:Private Limited|Pvt\.?\s*Ltd\.?|Limited|Ltd\.?|Inc\.?|Incorporated|LLC|LLP|Corp\.?|Corporation))\b"
)

COPYRIGHT_RE = re.compile(
    r"(?:©|&copy;|copyright)\s*(?:\d{4}(?:\s*[-–]\s*\d{4})?\s*)?([A-Z][A-Za-z0-9&.,'\-\s]{2,70}?)(?:\s*(?:\.|All [Rr]ights [Rr]eserved|\||$))",
    re.IGNORECASE,
)

EMPLOYEE_COUNT_RE = re.compile(
    r"(?:"
    r"\b(\d{1,3}(?:,\d{3})*)\s*\+?\s*(?:employees|team members|professionals|engineers|specialists|staff worldwide|associates)\b"
    r"|"
    r"\b(?:team of|workforce of|over|more than)\s+(\d{1,3}(?:,\d{3})*)\s*\+?\s*(?:employees|people|engineers|professionals|team members)\b"
    r")",
    re.IGNORECASE,
)

ABOUT_LINK_RE = re.compile(r"/(about|about-us|company|who-we-are|corporate|overview)\b", re.IGNORECASE)


def is_generic_or_seo_name(candidate: str | None) -> bool:
    if not candidate:
        return True
    cleaned = re.sub(r"\s+", " ", candidate).strip(" \t\r\n-|–—:")
    if len(cleaned) < 2 or len(cleaned) > 90:
        return True
    lower = cleaned.lower()
    if lower in GENERIC_EXACT_NAMES:
        return True
    if SEO_PHRASE_RE.search(cleaned):
        return True
    if lower.startswith(("welcome to ", "about ", "contact ")):
        return True
    return False


def extract_explicit_employee_count(text: str | None) -> tuple[int | None, str | None]:
    """Return explicit employee count only when reliably stated in text; never infer."""
    if not text:
        return None, None
    for match in EMPLOYEE_COUNT_RE.finditer(text):
        raw_num = match.group(1) or match.group(2)
        if not raw_num:
            continue
        try:
            count = int(raw_num.replace(",", ""))
        except ValueError:
            continue
        if 1 <= count <= 2_000_000:
            excerpt = text[max(0, match.start() - 30) : min(len(text), match.end() + 30)].strip()
            return count, excerpt
    return None, None


@dataclass
class IdentityCandidate:
    name: str
    source_kind: str
    source_url: str
    confidence: int  # higher = stronger


@dataclass
class IdentityValidationResult:
    company_id: int
    before_name: str
    after_name: str
    official_domain: str
    identity_status: str  # VERIFIED | REVIEW | REJECTED
    employee_count: int | None
    employee_count_status: str
    identity_source_url: str | None
    original_discovery_title: str | None
    notes: str
    evidence_items: list[dict[str, str]] = field(default_factory=list)


def _extract_jsonld_names(soup: BeautifulSoup, page_url: str) -> list[IdentityCandidate]:
    results: list[IdentityCandidate] = []
    target_types = {"organization", "corporation", "localbusiness", "website", "softwareapplication"}

    def walk(node: Any) -> None:
        if isinstance(node, list):
            for item in node:
                walk(item)
            return
        if not isinstance(node, dict):
            return
        raw_type = node.get("@type")
        types = raw_type if isinstance(raw_type, list) else [raw_type]
        type_set = {str(t).lower() for t in types if t}
        if type_set & target_types:
            for key, weight in (("legalName", 95), ("name", 85)):
                val = node.get(key)
                if isinstance(val, str) and not is_generic_or_seo_name(val):
                    results.append(
                        IdentityCandidate(
                            name=val.strip(),
                            source_kind=f"jsonld_{key}",
                            source_url=page_url,
                            confidence=weight,
                        )
                    )
        if "@graph" in node:
            walk(node["@graph"])
        if "publisher" in node:
            walk(node["publisher"])

    for script in soup.find_all("script", attrs={"type": re.compile(r"application/ld\+json", re.I)}):
        raw = script.string or script.get_text()
        if not raw:
            continue
        try:
            data = json.loads(raw)
            walk(data)
        except Exception:
            continue
    return results


def _extract_meta_names(soup: BeautifulSoup, page_url: str) -> list[IdentityCandidate]:
    results: list[IdentityCandidate] = []
    selectors = [
        (("meta", {"property": "og:site_name"}), "og_site_name", 80),
        (("meta", {"name": "application-name"}), "application_name", 75),
        (("meta", {"name": "author"}), "meta_author", 65),
    ]
    for (tag, attrs), kind, weight in selectors:
        el = soup.find(tag, attrs=attrs)
        val = (el.get("content") or "").strip() if el else ""
        if val and not is_generic_or_seo_name(val):
            results.append(IdentityCandidate(name=val, source_kind=kind, source_url=page_url, confidence=weight))
    return results


def _extract_footer_names(soup: BeautifulSoup, page_url: str) -> list[IdentityCandidate]:
    results: list[IdentityCandidate] = []
    footer = soup.find("footer")
    footer_text = footer.get_text(" ", strip=True) if footer else ""
    if not footer_text:
        full_text = soup.get_text(" ", strip=True)
        footer_text = full_text[-2000:] if len(full_text) > 2000 else full_text

    for m in LEGAL_ENTITY_RE.finditer(footer_text):
        cand = re.sub(r"\s+", " ", m.group(1)).strip(" ,.-|")
        if not is_generic_or_seo_name(cand):
            results.append(
                IdentityCandidate(name=cand, source_kind="footer_legal_entity", source_url=page_url, confidence=90)
            )

    for m in COPYRIGHT_RE.finditer(footer_text):
        cand = re.sub(r"\s+", " ", m.group(1)).strip(" ,.-|")
        cand = re.sub(r"\bAll Rights Reserved\b.*$", "", cand, flags=re.IGNORECASE).strip(" ,.-|")
        if not is_generic_or_seo_name(cand):
            results.append(
                IdentityCandidate(name=cand, source_kind="footer_copyright", source_url=page_url, confidence=78)
            )
    return results


def extract_identity_from_html(html: str, page_url: str) -> tuple[list[IdentityCandidate], str]:
    soup = BeautifulSoup(html, "lxml")
    candidates: list[IdentityCandidate] = []
    candidates.extend(_extract_jsonld_names(soup, page_url))
    candidates.extend(_extract_meta_names(soup, page_url))
    candidates.extend(_extract_footer_names(soup, page_url))

    extracted_text = trafilatura.extract(html, include_comments=False, include_tables=False) or ""
    if not extracted_text:
        extracted_text = soup.get_text(" ", strip=True)[:4000]

    for m in LEGAL_ENTITY_RE.finditer(extracted_text[:2500]):
        cand = re.sub(r"\s+", " ", m.group(1)).strip(" ,.-|")
        if not is_generic_or_seo_name(cand):
            candidates.append(
                IdentityCandidate(name=cand, source_kind="body_legal_entity", source_url=page_url, confidence=70)
            )

    return candidates, extracted_text


def _find_about_urls(html: str, base_url: str, domain: str) -> list[str]:
    soup = BeautifulSoup(html, "lxml")
    urls: list[str] = []
    seen: set[str] = set()

    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        full = urljoin(base_url, href)
        parsed = urlparse(full)
        host = (parsed.hostname or "").lower().removeprefix("www.")
        if host != domain and not host.endswith(f".{domain}"):
            continue
        if ABOUT_LINK_RE.search(parsed.path or "") or "about" in (a.get_text(" ", strip=True).lower()):
            clean = f"{parsed.scheme}://{parsed.netloc}{parsed.path}"
            if clean not in seen and clean.rstrip("/") != base_url.rstrip("/"):
                seen.add(clean)
                urls.append(clean)

    for fallback_path in ("/about", "/about-us", "/company"):
        candidate = urljoin(base_url, fallback_path)
        if candidate not in seen:
            seen.add(candidate)
            urls.append(candidate)

    return urls[:4]


def _can_fetch(url: str, user_agent: str = "NexusAIBot") -> bool:
    parsed = urlparse(url)
    robots_url = f"{parsed.scheme}://{parsed.netloc}/robots.txt"
    rp = RobotFileParser()
    try:
        with httpx.Client(timeout=5.0, follow_redirects=True) as client:
            resp = client.get(robots_url, headers={"User-Agent": user_agent})
            if resp.status_code == 200:
                rp.parse(resp.text.splitlines())
                return rp.can_fetch(user_agent, url)
    except Exception:
        return True
    return True


def _fetch_html(url: str, timeout: float) -> tuple[str | None, str, str | None]:
    if not _can_fetch(url):
        return None, url, "Blocked by robots.txt"
    headers = {
        "User-Agent": "Mozilla/5.0 (compatible; NexusAIBot/1.0; +https://localhost)",
        "Accept": "text/html,application/xhtml+xml",
    }
    try:
        with httpx.Client(timeout=timeout, follow_redirects=True, verify=True) as client:
            resp = client.get(url, headers=headers)
            final_url = str(resp.url)
            ctype = (resp.headers.get("content-type") or "").lower()
            if resp.status_code >= 400:
                return None, final_url, f"HTTP {resp.status_code}"
            if "html" not in ctype and "xml" not in ctype:
                return None, final_url, f"Non-HTML content-type: {ctype}"
            return resp.text, final_url, None
    except Exception as exc:
        return None, url, str(exc)


def ensure_identity_columns(conn: Any) -> None:
    cols = {row["name"] for row in conn.execute("PRAGMA table_info(companies)").fetchall()}
    migrations = {
        "identity_status": "ALTER TABLE companies ADD COLUMN identity_status TEXT NOT NULL DEFAULT 'REVIEW'",
        "identity_source_url": "ALTER TABLE companies ADD COLUMN identity_source_url TEXT",
        "identity_notes": "ALTER TABLE companies ADD COLUMN identity_notes TEXT",
        "original_discovery_title": "ALTER TABLE companies ADD COLUMN original_discovery_title TEXT",
    }
    for col_name, ddl in migrations.items():
        if col_name not in cols:
            conn.execute(ddl)
    conn.commit()


def validate_company_identity(
    conn: Any,
    company_row: Any,
    *,
    timeout_seconds: float = 15.0,
) -> IdentityValidationResult:
    company_id = int(company_row["id"])
    before_name = company_row["company_name"]
    domain = company_row["official_domain"]
    website_url = company_row["website_url"] or f"https://{domain}/"

    dr_row = conn.execute(
        "SELECT result_title, result_url FROM discovery_results WHERE company_id = ? ORDER BY id ASC LIMIT 1",
        (company_id,),
    ).fetchone()
    original_title = dr_row["result_title"] if dr_row else before_name

    candidates: list[IdentityCandidate] = []
    evidence_items: list[dict[str, str]] = []
    combined_text_parts: list[str] = []
    fetch_notes: list[str] = []

    home_html, home_final_url, home_err = _fetch_html(website_url, timeout_seconds)
    if home_html:
        final_domain = normalize_domain(home_final_url)
        if final_domain and final_domain != domain and not final_domain.endswith(f".{domain}"):
            fetch_notes.append(f"Homepage redirected from {domain} to {final_domain}")
        home_cands, home_text = extract_identity_from_html(home_html, home_final_url)
        candidates.extend(home_cands)
        if home_text:
            combined_text_parts.append(home_text)
            evidence_items.append(
                {
                    "source_url": home_final_url,
                    "source_type": "company_homepage",
                    "category": "identity",
                    "text": home_text[:600],
                }
            )

        about_urls = _find_about_urls(home_html, home_final_url, domain)
        for about_url in about_urls:
            about_html, about_final_url, about_err = _fetch_html(about_url, timeout_seconds)
            if about_html:
                about_cands, about_text = extract_identity_from_html(about_html, about_final_url)
                candidates.extend(about_cands)
                if about_text:
                    combined_text_parts.append(about_text)
                    evidence_items.append(
                        {
                            "source_url": about_final_url,
                            "source_type": "company_about_page",
                            "category": "identity",
                            "text": about_text[:600],
                        }
                    )
                break
            elif about_err:
                fetch_notes.append(f"About {about_url}: {about_err}")
    else:
        fetch_notes.append(f"Homepage {website_url}: {home_err}")

    # Pick highest-confidence non-generic candidate
    valid_candidates = [c for c in candidates if not is_generic_or_seo_name(c.name)]
    valid_candidates.sort(key=lambda c: c.confidence, reverse=True)

    if valid_candidates:
        best = valid_candidates[0]
        after_name = best.name
        identity_source_url = best.source_url
        evidence_items.append(
            {
                "source_url": best.source_url,
                "source_type": best.source_kind,
                "category": "identity_name",
                "text": f"Identified company name '{best.name}' via {best.source_kind}",
            }
        )
    else:
        after_name = before_name
        identity_source_url = home_final_url if home_html else None

    emp_count, emp_excerpt = extract_explicit_employee_count("\n".join(combined_text_parts))
    if emp_count is not None:
        emp_status = "EXPLICIT"
        evidence_items.append(
            {
                "source_url": identity_source_url or website_url,
                "source_type": "company_website",
                "category": "employee_count",
                "text": f"Explicit employee count {emp_count}: {emp_excerpt}",
            }
        )
    else:
        emp_status = "UNKNOWN"

    # Determine identity_status
    if not home_html:
        identity_status = "REVIEW"
        notes = "; ".join(fetch_notes) or "Homepage unreachable"
    elif emp_count is not None and (emp_count < 15 or emp_count > 1000):
        identity_status = "REJECTED"
        notes = f"Explicit employee count ({emp_count}) is outside 15-1000 target range."
    elif valid_candidates:
        identity_status = "VERIFIED"
        notes = f"Verified via {valid_candidates[0].source_kind}. Employee count: {emp_status}."
    else:
        identity_status = "REVIEW"
        notes = "No reliable non-generic company name found in metadata, footer, or About page."

    now = utc_now()
    new_normalized = normalize_company_name(after_name) or normalize_company_name(before_name)
    # Only update normalized_name if it won't collide with another company in the same country
    conflict = conn.execute(
        "SELECT id FROM companies WHERE normalized_name = ? AND country = ? AND id != ?",
        (new_normalized, company_row["country"], company_id),
    ).fetchone()
    final_normalized = company_row["normalized_name"] if conflict else new_normalized

    conn.execute(
        """
        UPDATE companies
        SET company_name = ?,
            normalized_name = ?,
            employee_count = ?,
            employee_count_status = ?,
            employee_count_source_url = ?,
            identity_status = ?,
            identity_source_url = ?,
            identity_notes = ?,
            original_discovery_title = COALESCE(original_discovery_title, ?),
            updated_at = ?
        WHERE id = ?
        """,
        (
            after_name,
            final_normalized,
            emp_count,
            emp_status,
            (identity_source_url or website_url) if emp_count is not None else None,
            identity_status,
            identity_source_url,
            notes,
            original_title,
            now,
            company_id,
        ),
    )

    for ev in evidence_items:
        conn.execute(
            """
            INSERT INTO evidence (
                company_id, source_url, source_type, evidence_category,
                extracted_text, fact_type, extracted_at
            ) VALUES (?, ?, ?, ?, ?, 'FACT', ?)
            """,
            (company_id, ev["source_url"], ev["source_type"], ev["category"], ev["text"], now),
        )
    conn.commit()

    return IdentityValidationResult(
        company_id=company_id,
        before_name=before_name,
        after_name=after_name,
        official_domain=domain,
        identity_status=identity_status,
        employee_count=emp_count,
        employee_count_status=emp_status,
        identity_source_url=identity_source_url,
        original_discovery_title=original_title,
        notes=notes,
        evidence_items=evidence_items,
    )


def validate_all_discovered_companies(db_path: Path | None = None) -> list[IdentityValidationResult]:
    settings = get_settings()
    resolved_db = db_path or settings.database_path
    results: list[IdentityValidationResult] = []
    with get_connection(resolved_db) as conn:
        ensure_identity_columns(conn)
        rows = conn.execute("SELECT * FROM companies ORDER BY id ASC").fetchall()
        for row in rows:
            results.append(validate_company_identity(conn, row, timeout_seconds=settings.http_timeout_seconds))
    return results


def main() -> None:
    results = validate_all_discovered_companies()
    report = [
        {
            "id": r.company_id,
            "domain": r.official_domain,
            "before_name": r.before_name,
            "after_name": r.after_name,
            "original_discovery_title": r.original_discovery_title,
            "identity_status": r.identity_status,
            "employee_count": r.employee_count,
            "employee_count_status": r.employee_count_status,
            "identity_source_url": r.identity_source_url,
            "notes": r.notes,
        }
        for r in results
    ]
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
