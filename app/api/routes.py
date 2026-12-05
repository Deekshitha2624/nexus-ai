from __future__ import annotations

from dataclasses import asdict
from typing import Any

from fastapi import APIRouter, HTTPException

from app.agents.ollama_client import OllamaClient
from app.config import TARGET_COUNTRIES, TARGET_INDUSTRIES, TARGET_SERVICES, get_settings
from app.database import get_db_health

router = APIRouter()


@router.get("/health")
def health() -> dict[str, Any]:
    settings = get_settings()
    db_health = get_db_health()
    ollama_health = OllamaClient(settings).check_health()
    overall_ok = db_health["ok"] and ollama_health.running and ollama_health.model_available
    return {
        "status": "ok" if overall_ok else "degraded",
        "phase": "PHASE_1_FOUNDATION",
        "database": db_health,
        "ollama": asdict(ollama_health),
    }


@router.get("/settings")
def settings_overview() -> dict[str, Any]:
    settings = get_settings()
    return {
        "target_countries": TARGET_COUNTRIES,
        "target_industries": TARGET_INDUSTRIES,
        "target_services": TARGET_SERVICES,
        "employee_range": {"min": settings.min_employees, "max": settings.max_employees},
        "limits": {
            "max_companies_per_run": settings.max_companies_per_run,
            "max_pages_per_company": settings.max_pages_per_company,
            "max_text_length_per_llm_call": settings.max_text_length_per_llm_call,
            "max_research_iterations": settings.max_research_iterations,
            "crawl_delay_seconds": settings.crawl_delay_seconds,
            "http_timeout_seconds": settings.http_timeout_seconds,
        },
        "ollama_model": settings.ollama_model,
    }


@router.post("/ollama/test")
def test_ollama() -> dict[str, Any]:
    client = OllamaClient()
    try:
        return client.test_connection()
    except Exception as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
