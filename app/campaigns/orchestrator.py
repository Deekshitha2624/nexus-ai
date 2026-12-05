from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any, Callable

from app.agents.ollama_client import OllamaClient
from app.campaigns.models import CampaignCreateRequest
from app.campaigns.schema import ensure_v2_schema
from app.config import get_settings
from app.database import get_connection, init_db, utc_now
from app.discovery.deduplicator import infer_company_name_from_result, normalize_company_name
from app.discovery.duckduckgo import DuckDuckGoDiscovery, SearchHit
from app.discovery.identity_validator import validate_company_identity
from app.discovery.query_builder import build_discovery_queries
from app.discovery.runner import _upsert_company_from_hit
from app.intelligence.qualifier_v2 import classify_business_model_and_qualify
from app.outreach.email_generator import (
    find_eligible_contact_for_company,
    generate_personalized_draft_for_company,
)
from app.research.crawler import WebsiteCrawler
from app.research.runner import research_single_company
from app.signals.detector import collect_company_signals

_CAMPAIGN_LOCK = threading.Lock()


def create_campaign(conn: Any, req: CampaignCreateRequest) -> dict[str, Any]:
    ensure_v2_schema(conn)
    now = utc_now()
    cur = conn.execute(
        """
        INSERT INTO campaigns (
            name, status, target_lead_count, min_score, max_discovery_attempts,
            max_pages_per_company, require_contact, control_signal, created_at, updated_at
        ) VALUES (?, 'CREATED', ?, ?, ?, ?, ?, 'RUN', ?, ?)
        """,
        (
            req.name.strip(),
            req.target_lead_count,
            req.min_score,
            req.max_discovery_attempts,
            req.max_pages_per_company,
            1 if req.require_contact else 0,
            now,
            now,
        ),
    )
    campaign_id = int(cur.lastrowid)
    conn.execute(
        """
        INSERT INTO campaign_configurations (
            campaign_id, countries_json, industries_json, min_employees, max_employees,
            services_json, target_roles_json, outreach_settings_json, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            campaign_id,
            json.dumps(req.countries),
            json.dumps(req.industries),
            req.min_employees,
            req.max_employees,
            json.dumps(req.services),
            json.dumps(req.target_roles),
            json.dumps(req.outreach_settings),
            now,
        ),
    )
    conn.execute(
        "INSERT INTO audit_logs (entity_type, entity_id, action, details_json, created_at) VALUES ('campaign', ?, 'CREATED', ?, ?)",
        (campaign_id, json.dumps({"target_lead_count": req.target_lead_count}), now),
    )
    conn.commit()
    return get_campaign(conn, campaign_id)  # type: ignore[return-value]


def get_campaign(conn: Any, campaign_id: int) -> dict[str, Any] | None:
    ensure_v2_schema(conn)
    row = conn.execute("SELECT * FROM campaigns WHERE id = ?", (campaign_id,)).fetchone()
    if not row:
        return None
    cfg = conn.execute("SELECT * FROM campaign_configurations WHERE campaign_id = ?", (campaign_id,)).fetchone()
    data = dict(row)
    if cfg:
        data["configuration"] = {
            "countries": json.loads(cfg["countries_json"]),
            "industries": json.loads(cfg["industries_json"]),
            "min_employees": cfg["min_employees"],
            "max_employees": cfg["max_employees"],
            "services": json.loads(cfg["services_json"]),
            "target_roles": json.loads(cfg["target_roles_json"]),
            "outreach_settings": json.loads(cfg["outreach_settings_json"]),
        }
    return data


def _refresh_campaign_counters(conn: Any, campaign_id: int) -> dict[str, int]:
    rows = conn.execute(
        """
        SELECT cc.stage, cc.status, cc.is_new_discovery, c.research_status,
               ls.total_score, ls.classification, camp.min_score
        FROM campaign_companies cc
        JOIN companies c ON c.id = cc.company_id
        JOIN campaigns camp ON camp.id = cc.campaign_id
        LEFT JOIN lead_scores ls ON ls.company_id = c.id
        WHERE cc.campaign_id = ?
        """,
        (campaign_id,),
    ).fetchall()

    discovered = sum(1 for r in rows if r["is_new_discovery"] == 1)
    researched = sum(1 for r in rows if r["research_status"] == "RESEARCHED")
    qualified = sum(
        1
        for r in rows
        if r["total_score"] is not None
        and int(r["total_score"]) >= int(r["min_score"])
        and r["classification"] in ("HIGH PRIORITY", "POTENTIAL")
    )
    rejected = sum(1 for r in rows if r["classification"] == "LOW PRIORITY")
    review = sum(1 for r in rows if r["classification"] == "REVIEW")

    no_contact = conn.execute(
        """
        SELECT COUNT(*) FROM campaign_companies cc
        WHERE cc.campaign_id = ?
          AND NOT EXISTS (
              SELECT 1 FROM contacts ct
              WHERE ct.company_id = cc.company_id AND ct.email IS NOT NULL AND TRIM(ct.email) != ''
          )
        """,
        (campaign_id,),
    ).fetchone()[0]

    conn.execute(
        """
        UPDATE campaigns
        SET companies_discovered = ?, companies_researched = ?,
            qualified_leads_count = ?, rejected_count = ?,
            review_count = ?, no_contact_count = ?, updated_at = ?
        WHERE id = ?
        """,
        (discovered, researched, qualified, rejected, review, no_contact, utc_now(), campaign_id),
    )
    conn.commit()
    return {
        "companies_discovered": discovered,
        "companies_researched": researched,
        "qualified_leads_count": qualified,
        "rejected_count": rejected,
        "review_count": review,
        "no_contact_count": no_contact,
    }


def _execute_campaign(
    campaign_id: int,
    db_path: Path,
    *,
    search_fn: Callable[[str, str], list[SearchHit]] | None = None,
    ollama_client: OllamaClient | None = None,
    crawler: WebsiteCrawler | None = None,
    delay_seconds: float | None = None,
    skip_network_research: bool = False,
) -> None:
    settings = get_settings()
    delay = settings.crawl_delay_seconds if delay_seconds is None else delay_seconds
    ddg = DuckDuckGoDiscovery(delay_seconds=delay, timeout_seconds=int(settings.http_timeout_seconds))
    active_ollama = ollama_client or OllamaClient(settings)

    with get_connection(db_path) as conn:
        camp = get_campaign(conn, campaign_id)
        if not camp:
            return
        cfg = camp["configuration"]
        target_count = int(camp["target_lead_count"])
        min_score = int(camp["min_score"])
        max_attempts = int(camp["max_discovery_attempts"])
        max_pages = int(camp["max_pages_per_company"])
        active_crawler = crawler or WebsiteCrawler(
            max_pages=max_pages,
            timeout_seconds=settings.http_timeout_seconds,
            crawl_delay_seconds=delay,
        )

        # Ensure a discovery_run row exists for discovery_results FK
        dr_cur = conn.execute(
            """
            INSERT INTO discovery_runs (
                status, target_countries, target_industries, target_services,
                min_employees, max_employees, max_companies, started_at
            ) VALUES ('RUNNING', ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                json.dumps(cfg["countries"]),
                json.dumps(cfg["industries"]),
                json.dumps(cfg["services"]),
                cfg["min_employees"],
                cfg["max_employees"],
                target_count,
                utc_now(),
            ),
        )
        run_id = int(dr_cur.lastrowid)
        conn.commit()

    queries = build_discovery_queries(
        cfg["countries"],
        cfg["industries"],
        max_queries=max_attempts,
    )

    completion_reason = "Campaign finished."
    attempts_used = 0

    for idx, dq in enumerate(queries):
        with get_connection(db_path) as conn:
            ctrl = conn.execute("SELECT control_signal FROM campaigns WHERE id = ?", (campaign_id,)).fetchone()
            sig = ctrl["control_signal"] if ctrl else "CANCEL"
            if sig == "PAUSE":
                conn.execute("UPDATE campaigns SET status = 'PAUSED', updated_at = ? WHERE id = ?", (utc_now(), campaign_id))
                conn.execute("UPDATE discovery_runs SET status = 'PAUSED' WHERE id = ?", (run_id,))
                conn.commit()
                return
            if sig == "CANCEL":
                conn.execute(
                    "UPDATE campaigns SET status = 'CANCELLED', completion_reason = 'Cancelled by user.', finished_at = ?, updated_at = ? WHERE id = ?",
                    (utc_now(), utc_now(), campaign_id),
                )
                conn.execute("UPDATE discovery_runs SET status = 'STOPPED', finished_at = ? WHERE id = ?", (utc_now(), run_id))
                conn.commit()
                return
            counters = _refresh_campaign_counters(conn, campaign_id)
            if counters["qualified_leads_count"] >= target_count:
                completion_reason = f"Target of {target_count} qualified leads reached."
                break

        if idx > 0 and delay > 0:
            time.sleep(delay)
        attempts_used += 1

        try:
            region = "in-en" if dq.country_code == "IN" else "wt-wt"
            hits = search_fn(dq.query, region) if search_fn is not None else ddg.search_query(dq.query, max_results=8, region=region)
        except Exception as exc:
            with get_connection(db_path) as conn:
                conn.execute(
                    "INSERT INTO source_usage_logs (run_id, source_name, action, query_or_url, status, records_returned, error_message, logged_at) VALUES (?, 'duckduckgo', 'search', ?, 'ERROR', 0, ?, ?)",
                    (run_id, dq.query, str(exc), utc_now()),
                )
                conn.commit()
            continue

        for hit in hits:
            with get_connection(db_path) as conn:
                ctrl = conn.execute("SELECT control_signal FROM campaigns WHERE id = ?", (campaign_id,)).fetchone()
                if ctrl and ctrl["control_signal"] in ("PAUSE", "CANCEL"):
                    break

                existing = conn.execute(
                    "SELECT id FROM companies WHERE official_domain = ? OR (normalized_name = ? AND country = ?)",
                    (
                        hit.domain,
                        normalize_company_name(infer_company_name_from_result(hit.title, hit.domain)) or hit.domain.split(".")[0],
                        dq.country_code,
                    ),
                ).fetchone()
                if existing:
                    # Existing company in DB: do NOT count as a new discovery
                    continue

                company_id = _upsert_company_from_hit(conn, hit, dq, run_id)
                conn.execute(
                    """
                    INSERT OR IGNORE INTO campaign_companies (
                        campaign_id, company_id, stage, status, is_new_discovery, updated_at
                    ) VALUES (?, ?, 'DISCOVERED', 'IN_PROGRESS', 1, ?)
                    """,
                    (campaign_id, company_id, utc_now()),
                )
                conn.commit()

                try:
                    if not skip_network_research:
                        row = conn.execute("SELECT * FROM companies WHERE id = ?", (company_id,)).fetchone()
                        validate_company_identity(conn, row, timeout_seconds=settings.http_timeout_seconds)
                        conn.execute(
                            "UPDATE campaign_companies SET stage = 'IDENTITY_VALIDATED', updated_at = ? WHERE campaign_id = ? AND company_id = ?",
                            (utc_now(), campaign_id, company_id),
                        )

                        row = conn.execute("SELECT * FROM companies WHERE id = ?", (company_id,)).fetchone()
                        research_single_company(conn, row, active_crawler)
                        conn.execute(
                            "UPDATE campaign_companies SET stage = 'RESEARCHED', updated_at = ? WHERE campaign_id = ? AND company_id = ?",
                            (utc_now(), campaign_id, company_id),
                        )

                        row = conn.execute("SELECT * FROM companies WHERE id = ?", (company_id,)).fetchone()
                        collect_company_signals(conn, row, active_crawler, timeout_seconds=settings.http_timeout_seconds)
                        conn.execute(
                            "UPDATE campaign_companies SET stage = 'SIGNALS_DETECTED', updated_at = ? WHERE campaign_id = ? AND company_id = ?",
                            (utc_now(), campaign_id, company_id),
                        )

                    qual = classify_business_model_and_qualify(
                        conn,
                        company_id,
                        min_score=min_score,
                        ollama_client=active_ollama,
                        max_text_chars=settings.max_text_length_per_llm_call,
                    )
                    conn.execute(
                        "UPDATE campaign_companies SET stage = 'QUALIFIED', status = 'COMPLETED', updated_at = ? WHERE campaign_id = ? AND company_id = ?",
                        (utc_now(), campaign_id, company_id),
                    )
                    conn.commit()

                    if qual["qualified"]:
                        contact = find_eligible_contact_for_company(conn, company_id)
                        if contact:
                            generate_personalized_draft_for_company(
                                conn,
                                campaign_id=campaign_id,
                                company_id=company_id,
                                ollama_client=active_ollama,
                            )
                            conn.execute(
                                "UPDATE campaign_companies SET stage = 'DRAFT_GENERATED', updated_at = ? WHERE campaign_id = ? AND company_id = ?",
                                (utc_now(), campaign_id, company_id),
                            )
                            conn.commit()
                except Exception as comp_exc:
                    conn.execute(
                        "UPDATE campaign_companies SET status = 'FAILED', failure_reason = ?, updated_at = ? WHERE campaign_id = ? AND company_id = ?",
                        (str(comp_exc), utc_now(), campaign_id, company_id),
                    )
                    conn.commit()

                counters = _refresh_campaign_counters(conn, campaign_id)
                if counters["qualified_leads_count"] >= target_count:
                    completion_reason = f"Target of {target_count} qualified leads reached."
                    break

    with get_connection(db_path) as conn:
        counters = _refresh_campaign_counters(conn, campaign_id)
        ctrl_row = conn.execute("SELECT control_signal, status FROM campaigns WHERE id = ?", (campaign_id,)).fetchone()
        if ctrl_row and ctrl_row["status"] in ("PAUSED", "CANCELLED"):
            return
        if counters["qualified_leads_count"] >= target_count:
            final_status = "COMPLETED"
        else:
            final_status = "PARTIALLY_COMPLETED"
            completion_reason = (
                f"Reached discovery attempt limit ({attempts_used}/{max_attempts}); "
                f"found {counters['qualified_leads_count']} qualified leads out of target {target_count}."
            )
        now = utc_now()
        conn.execute(
            "UPDATE campaigns SET status = ?, completion_reason = ?, finished_at = ?, updated_at = ? WHERE id = ?",
            (final_status, completion_reason, now, now, campaign_id),
        )
        conn.execute(
            "UPDATE discovery_runs SET status = 'COMPLETED', companies_discovered = ?, finished_at = ? WHERE id = ?",
            (counters["companies_discovered"], now, run_id),
        )
        conn.commit()


def start_campaign_run(
    campaign_id: int,
    *,
    db_path: Path | None = None,
    run_in_background: bool = True,
    search_fn: Callable[[str, str], list[SearchHit]] | None = None,
    ollama_client: OllamaClient | None = None,
    crawler: WebsiteCrawler | None = None,
    delay_seconds: float | None = None,
    skip_network_research: bool = False,
) -> dict[str, Any]:
    resolved_db = init_db(db_path or get_settings().database_path)
    with _CAMPAIGN_LOCK:
        with get_connection(resolved_db) as conn:
            ensure_v2_schema(conn)
            camp = get_campaign(conn, campaign_id)
            if not camp:
                raise KeyError(f"Campaign {campaign_id} not found")
            if camp["status"] == "RUNNING":
                raise RuntimeError(f"Campaign {campaign_id} is already RUNNING")
            now = utc_now()
            conn.execute(
                "UPDATE campaigns SET status = 'RUNNING', control_signal = 'RUN', started_at = COALESCE(started_at, ?), updated_at = ? WHERE id = ?",
                (now, now, campaign_id),
            )
            conn.commit()

    kwargs = {
        "search_fn": search_fn,
        "ollama_client": ollama_client,
        "crawler": crawler,
        "delay_seconds": delay_seconds,
        "skip_network_research": skip_network_research,
    }
    if run_in_background:
        t = threading.Thread(target=_execute_campaign, args=(campaign_id, resolved_db), kwargs=kwargs, daemon=True)
        t.start()
    else:
        _execute_campaign(campaign_id, resolved_db, **kwargs)

    with get_connection(resolved_db) as conn:
        return get_campaign(conn, campaign_id)  # type: ignore[return-value]


def pause_campaign(conn: Any, campaign_id: int) -> dict[str, Any]:
    ensure_v2_schema(conn)
    camp = get_campaign(conn, campaign_id)
    if not camp:
        raise KeyError(f"Campaign {campaign_id} not found")
    conn.execute("UPDATE campaigns SET control_signal = 'PAUSE', updated_at = ? WHERE id = ?", (utc_now(), campaign_id))
    conn.commit()
    return get_campaign(conn, campaign_id)  # type: ignore[return-value]


def cancel_campaign(conn: Any, campaign_id: int) -> dict[str, Any]:
    ensure_v2_schema(conn)
    camp = get_campaign(conn, campaign_id)
    if not camp:
        raise KeyError(f"Campaign {campaign_id} not found")
    now = utc_now()
    conn.execute(
        "UPDATE campaigns SET control_signal = 'CANCEL', status = CASE WHEN status IN ('CREATED', 'PAUSED') THEN 'CANCELLED' ELSE status END, finished_at = CASE WHEN status IN ('CREATED', 'PAUSED') THEN ? ELSE finished_at END, updated_at = ? WHERE id = ?",
        (now, now, campaign_id),
    )
    conn.commit()
    return get_campaign(conn, campaign_id)  # type: ignore[return-value]
