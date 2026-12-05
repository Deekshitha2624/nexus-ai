from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")


TARGET_COUNTRIES: dict[str, str] = {
    "IN": "India",
    "US": "United States",
    "GB": "United Kingdom",
    "CA": "Canada",
    "AU": "Australia",
    "SG": "Singapore",
    "AE": "United Arab Emirates",
}

TARGET_INDUSTRIES: list[str] = [
    "SaaS",
    "Software Development",
    "Information Technology",
    "Fintech",
    "Healthcare Technology",
    "E-commerce",
    "Logistics and Supply Chain",
    "Manufacturing",
    "Financial Services",
    "Professional Services",
    "EdTech",
    "Telecommunications",
]

TARGET_SERVICES: list[str] = [
    "Business Consulting",
    "Custom Software Development",
    "SaaS Development",
    "Business Analytics",
    "Cloud Application Development",
    "Mobile Application Development",
    "SEO",
    "IT Consulting",
    "Cybersecurity",
]


@dataclass(frozen=True)
class Settings:
    base_dir: Path = BASE_DIR
    ollama_base_url: str = field(
        default_factory=lambda: os.getenv("OLLAMA_BASE_URL", "http://localhost:11434").rstrip("/")
    )
    ollama_model: str = field(default_factory=lambda: os.getenv("OLLAMA_MODEL", "llama3:latest"))
    ollama_timeout_seconds: float = field(
        default_factory=lambda: float(os.getenv("OLLAMA_TIMEOUT_SECONDS", "120"))
    )
    database_path: Path = field(
        default_factory=lambda: BASE_DIR / os.getenv("DATABASE_PATH", "data/nexus.db")
    )
    api_host: str = field(default_factory=lambda: os.getenv("API_HOST", "127.0.0.1"))
    api_port: int = field(default_factory=lambda: int(os.getenv("API_PORT", "8000")))

    # Target ICP defaults
    min_employees: int = 15
    max_employees: int = 1000

    # Performance & crawl limits tuned for 12 GB RAM
    max_companies_per_run: int = field(
        default_factory=lambda: int(os.getenv("MAX_COMPANIES_PER_RUN", "10"))
    )
    max_pages_per_company: int = field(
        default_factory=lambda: int(os.getenv("MAX_PAGES_PER_COMPANY", "8"))
    )
    max_text_length_per_llm_call: int = field(
        default_factory=lambda: int(os.getenv("MAX_TEXT_LENGTH_PER_LLM_CALL", "6000"))
    )
    max_research_iterations: int = field(
        default_factory=lambda: int(os.getenv("MAX_RESEARCH_ITERATIONS", "3"))
    )
    crawl_delay_seconds: float = field(
        default_factory=lambda: float(os.getenv("CRAWL_DELAY_SECONDS", "1.5"))
    )
    http_timeout_seconds: float = field(
        default_factory=lambda: float(os.getenv("HTTP_TIMEOUT_SECONDS", "15"))
    )

    # Optional free/public registry credentials
    companies_house_api_key: str = field(
        default_factory=lambda: os.getenv("COMPANIES_HOUSE_API_KEY", "").strip()
    )
    sec_edgar_user_agent: str = field(
        default_factory=lambda: os.getenv("SEC_EDGAR_USER_AGENT", "NexusAI Research contact@example.com").strip()
    )


def get_settings() -> Settings:
    return Settings()
