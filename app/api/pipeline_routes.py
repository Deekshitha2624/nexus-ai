from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app.campaigns.schema import ensure_v2_schema
from app.database import get_connection
from app.discovery.cycle import start_cycle_in_background, status as cycle_status
from app.discovery.queue import enqueue, ensure_queue_schema, record_rejections, requeue_failed
from app.discovery.sources.base import make_candidate
from app.leads.daily import daily_report
from app.outreach.email_validation import ensure_email_schema
from app.outreach.warmup import effective_daily_cap

pipeline_router = APIRouter(prefix="/api/pipeline")


class ImportCandidate(BaseModel):
    domain: str = Field(min_length=3, max_length=255)
    name: str | None = Field(default=None, max_length=200)
    country: str | None = Field(default=None, max_length=8)
    industry: str | None = Field(default=None, max_length=120)
    source_ref: str | None = Field(default=None, max_length=200)


class ImportRequest(BaseModel):
    source: str = Field(default="manual_import", max_length=40)
    candidates: list[ImportCandidate] = Field(min_length=1, max_length=2000)


class CycleRequest(BaseModel):
    countries: list[str] | None = None
    industries: list[str] | None = None
    max_queries: int = Field(default=12, ge=1, le=60)
    process_limit: int = Field(default=25, ge=0, le=300)
    places_queries: list[str] | None = None


def _ensure(conn: Any) -> None:
    ensure_v2_schema(conn)
    ensure_queue_schema(conn)
    ensure_email_schema(conn)


@pipeline_router.post("/import")
def api_import(req: ImportRequest) -> dict[str, Any]:
    """Add companies you already have the right to use (your list, a CRM or a map export)."""
    accepted, rejected = [], []
    for item in req.candidates:
        candidate, reason = make_candidate(
            domain_or_url=item.domain,
            source=req.source,
            name=item.name,
            country=item.country,
            industry=item.industry,
            source_ref=item.source_ref,
        )
        if candidate:
            accepted.append(candidate)
        else:
            rejected.append({"domain": item.domain, "reason": reason})
    with get_connection() as conn:
        _ensure(conn)
        counts = enqueue(conn, accepted)
        record_rejections(conn, req.source, [(r["domain"], r["reason"]) for r in rejected])
    return {"added": counts.get("ADDED", 0), "counts": dict(counts), "rejected": rejected}


@pipeline_router.post("/cycle")
def api_cycle(req: CycleRequest) -> dict[str, Any]:
    """Start a discovery cycle in the background. Returns immediately."""
    return start_cycle_in_background(
        countries=req.countries,
        industries=req.industries,
        max_queries=req.max_queries,
        process_limit=req.process_limit,
        places_queries=req.places_queries,
    )


@pipeline_router.get("/status")
def api_status() -> dict[str, Any]:
    return cycle_status()


@pipeline_router.get("/daily")
def api_daily(day: str | None = None, min_score: int = 60) -> dict[str, Any]:
    with get_connection() as conn:
        _ensure(conn)
        return daily_report(conn, day=day, min_score=min_score)


@pipeline_router.post("/requeue-failed")
def api_requeue_failed() -> dict[str, int]:
    with get_connection() as conn:
        _ensure(conn)
        return {"requeued": requeue_failed(conn)}


@pipeline_router.get("/outreach-cap")
def api_outreach_cap() -> dict[str, Any]:
    with get_connection() as conn:
        _ensure(conn)
        return effective_daily_cap(conn)
