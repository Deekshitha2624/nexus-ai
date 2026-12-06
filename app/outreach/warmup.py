"""Sending warm-up. A new sender ramps up instead of starting at full volume.

Cap = min(GMAIL_DAILY_SEND_LIMIT, 20 + 10 * days_since_first_send).
Day 0 is 20 emails, day 1 is 30, and so on, up to your configured limit.
"""

from __future__ import annotations

import os
from datetime import date, datetime, timezone
from typing import Any

START_CAP = 20
STEP = 10


def configured_limit() -> int:
    return max(0, int(os.getenv("GMAIL_DAILY_SEND_LIMIT", "50")))


def effective_daily_cap(conn: Any, today: date | None = None) -> dict[str, Any]:
    today = today or datetime.now(timezone.utc).date()
    first = conn.execute("SELECT MIN(sent_at) AS first FROM outreach_messages WHERE sent_at IS NOT NULL").fetchone()["first"]
    days_active = 0
    if first:
        days_active = max(0, (today - date.fromisoformat(first[:10])).days)
    ramp = START_CAP + STEP * days_active
    base = configured_limit()
    cap = min(base, ramp)
    sent_today = conn.execute(
        "SELECT COUNT(*) FROM outreach_messages WHERE sent_at LIKE ?", (f"{today.isoformat()}%",)
    ).fetchone()[0]
    return {
        "cap": cap,
        "configured_limit": base,
        "warmup_ramp": ramp,
        "days_active": days_active,
        "sent_today": sent_today,
        "remaining": max(0, cap - sent_today),
    }
