from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any

import httpx
from bs4 import BeautifulSoup

from app.sources.greenhouse import (
    DiscoveredBoard,
    ExtractedJobPosting,
    extract_seniority_from_title,
    extract_skills_from_text,
    is_valid_board_token,
)

LEVER_URL_RE = re.compile(
    r"https?://(?:jobs\.lever\.co|api\.lever\.co/v0/postings)/([a-zA-Z0-9_-]{2,80})",
    re.IGNORECASE,
)


def discover_lever_boards(html: str, page_url: str) -> list[DiscoveredBoard]:
    found: dict[str, DiscoveredBoard] = {}
    for match in LEVER_URL_RE.finditer(html or ""):
        site = match.group(1).strip()
        if is_valid_board_token(site) and site.lower() not in found:
            found[site.lower()] = DiscoveredBoard(
                ats_provider="lever",
                board_token=site,
                board_url=f"https://jobs.lever.co/{site}",
                source_url=page_url,
                discovery_method="html_link_or_embed",
            )
    return list(found.values())


def _ms_to_iso(ms_val: Any) -> str | None:
    if not isinstance(ms_val, (int, float)) or ms_val <= 0:
        return None
    try:
        return datetime.fromtimestamp(ms_val / 1000.0, tz=timezone.utc).isoformat()
    except Exception:
        return None


def parse_lever_jobs(payload: list[dict[str, Any]], site: str) -> list[ExtractedJobPosting]:
    board_url = f"https://jobs.lever.co/{site}"
    jobs: list[ExtractedJobPosting] = []
    for item in payload or []:
        title = (item.get("text") or "").strip()
        job_url = (item.get("hostedUrl") or item.get("applyUrl") or "").strip()
        if not title or not job_url:
            continue

        cats = item.get("categories") if isinstance(item.get("categories"), dict) else {}
        department = cats.get("team") or cats.get("department")
        location = cats.get("location")
        employment_type = cats.get("commitment") or item.get("workplaceType")
        raw_desc = item.get("descriptionPlain") or item.get("description") or ""
        if "<" in raw_desc and ">" in raw_desc:
            desc_text = BeautifulSoup(raw_desc, "lxml").get_text(" ", strip=True)
        else:
            desc_text = raw_desc.strip()

        jobs.append(
            ExtractedJobPosting(
                ats_provider="lever",
                external_job_id=str(item["id"]) if item.get("id") is not None else None,
                job_title=title,
                department=department,
                location=location,
                employment_type=employment_type,
                posted_at=_ms_to_iso(item.get("createdAt")),
                description=desc_text[:2000],
                skills=extract_skills_from_text(f"{title} {desc_text}"),
                seniority=extract_seniority_from_title(title),
                job_url=job_url,
                source_board_url=board_url,
            )
        )
    return jobs


def fetch_lever_jobs(site: str, *, timeout_seconds: float = 15.0) -> tuple[list[ExtractedJobPosting], str | None]:
    if not is_valid_board_token(site):
        return [], f"Invalid Lever site identifier: '{site}'"
    endpoint = f"https://api.lever.co/v0/postings/{site}?mode=json"
    try:
        with httpx.Client(timeout=timeout_seconds, follow_redirects=True) as client:
            resp = client.get(endpoint, headers={"User-Agent": "NexusAIBot/1.0"})
            if resp.status_code == 404:
                return [], f"Lever board '{site}' not found (HTTP 404)"
            if resp.status_code == 429:
                return [], f"Lever API rate limited (HTTP 429) for '{site}'"
            resp.raise_for_status()
            data = resp.json()
            if not isinstance(data, list):
                return [], f"Unexpected Lever API response for '{site}'"
            return parse_lever_jobs(data, site), None
    except Exception as exc:
        return [], f"Lever API error for '{site}': {exc}"
