"""Email checks before anything is drafted or sent.

Statuses:
  INVALID_SYNTAX - not a well-formed address
  NO_MX          - the domain has no mail server (sending would bounce)
  MX_OK          - the domain accepts mail (does NOT prove the mailbox exists)
  DNS_UNKNOWN    - the DNS lookup failed; treated as not sendable

Results are cached for 30 days in email_validations.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import Any

from app.database import utc_now

EMAIL_RE = re.compile(r"^[a-z0-9._%+-]+@[a-z0-9-]+(\.[a-z0-9-]+)+$")
ROLE_LOCALPARTS = {
    "info", "hello", "contact", "sales", "support", "admin", "careers", "hr",
    "press", "team", "office", "enquiries", "inquiries", "help", "billing",
}
CACHE_DAYS = 30
SENDABLE = {"MX_OK"}

DDL = """
CREATE TABLE IF NOT EXISTS email_validations (
    email TEXT PRIMARY KEY,
    status TEXT NOT NULL,
    role_account INTEGER NOT NULL DEFAULT 0,
    checked_at TEXT NOT NULL
);
"""


def ensure_email_schema(conn: Any) -> None:
    conn.executescript(DDL)


def mx_lookup(domain: str) -> str:
    """Live DNS lookup. Returns MX_OK, NO_MX or DNS_UNKNOWN."""
    try:
        import dns.exception
        import dns.resolver

        answers = dns.resolver.resolve(domain, "MX", lifetime=5)
        return "MX_OK" if len(answers) else "NO_MX"
    except ImportError:
        return "DNS_UNKNOWN"
    except Exception as exc:  # NXDOMAIN, NoAnswer, timeouts, offline
        name = type(exc).__name__
        if name in ("NXDOMAIN", "NoAnswer", "NoNameservers"):
            return "NO_MX"
        return "DNS_UNKNOWN"


def _fresh(checked_at: str) -> bool:
    try:
        when = datetime.fromisoformat(checked_at)
    except ValueError:
        return False
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return datetime.now(timezone.utc) - when < timedelta(days=CACHE_DAYS)


def validate_email(conn: Any, email: str | None) -> dict[str, Any]:
    ensure_email_schema(conn)
    address = (email or "").strip().lower()
    if not EMAIL_RE.match(address) or len(address) > 254:
        return {"email": address, "status": "INVALID_SYNTAX", "role_account": False, "cached": False}

    cached = conn.execute("SELECT status, role_account, checked_at FROM email_validations WHERE email = ?", (address,)).fetchone()
    if cached and _fresh(cached["checked_at"]):
        return {"email": address, "status": cached["status"], "role_account": bool(cached["role_account"]), "cached": True}

    local, domain = address.split("@", 1)
    status = mx_lookup(domain)
    role = local in ROLE_LOCALPARTS
    conn.execute(
        """
        INSERT INTO email_validations (email, status, role_account, checked_at) VALUES (?, ?, ?, ?)
        ON CONFLICT(email) DO UPDATE SET status = excluded.status, role_account = excluded.role_account, checked_at = excluded.checked_at
        """,
        (address, status, int(role), utc_now()),
    )
    conn.commit()
    return {"email": address, "status": status, "role_account": role, "cached": False}


def is_sendable(result: dict[str, Any]) -> bool:
    return result["status"] in SENDABLE
