from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

import httpx
from bs4 import BeautifulSoup

GREENHOUSE_URL_RE = re.compile(
    r"https?://(?:boards|job-boards)\.greenhouse\.io/(?:embed/job_board\?for=)?([a-zA-Z0-9_-]{2,80})",
    re.IGNORECASE,
)
VALID_TOKEN_RE = re.compile(r"^[a-zA-Z0-9_-]{2,80}$")

TECH_SKILLS = (
    "Python",
    "Java",
    "Go",
    "Node.js",
    "React",
    "TypeScript",
    "AWS",
    "Azure",
    "GCP",
    "Kubernetes",
    "Docker",
    "Terraform",
    "SQL",
    "Snowflake",
    "Spark",
    "Kafka",
    "Cybersecurity",
    "SOC 2",
    "ISO 27001",
    "DevOps",
    "Android",
    "iOS",
    "Flutter",
    "React Native",
)

SENIORITY_RE = re.compile(
    r"\b(Intern|Junior|Mid-Level|Senior|Staff|Principal|Lead|Manager|Director|VP|Head of)\b",
    re.IGNORECASE,
)


@dataclass
class DiscoveredBoard:
    ats_provider: str
    board_token: str
    board_url: str
    source_url: str
    discovery_method: str


@dataclass
class ExtractedJobPosting:
    ats_provider: str
    external_job_id: str | None
    job_title: str
    department: str | None
    location: str | None
    employment_type: str | None
    posted_at: str | None
    description: str
    skills: list[str] = field(default_factory=list)
    seniority: str | None = None
    job_url: str = ""
    source_board_url: str = ""


def is_valid_board_token(token: str | None) -> bool:
    if not token:
        return False
    cleaned = token.strip()
    if cleaned.lower() in {"embed", "jobs", "api", "v1", "postings", "null", "undefined"}:
        return False
    return bool(VALID_TOKEN_RE.match(cleaned))


def extract_skills_from_text(text: str) -> list[str]:
    if not text:
        return []
    return [skill for skill in TECH_SKILLS if re.search(rf"\b{re.escape(skill)}\b", text, re.IGNORECASE)]


def extract_seniority_from_title(title: str) -> str | None:
    m = SENIORITY_RE.search(title or "")
    return m.group(1) if m else None


def discover_greenhouse_boards(html: str, page_url: str) -> list[DiscoveredBoard]:
    found: dict[str, DiscoveredBoard] = {}
    for match in GREENHOUSE_URL_RE.finditer(html or ""):
        token = match.group(1).strip()
        if is_valid_board_token(token) and token.lower() not in found:
            found[token.lower()] = DiscoveredBoard(
                ats_provider="greenhouse",
                board_token=token,
                board_url=f"https://boards.greenhouse.io/{token}",
                source_url=page_url,
                discovery_method="html_link_or_embed",
            )
    return list(found.values())


def parse_greenhouse_jobs(payload: dict[str, Any], board_token: str) -> list[ExtractedJobPosting]:
    board_url = f"https://boards.greenhouse.io/{board_token}"
    jobs: list[ExtractedJobPosting] = []
    for item in payload.get("jobs", []) or []:
        title = (item.get("title") or "").strip()
        job_url = (item.get("absolute_url") or "").strip()
        if not title or not job_url:
            continue

        raw_content = item.get("content") or ""
        desc_text = BeautifulSoup(raw_content, "lxml").get_text(" ", strip=True) if raw_content else ""
        depts = [d.get("name") for d in (item.get("departments") or []) if isinstance(d, dict) and d.get("name")]
        department = ", ".join(depts) if depts else None
        loc_obj = item.get("location")
        location = loc_obj.get("name") if isinstance(loc_obj, dict) else None
        posted_at = item.get("updated_at") or item.get("first_published") or None

        jobs.append(
            ExtractedJobPosting(
                ats_provider="greenhouse",
                external_job_id=str(item["id"]) if item.get("id") is not None else None,
                job_title=title,
                department=department,
                location=location,
                employment_type=None,
                posted_at=posted_at,
                description=desc_text[:2000],
                skills=extract_skills_from_text(f"{title} {desc_text}"),
                seniority=extract_seniority_from_title(title),
                job_url=job_url,
                source_board_url=board_url,
            )
        )
    return jobs


def fetch_greenhouse_jobs(board_token: str, *, timeout_seconds: float = 15.0) -> tuple[list[ExtractedJobPosting], str | None]:
    if not is_valid_board_token(board_token):
        return [], f"Invalid Greenhouse board token: '{board_token}'"
    endpoint = f"https://boards-api.greenhouse.io/v1/boards/{board_token}/jobs?content=true"
    try:
        with httpx.Client(timeout=timeout_seconds, follow_redirects=True) as client:
            resp = client.get(endpoint, headers={"User-Agent": "NexusAIBot/1.0"})
            if resp.status_code == 404:
                return [], f"Greenhouse board '{board_token}' not found (HTTP 404)"
            if resp.status_code == 429:
                return [], f"Greenhouse API rate limited (HTTP 429) for '{board_token}'"
            resp.raise_for_status()
            return parse_greenhouse_jobs(resp.json(), board_token), None
    except Exception as exc:
        return [], f"Greenhouse API error for '{board_token}': {exc}"
