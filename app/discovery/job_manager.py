from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any, Callable

from app.config import TARGET_INDUSTRIES, TARGET_SERVICES, get_settings
from app.dashboard.schema import ensure_phase6_schema
from app.database import get_connection, init_db, utc_now
from app.discovery.deduplicator import infer_company_name_from_result, normalize_company_name
from app.discovery.duckduckgo import DuckDuckGoDiscovery, SearchHit
from app.discovery.query_builder import DiscoveryQuery, build_discovery_queries
from app.discovery.runner import _upsert_company_from_hit

_ACTIVE_LOCK = threading.Lock()


def has_active_job(conn: Any) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT * FROM discovery_runs WHERE status IN ('RUNNING', 'PAUSED') ORDER BY id DESC LIMIT 1"
    ).fetchone()
    return dict(row) if row else None


def get_job_status(conn: Any, run_id: int | None = None) -> dict[str, Any] | None:
    ensure_phase6_schema(conn)
    if run_id is not None:
        row = conn.execute(
            """
            SELECT dr.*, djs.control_signal, djs.current_country, djs.current_industry,
                   djs.next_query_index, djs.duplicates_skipped
            FROM discovery_runs dr
            LEFT JOIN discovery_job_state djs ON djs.run_id = dr.id
            WHERE dr.id = ?
            """,
            (run_id,),
        ).fetchone()
    else:
        row = conn.execute(
            """
            SELECT dr.*, djs.control_signal, djs.current_country, djs.current_industry,
                   djs.next_query_index, djs.duplicates_skipped
            FROM discovery_runs dr
            LEFT JOIN discovery_job_state djs ON djs.run_id = dr.id
            ORDER BY dr.id DESC LIMIT 1
            """
        ).fetchone()
    return dict(row) if row else None


def _execute_resumable_job(
    run_id: int,
    db_path: Path,
    search_fn: Callable[[str, str], list[SearchHit]] | None = None,
    delay_seconds: float = 1.5,
) -> None:
    ddg = DuckDuckGoDiscovery(delay_seconds=delay_seconds)
    with get_connection(db_path) as conn:
        ensure_phase6_schema(conn)
        run_row = conn.execute("SELECT * FROM discovery_runs WHERE id = ?", (run_id,)).fetchone()
        state_row = conn.execute("SELECT * FROM discovery_job_state WHERE run_id = ?", (run_id,)).fetchone()
        if not run_row or not state_row:
            return
        max_companies = int(run_row["max_companies"])
        discovered_count = int(run_row["companies_discovered"])
        duplicates_skipped = int(state_row["duplicates_skipped"])
        start_idx = int(state_row["next_query_index"])
        queries_data = json.loads(state_row["queries_json"])
        errors: list[str] = [run_row["error_message"]] if run_row["error_message"] else []

    for idx in range(start_idx, len(queries_data)):
        with get_connection(db_path) as conn:
            ctrl = conn.execute(
                "SELECT control_signal FROM discovery_job_state WHERE run_id = ?", (run_id,)
            ).fetchone()
            signal = ctrl["control_signal"] if ctrl else "STOP"
            if signal == "PAUSE":
                conn.execute(
                    "UPDATE discovery_runs SET status = 'PAUSED' WHERE id = ?", (run_id,)
                )
                conn.execute(
                    "UPDATE discovery_job_state SET next_query_index = ?, updated_at = ? WHERE run_id = ?",
                    (idx, utc_now(), run_id),
                )
                conn.commit()
                return
            if signal == "STOP":
                conn.execute(
                    "UPDATE discovery_runs SET status = 'STOPPED', finished_at = ? WHERE id = ?",
                    (utc_now(), run_id),
                )
                conn.commit()
                return

        if discovered_count >= max_companies:
            break

        q_item = queries_data[idx]
        dq = DiscoveryQuery(
            country_code=q_item["country_code"],
            country_name=q_item["country_name"],
            industry=q_item["industry"],
            query=q_item["query"],
        )
        with get_connection(db_path) as conn:
            conn.execute(
                "UPDATE discovery_job_state SET current_country = ?, current_industry = ?, next_query_index = ?, updated_at = ? WHERE run_id = ?",
                (dq.country_code, dq.industry, idx, utc_now(), run_id),
            )
            conn.commit()

        if idx > start_idx and delay_seconds > 0:
            time.sleep(delay_seconds)

        try:
            region = "in-en" if dq.country_code == "IN" else "wt-wt"
            if search_fn is not None:
                hits = search_fn(dq.query, region)
            else:
                hits = ddg.search_query(dq.query, max_results=8, region=region)

            with get_connection(db_path) as conn:
                conn.execute(
                    """
                    INSERT INTO source_usage_logs (
                        run_id, source_name, action, query_or_url,
                        status, records_returned, logged_at
                    ) VALUES (?, 'duckduckgo', 'search', ?, 'OK', ?, ?)
                    """,
                    (run_id, dq.query, len(hits), utc_now()),
                )
                for hit in hits:
                    if discovered_count >= max_companies:
                        break
                    existing = conn.execute(
                        "SELECT id FROM companies WHERE official_domain = ? OR (normalized_name = ? AND country = ?)",
                        (
                            hit.domain,
                            normalize_company_name(infer_company_name_from_result(hit.title, hit.domain))
                            or hit.domain.split(".")[0],
                            dq.country_code,
                        ),
                    ).fetchone()
                    if existing:
                        duplicates_skipped += 1
                        continue
                    _upsert_company_from_hit(conn, hit, dq, run_id)
                    discovered_count += 1

                conn.execute(
                    "UPDATE discovery_runs SET companies_discovered = ? WHERE id = ?",
                    (discovered_count, run_id),
                )
                conn.execute(
                    "UPDATE discovery_job_state SET next_query_index = ?, duplicates_skipped = ?, updated_at = ? WHERE run_id = ?",
                    (idx + 1, duplicates_skipped, utc_now(), run_id),
                )
                conn.commit()
        except Exception as exc:
            err_msg = f"Query '{dq.query}' failed: {exc}"
            errors.append(err_msg)
            with get_connection(db_path) as conn:
                conn.execute(
                    """
                    INSERT INTO source_usage_logs (
                        run_id, source_name, action, query_or_url,
                        status, records_returned, error_message, logged_at
                    ) VALUES (?, 'duckduckgo', 'search', ?, 'ERROR', 0, ?, ?)
                    """,
                    (run_id, dq.query, str(exc), utc_now()),
                )
                conn.execute(
                    "UPDATE discovery_job_state SET next_query_index = ?, updated_at = ? WHERE run_id = ?",
                    (idx + 1, utc_now(), run_id),
                )
                conn.commit()

    with get_connection(db_path) as conn:
        ctrl = conn.execute(
            "SELECT control_signal FROM discovery_job_state WHERE run_id = ?", (run_id,)
        ).fetchone()
        if ctrl and ctrl["control_signal"] == "STOP":
            final_status = "STOPPED"
        elif ctrl and ctrl["control_signal"] == "PAUSE":
            final_status = "PAUSED"
        else:
            final_status = "COMPLETED"
        conn.execute(
            """
            UPDATE discovery_runs
            SET status = ?, companies_discovered = ?, error_message = ?, finished_at = ?
            WHERE id = ?
            """,
            (
                final_status,
                discovered_count,
                "; ".join(errors) if errors else None,
                utc_now() if final_status in ("COMPLETED", "STOPPED") else None,
                run_id,
            ),
        )
        conn.commit()


def start_discovery_job(
    *,
    countries: list[str],
    industries: list[str],
    services: list[str] | None = None,
    min_employees: int = 15,
    max_employees: int = 1000,
    max_companies: int = 10,
    db_path: Path | None = None,
    search_fn: Callable[[str, str], list[SearchHit]] | None = None,
    delay_seconds: float | None = None,
    run_in_background: bool = True,
) -> int:
    settings = get_settings()
    resolved_db = init_db(db_path or settings.database_path)
    with _ACTIVE_LOCK:
        with get_connection(resolved_db) as conn:
            ensure_phase6_schema(conn)
            active = has_active_job(conn)
            if active:
                raise RuntimeError(
                    f"Discovery run #{active['id']} is already {active['status']}. Pause/stop or resume it first."
                )

            queries = build_discovery_queries(
                countries or ["IN"],
                industries or TARGET_INDUSTRIES[:6],
                max_queries=max(6, max_companies),
            )
            now = utc_now()
            cur = conn.execute(
                """
                INSERT INTO discovery_runs (
                    status, target_countries, target_industries, target_services,
                    min_employees, max_employees, max_companies, started_at
                ) VALUES ('RUNNING', ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    json.dumps(countries or ["IN"]),
                    json.dumps(industries or TARGET_INDUSTRIES[:6]),
                    json.dumps(services or TARGET_SERVICES),
                    min_employees,
                    max_employees,
                    max_companies,
                    now,
                ),
            )
            run_id = int(cur.lastrowid)
            conn.execute(
                """
                INSERT INTO discovery_job_state (
                    run_id, control_signal, current_country, current_industry,
                    next_query_index, queries_json, duplicates_skipped, updated_at
                ) VALUES (?, 'RUN', ?, ?, 0, ?, 0, ?)
                """,
                (
                    run_id,
                    queries[0].country_code if queries else None,
                    queries[0].industry if queries else None,
                    json.dumps(
                        [
                            {
                                "country_code": q.country_code,
                                "country_name": q.country_name,
                                "industry": q.industry,
                                "query": q.query,
                            }
                            for q in queries
                        ]
                    ),
                    now,
                ),
            )
            conn.commit()

    delay = settings.crawl_delay_seconds if delay_seconds is None else delay_seconds
    if run_in_background:
        t = threading.Thread(
            target=_execute_resumable_job,
            args=(run_id, resolved_db, search_fn, delay),
            daemon=True,
        )
        t.start()
    else:
        _execute_resumable_job(run_id, resolved_db, search_fn, delay)
    return run_id


def pause_discovery_job(run_id: int, *, db_path: Path | None = None) -> None:
    resolved_db = db_path or get_settings().database_path
    with get_connection(resolved_db) as conn:
        ensure_phase6_schema(conn)
        conn.execute(
            "UPDATE discovery_job_state SET control_signal = 'PAUSE', updated_at = ? WHERE run_id = ?",
            (utc_now(), run_id),
        )
        conn.commit()


def stop_discovery_job(run_id: int, *, db_path: Path | None = None) -> None:
    resolved_db = db_path or get_settings().database_path
    with get_connection(resolved_db) as conn:
        ensure_phase6_schema(conn)
        conn.execute(
            "UPDATE discovery_job_state SET control_signal = 'STOP', updated_at = ? WHERE run_id = ?",
            (utc_now(), run_id),
        )
        conn.execute(
            "UPDATE discovery_runs SET status = 'STOPPED', finished_at = COALESCE(finished_at, ?) WHERE id = ? AND status = 'PAUSED'",
            (utc_now(), run_id),
        )
        conn.commit()


def resume_discovery_job(
    run_id: int,
    *,
    db_path: Path | None = None,
    search_fn: Callable[[str, str], list[SearchHit]] | None = None,
    delay_seconds: float | None = None,
    run_in_background: bool = True,
) -> None:
    settings = get_settings()
    resolved_db = db_path or settings.database_path
    with get_connection(resolved_db) as conn:
        ensure_phase6_schema(conn)
        row = conn.execute("SELECT status FROM discovery_runs WHERE id = ?", (run_id,)).fetchone()
        if not row or row["status"] != "PAUSED":
            raise RuntimeError(f"Discovery run #{run_id} is not PAUSED.")
        conn.execute("UPDATE discovery_runs SET status = 'RUNNING' WHERE id = ?", (run_id,))
        conn.execute(
            "UPDATE discovery_job_state SET control_signal = 'RUN', updated_at = ? WHERE run_id = ?",
            (utc_now(), run_id),
        )
        conn.commit()

    delay = settings.crawl_delay_seconds if delay_seconds is None else delay_seconds
    if run_in_background:
        t = threading.Thread(
            target=_execute_resumable_job,
            args=(run_id, resolved_db, search_fn, delay),
            daemon=True,
        )
        t.start()
    else:
        _execute_resumable_job(run_id, resolved_db, search_fn, delay)
