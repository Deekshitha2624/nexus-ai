"""One discovery cycle: fill the queue from every enabled source, then process it.

Runs in a background thread so the API returns at once. Only one cycle runs at a time.
"""

from __future__ import annotations

import os
import threading
import time
from datetime import datetime
from typing import Any

from app.agents.ollama_client import OllamaClient
from app.campaigns.schema import ensure_v2_schema
from app.config import get_settings
from app.database import get_connection, init_db, utc_now
from app.discovery.queue import enqueue, ensure_queue_schema, log_event, record_rejections
from app.discovery.queue_worker import process_queue
from app.discovery.query_builder import build_discovery_queries
from app.discovery.sources.google_places import GooglePlacesSource
from app.discovery.sources.web_search import WebSearchSource
from app.leads.daily import daily_candidate_target
from app.outreach.email_validation import ensure_email_schema
from app.research.crawler import WebsiteCrawler

_lock = threading.Lock()
_state: dict[str, Any] = {"running": False, "started_at": None, "last": None, "error": None}


def status() -> dict[str, Any]:
    return dict(_state)


def _ensure_schemas() -> None:
    init_db()
    with get_connection() as conn:
        ensure_v2_schema(conn)
        ensure_queue_schema(conn)
        ensure_email_schema(conn)


def _daily_campaign_id(conn: Any) -> int:
    name = f"Daily pipeline {datetime.now().astimezone().strftime('%Y-%m-%d')}"
    row = conn.execute("SELECT id FROM campaigns WHERE name = ?", (name,)).fetchone()
    if row:
        return int(row["id"])
    now = utc_now()
    cur = conn.execute(
        """
        INSERT INTO campaigns (name, status, target_lead_count, min_score, max_discovery_attempts,
                               max_pages_per_company, require_contact, control_signal, created_at, updated_at)
        VALUES (?, 'COMPLETED', 0, 60, 0, 6, 1, 'RUN', ?, ?)
        """,
        (name, now, now),
    )
    conn.commit()
    return int(cur.lastrowid)


def run_cycle(
    *,
    countries: list[str] | None = None,
    industries: list[str] | None = None,
    max_queries: int = 12,
    process_limit: int = 25,
    places_queries: list[str] | None = None,
    ddg: Any = None,
    crawler: Any = None,
    ollama: Any = None,
    delay_seconds: float = 2.0,
) -> dict[str, Any]:
    _ensure_schemas()
    settings = get_settings()
    target = daily_candidate_target()
    summary: dict[str, Any] = {"queries_run": 0, "added": 0, "sources": {}, "errors": []}

    def add(result_counts: dict[str, int]) -> None:
        summary["added"] += result_counts.get("ADDED", 0)

    web = WebSearchSource(ddg, delay_seconds=delay_seconds, timeout_seconds=int(settings.http_timeout_seconds))
    for dq in build_discovery_queries(countries, industries, max_queries=max_queries):
        if summary["added"] >= target:
            break
        region = "in-en" if dq.country_code == "IN" else "wt-wt"
        try:
            accepted, rejected = web.fetch(dq.query, region=region, country=dq.country_code)
        except Exception as exc:
            summary["errors"].append(f"web_search: {str(exc)[:160]}")
            with get_connection() as conn:
                log_event(conn, "SOURCE_ERROR", source="web_search", reason=str(exc)[:200])
                conn.commit()
            continue
        with get_connection() as conn:
            counts = enqueue(conn, accepted)
            record_rejections(conn, "web_search", rejected)
        summary["queries_run"] += 1
        add(counts)
        summary["sources"]["web_search"] = summary["sources"].get("web_search", 0) + counts.get("ADDED", 0)
        time.sleep(delay_seconds)

    google_key = os.getenv("GOOGLE_PLACES_API_KEY", "").strip()
    if google_key and places_queries and summary["added"] < target:
        places = GooglePlacesSource(google_key)
        for text in places_queries:
            if summary["added"] >= target:
                break
            try:
                accepted, rejected = places.fetch(text, limit=20)
            except Exception as exc:
                summary["errors"].append(f"google_places: {str(exc)[:160]}")
                continue
            with get_connection() as conn:
                counts = enqueue(conn, accepted)
                record_rejections(conn, "google_places", rejected)
            add(counts)
            summary["sources"]["google_places"] = summary["sources"].get("google_places", 0) + counts.get("ADDED", 0)

    with get_connection() as conn:
        campaign_id = _daily_campaign_id(conn)
    crawler = crawler or WebsiteCrawler(
        max_pages=6, timeout_seconds=settings.http_timeout_seconds, crawl_delay_seconds=delay_seconds
    )
    ollama = ollama or OllamaClient(settings)
    with get_connection() as conn:
        summary["processing"] = process_queue(
            conn,
            limit=process_limit,
            crawler=crawler,
            ollama=ollama,
            campaign_id=campaign_id,
            timeout_seconds=settings.http_timeout_seconds,
            max_text_chars=settings.max_text_length_per_llm_call,
        )
    summary["finished_at"] = utc_now()
    return summary


def start_cycle_in_background(**kwargs: Any) -> dict[str, Any]:
    if not _lock.acquire(blocking=False):
        return {"started": False, "reason": "A cycle is already running."}

    def _work() -> None:
        _state.update({"running": True, "started_at": utc_now(), "error": None})
        try:
            _state["last"] = run_cycle(**kwargs)
        except Exception as exc:
            _state["error"] = str(exc)[:500]
        finally:
            _state["running"] = False
            _lock.release()

    threading.Thread(target=_work, daemon=True).start()
    return {"started": True}
