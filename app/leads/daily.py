"""Daily pipeline report: objectives, measured results and the reasons for any shortfall."""

from __future__ import annotations

import os
from typing import Any

from app.discovery.queue import local_day
from app.leads.verification import evaluate_leads
from app.outreach.warmup import effective_daily_cap


def daily_candidate_target() -> int:
    return max(0, int(os.getenv("PIPELINE_DAILY_CANDIDATES", "300")))


def daily_report(conn: Any, *, day: str | None = None, min_score: int = 60) -> dict[str, Any]:
    day = day or local_day()
    events = {
        r["event"]: r["n"]
        for r in conn.execute("SELECT event, COUNT(*) AS n FROM pipeline_events WHERE day = ? GROUP BY event", (day,)).fetchall()
    }
    reasons = [
        {"reason": r["reason"], "count": r["n"]}
        for r in conn.execute(
            "SELECT reason, COUNT(*) AS n FROM pipeline_events WHERE day = ? AND event = 'REJECTED' AND reason IS NOT NULL GROUP BY reason ORDER BY n DESC",
            (day,),
        ).fetchall()
    ]
    queue = {
        r["status"]: r["n"]
        for r in conn.execute("SELECT status, COUNT(*) AS n FROM discovery_queue GROUP BY status").fetchall()
    }

    queue_company_ids = {
        r["company_id"]
        for r in conn.execute("SELECT company_id FROM discovery_queue WHERE company_id IS NOT NULL").fetchall()
    }
    tiers = {"VERIFIED": 0, "LIKELY": 0, "UNVERIFIED": 0}
    contact_ready = 0
    for lead in evaluate_leads(conn, min_score=min_score):
        if lead["id"] in queue_company_ids:
            tiers[lead["tier"]] += 1
            contact_ready += 1 if lead["contact_ready"] else 0

    cap = effective_daily_cap(conn)
    target = daily_candidate_target()
    added = events.get("ADDED", 0)
    seen = added + events.get("KNOWN_COMPANY", 0) + events.get("DUPLICATE_IN_QUEUE", 0) + events.get("REJECTED", 0)
    waiting = queue.get("QUEUED", 0)

    if added >= target:
        discovery_note = f"Target met: {added} new candidates today."
        discovery_status = "ON_TRACK"
    else:
        top = reasons[0]["reason"] if reasons else None
        discovery_note = (
            f"{added} new of {target}. Of {seen} candidates seen today, "
            f"{events.get('KNOWN_COMPANY', 0)} were already researched, "
            f"{events.get('DUPLICATE_IN_QUEUE', 0)} were already queued, "
            f"{events.get('REJECTED', 0)} were rejected"
            + (f" (most common: {top})." if top else ".")
            + " Sources are limited; add CSV imports or more query variety to close the gap."
        )
        discovery_status = "SHORT"

    processed = events.get("RESEARCHED", 0) + events.get("FAILED", 0)
    objectives = [
        {
            "key": "candidates_discovered",
            "label": "Unique new candidates",
            "target": target,
            "actual": added,
            "status": discovery_status,
            "note": discovery_note,
        },
        {
            "key": "researched",
            "label": "Candidates researched",
            "target": None,
            "actual": events.get("RESEARCHED", 0),
            "status": "PENDING" if waiting else "DONE",
            "note": f"{waiting} still queued; {events.get('FAILED', 0)} failed today (see error in queue).",
        },
        {
            "key": "verified",
            "label": "Verified leads (all time from queue)",
            "target": None,
            "actual": tiers["VERIFIED"],
            "status": "MEASURED",
            "note": "Measured from evidence. Not forced to a number.",
        },
        {
            "key": "likely",
            "label": "Likely leads (all time from queue)",
            "target": None,
            "actual": tiers["LIKELY"],
            "status": "MEASURED",
            "note": "Promising, but the name or other evidence is incomplete.",
        },
        {
            "key": "contact_ready",
            "label": "Contact-ready leads (all time from queue)",
            "target": None,
            "actual": contact_ready,
            "status": "MEASURED",
            "note": "Each has a publicly listed email on the company's own domain.",
        },
        {
            "key": "drafts",
            "label": "Drafts created today",
            "target": None,
            "actual": events.get("DRAFTED", 0),
            "status": "MEASURED",
            "note": "Only for contacts whose email passed MX validation.",
        },
        {
            "key": "emails_sent",
            "label": "Emails sent today",
            "target": cap["cap"],
            "actual": cap["sent_today"],
            "status": "CAPPED" if cap["remaining"] == 0 else "WITHIN_CAP",
            "note": f"Warm-up cap {cap['cap']} (ramp {cap['warmup_ramp']}, your limit {cap['configured_limit']}). Sending is approved-only.",
        },
    ]
    return {
        "day": day,
        "objectives": objectives,
        "queue": {"queued": waiting, "researched": queue.get("RESEARCHED", 0), "failed": queue.get("FAILED", 0)},
        "rejection_reasons": reasons,
        "events_today": events,
        "warmup": cap,
    }
