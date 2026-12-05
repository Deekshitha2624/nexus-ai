from __future__ import annotations

import re
from dataclasses import dataclass

from bs4 import BeautifulSoup

EMAIL_RE = re.compile(r"\b[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}\b")
PHONE_RE = re.compile(r"(?:\+?\d[\d\s\-().]{6,18}\d)")

EMAIL_BLOCKLIST_DOMAINS = (
    "example.com",
    "sentry.io",
    "wixpress.com",
    "schema.org",
    "w3.org",
)
EMAIL_BLOCKLIST_EXT = (".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".css", ".js")

PRIORITY_EMAIL_PREFIXES = ("info@", "sales@", "contact@", "business@", "partnerships@", "support@")

LEADERSHIP_TITLE_RE = re.compile(
    r"\b("
    r"Founder|Co-Founder|CEO|Chief Executive Officer|CTO|Chief Technology Officer|"
    r"CIO|Chief Information Officer|COO|Chief Operating Officer|"
    r"VP\s+of\s+Engineering|VP\s+Engineering|Vice President|"
    r"Head\s+of\s+Technology|Head\s+of\s+Engineering|Head\s+of\s+Operations|"
    r"Head\s+of\s+Data|IT\s+Director|Managing\s+Director|Director"
    r")\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class ExtractedEmail:
    email: str
    source_url: str
    status: str = "PUBLICLY_LISTED"
    priority_rank: int = 1


@dataclass(frozen=True)
class ExtractedPhone:
    phone: str
    source_url: str


@dataclass(frozen=True)
class ExtractedLeader:
    person_name: str
    job_title: str
    source_url: str


def _is_valid_business_email(email: str) -> bool:
    lower = email.lower().strip()
    if any(lower.endswith(ext) for ext in EMAIL_BLOCKLIST_EXT):
        return False
    if "@" not in lower:
        return False
    domain = lower.split("@", 1)[1]
    if any(domain == bad or domain.endswith(f".{bad}") for bad in EMAIL_BLOCKLIST_DOMAINS):
        return False
    return True


def _normalize_phone(raw: str) -> str | None:
    cleaned = re.sub(r"\s+", " ", raw).strip()
    digits = re.sub(r"\D", "", cleaned)
    if len(digits) < 8 or len(digits) > 15:
        return None
    # Reject year ranges like 2020-2026
    if re.fullmatch(r"20\d{2}\s*[-–]\s*20\d{2}", cleaned):
        return None
    return cleaned


def extract_emails_and_phones(html: str, page_url: str) -> tuple[list[ExtractedEmail], list[ExtractedPhone]]:
    soup = BeautifulSoup(html, "lxml")
    emails_map: dict[str, ExtractedEmail] = {}
    phones_map: dict[str, ExtractedPhone] = {}

    # 1. Explicit mailto: and tel: links
    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        if href.lower().startswith("mailto:"):
            addr = href[7:].split("?", 1)[0].strip().lower()
            if _is_valid_business_email(addr):
                rank = 0 if addr.startswith(PRIORITY_EMAIL_PREFIXES) else 1
                emails_map[addr] = ExtractedEmail(email=addr, source_url=page_url, priority_rank=rank)
        elif href.lower().startswith("tel:"):
            num = _normalize_phone(href[4:].split("?", 1)[0])
            if num:
                digits_key = re.sub(r"\D", "", num)
                phones_map[digits_key] = ExtractedPhone(phone=num, source_url=page_url)

    # 2. Visible text emails & phones
    visible_text = soup.get_text(" ", strip=True)
    for m in EMAIL_RE.finditer(visible_text):
        addr = m.group(0).lower()
        if _is_valid_business_email(addr) and addr not in emails_map:
            rank = 0 if addr.startswith(PRIORITY_EMAIL_PREFIXES) else 1
            emails_map[addr] = ExtractedEmail(email=addr, source_url=page_url, priority_rank=rank)

    for m in PHONE_RE.finditer(visible_text):
        num = _normalize_phone(m.group(0))
        if num:
            digits_key = re.sub(r"\D", "", num)
            if digits_key not in phones_map:
                phones_map[digits_key] = ExtractedPhone(phone=num, source_url=page_url)

    sorted_emails = sorted(emails_map.values(), key=lambda e: (e.priority_rank, e.email))
    return sorted_emails, list(phones_map.values())[:5]


def _looks_like_person_name(text: str) -> bool:
    cleaned = re.sub(r"\s+", " ", text).strip()
    parts = cleaned.split(" ")
    if not (2 <= len(parts) <= 4):
        return False
    if any(ch.isdigit() for ch in cleaned):
        return False
    return all(part[0].isupper() and part.replace(".", "").replace("-", "").isalpha() for part in parts if part)


def extract_leadership(html: str, page_url: str, page_category: str) -> list[ExtractedLeader]:
    if page_category not in ("team", "leadership", "management", "about", "about-us", "company"):
        return []
    soup = BeautifulSoup(html, "lxml")
    leaders: list[ExtractedLeader] = []
    seen: set[tuple[str, str]] = set()

    for heading in soup.find_all(["h2", "h3", "h4", "strong", "b"]):
        name_text = heading.get_text(" ", strip=True)
        if not _looks_like_person_name(name_text):
            continue
        parent_text = heading.parent.get_text(" ", strip=True) if heading.parent else ""
        if len(parent_text) > 260:
            continue
        title_match = LEADERSHIP_TITLE_RE.search(parent_text)
        if not title_match:
            continue
        title_text = title_match.group(0).strip()
        key = (name_text.lower(), title_text.lower())
        if key not in seen:
            seen.add(key)
            leaders.append(ExtractedLeader(person_name=name_text, job_title=title_text, source_url=page_url))

    return leaders[:10]
