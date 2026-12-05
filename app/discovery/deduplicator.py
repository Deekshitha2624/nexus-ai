from __future__ import annotations

import re
from urllib.parse import urlparse

from app.discovery.query_builder import EXCLUDED_DIRECTORY_DOMAINS

LEGAL_SUFFIX_RE = re.compile(
    r"\b(private limited|pvt\.?\s*ltd\.?|limited|ltd\.?|inc\.?|incorporated|llc|llp|corp\.?|corporation|pte\.?\s*ltd\.?|gmbh)\b",
    re.IGNORECASE,
)


def normalize_domain(url_or_domain: str | None) -> str | None:
    if not url_or_domain:
        return None
    raw = url_or_domain.strip()
    if not raw:
        return None
    if "://" not in raw:
        raw = f"https://{raw}"
    try:
        parsed = urlparse(raw)
        host = (parsed.hostname or "").lower().strip(".")
    except Exception:
        return None
    if not host or "." not in host:
        return None
    if host.startswith("www."):
        host = host[4:]
    return host or None


LISTICLE_TITLE_RE = re.compile(
    r"\b(top\s+\d+|best\s+\d+|\d+\s+top|\d+\s+best|list\s+of)\b",
    re.IGNORECASE,
)
LISTICLE_URL_RE = re.compile(
    r"(/blog/|/blogs/|/articles/|/top-|/best-|/directory/|/companies/)",
    re.IGNORECASE,
)


def is_listicle_or_directory_result(title: str, url: str) -> bool:
    return bool(LISTICLE_TITLE_RE.search(title or "") or LISTICLE_URL_RE.search(url or ""))


def is_excluded_domain(domain: str | None) -> bool:
    if not domain:
        return True
    d = domain.lower()
    for blocked in EXCLUDED_DIRECTORY_DOMAINS:
        if d == blocked or d.endswith(f".{blocked}"):
            return True
    return False


def normalize_company_name(name: str) -> str:
    cleaned = LEGAL_SUFFIX_RE.sub("", name.lower())
    cleaned = re.sub(r"[^a-z0-9\s]", " ", cleaned)
    return re.sub(r"\s+", " ", cleaned).strip()


def infer_company_name_from_result(title: str, domain: str) -> str:
    """Derive a clean company name from a search result title or domain without inventing facts."""
    if title:
        for sep in (" - ", " | ", " — ", " : ", ": "):
            if sep in title:
                candidate = title.split(sep, 1)[0].strip()
                if 2 <= len(candidate) <= 80:
                    return candidate
        cleaned = title.strip()
        if 2 <= len(cleaned) <= 80:
            return cleaned
    root = domain.split(".")[0]
    return root.replace("-", " ").title()
