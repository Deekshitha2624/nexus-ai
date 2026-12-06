from __future__ import annotations

import base64
import json
import os
import re
from email.message import EmailMessage
from pathlib import Path
from typing import Any

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build

from app.config import BASE_DIR
from app.database import utc_now

GMAIL_SCOPES = [
    "https://www.googleapis.com/auth/gmail.send",
    "https://www.googleapis.com/auth/gmail.readonly",
]

EMAIL_SYNTAX_RE = re.compile(r"^[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}$")
ELIGIBLE_EMAIL_STATUSES = {"PUBLICLY_LISTED", "FORMAT_VALID", "DOMAIN_CHECKED", "MAILBOX_VERIFIED"}


def _get_secrets_paths() -> tuple[Path, Path]:
    client_file = BASE_DIR / os.getenv("GMAIL_CLIENT_SECRETS_FILE", "secrets/gmail_client_secret.json")
    token_file = BASE_DIR / os.getenv("GMAIL_TOKEN_FILE", "secrets/gmail_token.json")
    return client_file, token_file


def get_gmail_status(conn: Any) -> dict[str, Any]:
    client_file, token_file = _get_secrets_paths()
    row = conn.execute("SELECT * FROM gmail_connections ORDER BY id DESC LIMIT 1").fetchone()
    return {
        "connected": bool(row and row["status"] == "CONNECTED" and token_file.exists()),
        "status": row["status"] if row else "DISCONNECTED",
        "email_address": row["email_address"] if row else None,
        "client_secrets_configured": client_file.exists(),
        "token_present": token_file.exists(),
        "scopes": json.loads(row["scopes_json"]) if row and row["scopes_json"] else GMAIL_SCOPES,
        "last_checked_at": row["last_checked_at"] if row else None,
        "last_error": row["last_error"] if row else None,
    }


def _load_credentials() -> Credentials | None:
    _client_file, token_file = _get_secrets_paths()
    if not token_file.exists():
        return None
    creds = Credentials.from_authorized_user_file(str(token_file), GMAIL_SCOPES)
    if creds and creds.expired and creds.refresh_token:
        creds.refresh(Request())
        token_file.write_text(creds.to_json(), encoding="utf-8")
    return creds if creds and creds.valid else None


def build_gmail_service() -> Any:
    creds = _load_credentials()
    if not creds:
        raise RuntimeError("Gmail is not connected. Run POST /api/gmail/connect first.")
    return build("gmail", "v1", credentials=creds, cache_discovery=False)


def connect_gmail(conn: Any, *, service: Any = None) -> dict[str, Any]:
    client_file, token_file = _get_secrets_paths()
    now = utc_now()

    if service is None:
        creds = _load_credentials()
        if not creds:
            if not client_file.exists():
                msg = (
                    f"Missing Gmail OAuth client secrets at {client_file}. "
                    "Download Desktop App OAuth credentials JSON from Google Cloud Console and place it there."
                )
                conn.execute(
                    """
                    INSERT INTO gmail_connections (status, token_path, last_checked_at, last_error)
                    VALUES ('ERROR', ?, ?, ?)
                    """,
                    (str(token_file), now, msg),
                )
                conn.commit()
                raise FileNotFoundError(msg)
            flow = InstalledAppFlow.from_client_secrets_file(str(client_file), GMAIL_SCOPES)
            creds = flow.run_local_server(port=0)
            token_file.parent.mkdir(parents=True, exist_ok=True)
            token_file.write_text(creds.to_json(), encoding="utf-8")
        service = build("gmail", "v1", credentials=creds, cache_discovery=False)

    profile = service.users().getProfile(userId="me").execute()
    email_addr = profile.get("emailAddress")
    conn.execute("DELETE FROM gmail_connections")
    conn.execute(
        """
        INSERT INTO gmail_connections (
            email_address, status, scopes_json, token_path,
            connected_at, last_checked_at, last_error
        ) VALUES (?, 'CONNECTED', ?, ?, ?, ?, NULL)
        """,
        (email_addr, json.dumps(GMAIL_SCOPES), str(token_file), now, now),
    )
    conn.commit()
    return get_gmail_status(conn)


def disconnect_gmail(conn: Any) -> dict[str, Any]:
    _client_file, token_file = _get_secrets_paths()
    if token_file.exists():
        token_file.unlink()
    now = utc_now()
    conn.execute("DELETE FROM gmail_connections")
    conn.execute(
        """
        INSERT INTO gmail_connections (status, token_path, last_checked_at)
        VALUES ('DISCONNECTED', ?, ?)
        """,
        (str(token_file), now),
    )
    conn.commit()
    return get_gmail_status(conn)


def create_mime_raw(*, to_email: str, subject: str, body: str, sender_email: str | None = None) -> str:
    msg = EmailMessage()
    msg["To"] = to_email
    if sender_email:
        msg["From"] = sender_email
    msg["Subject"] = subject
    msg.set_content(body)
    return base64.urlsafe_b64encode(msg.as_bytes()).decode("utf-8")


def send_approved_drafts(
    conn: Any,
    *,
    campaign_id: int | None = None,
    service: Any = None,
) -> dict[str, Any]:
    from app.outreach.warmup import effective_daily_cap

    daily_limit = effective_daily_cap(conn)["cap"]
    today_prefix = utc_now()[:10]
    sent_today = conn.execute(
        "SELECT COUNT(*) FROM outreach_messages WHERE status = 'SENT' AND sent_at LIKE ?",
        (f"{today_prefix}%",),
    ).fetchone()[0]

    if sent_today >= daily_limit:
        return {"sent": 0, "failed": 0, "skipped": 0, "reason": f"Daily send limit ({daily_limit}) reached."}

    query = "SELECT * FROM email_drafts WHERE status = 'APPROVED'"
    params: list[Any] = []
    if campaign_id is not None:
        query += " AND campaign_id = ?"
        params.append(campaign_id)
    query += " ORDER BY id ASC"
    drafts = conn.execute(query, params).fetchall()

    if not drafts:
        return {"sent": 0, "failed": 0, "skipped": 0, "reason": "No APPROVED drafts to send."}

    gmail = service or build_gmail_service()
    conn_row = conn.execute("SELECT email_address FROM gmail_connections WHERE status = 'CONNECTED' ORDER BY id DESC LIMIT 1").fetchone()
    sender_email = conn_row["email_address"] if conn_row else None

    sent_count = 0
    failed_count = 0
    skipped_count = 0
    results: list[dict[str, Any]] = []

    for draft in drafts:
        if sent_today + sent_count >= daily_limit:
            skipped_count += 1
            continue

        draft_id = int(draft["id"])
        recipient = draft["recipient_email"].strip().lower()

        # 1. Valid email syntax check
        if not EMAIL_SYNTAX_RE.match(recipient):
            failed_count += 1
            conn.execute("UPDATE email_drafts SET status = 'FAILED', updated_at = ? WHERE id = ?", (utc_now(), draft_id))
            conn.commit()
            results.append({"draft_id": draft_id, "status": "FAILED", "error": f"Invalid email syntax: {recipient}"})
            continue

        # 2. Eligible contact status & non-suppressed contact check
        if draft["contact_id"]:
            ct_row = conn.execute(
                "SELECT email_status, is_suppressed FROM contacts WHERE id = ?",
                (draft["contact_id"],),
            ).fetchone()
            if ct_row:
                if ct_row["is_suppressed"]:
                    skipped_count += 1
                    results.append({"draft_id": draft_id, "status": "SUPPRESSED", "reason": "Contact marked suppressed"})
                    continue
                if ct_row["email_status"] not in ELIGIBLE_EMAIL_STATUSES:
                    skipped_count += 1
                    results.append({"draft_id": draft_id, "status": "SKIPPED_INELIGIBLE", "reason": f"Contact status: {ct_row['email_status']}"})
                    continue

        # 3. Prevent duplicate sends
        already_sent = conn.execute(
            "SELECT id FROM outreach_messages WHERE (draft_id = ? OR (campaign_id IS ? AND recipient_email = ?)) AND status IN ('SENT', 'REPLIED')",
            (draft_id, draft["campaign_id"], recipient),
        ).fetchone()
        if already_sent:
            skipped_count += 1
            results.append({"draft_id": draft_id, "status": "SKIPPED_DUPLICATE"})
            continue

        # Enforce suppression list
        suppressed = conn.execute(
            "SELECT reason FROM suppression_records WHERE LOWER(email) = ?", (recipient,)
        ).fetchone()
        if suppressed:
            skipped_count += 1
            conn.execute("UPDATE email_drafts SET status = 'CANCELLED', updated_at = ? WHERE id = ?", (utc_now(), draft_id))
            conn.commit()
            results.append({"draft_id": draft_id, "status": "SUPPRESSED", "reason": suppressed["reason"]})
            continue

        now = utc_now()
        try:
            raw = create_mime_raw(
                to_email=recipient,
                subject=draft["subject"],
                body=draft["body"],
                sender_email=sender_email,
            )
            sent_resp = gmail.users().messages().send(userId="me", body={"raw": raw}).execute()
            msg_id = sent_resp.get("id")
            thread_id = sent_resp.get("threadId")

            conn.execute(
                "UPDATE email_drafts SET status = 'SENT', updated_at = ? WHERE id = ?",
                (now, draft_id),
            )
            conn.execute(
                """
                INSERT INTO outreach_messages (
                    draft_id, campaign_id, company_id, contact_id, recipient_email,
                    subject, gmail_message_id, gmail_thread_id, status, sent_at,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'SENT', ?, ?, ?)
                ON CONFLICT(draft_id) DO UPDATE SET
                    gmail_message_id = excluded.gmail_message_id,
                    gmail_thread_id = excluded.gmail_thread_id,
                    status = 'SENT',
                    sent_at = excluded.sent_at,
                    last_error = NULL,
                    updated_at = excluded.updated_at
                """,
                (
                    draft_id,
                    draft["campaign_id"],
                    draft["company_id"],
                    draft["contact_id"],
                    recipient,
                    draft["subject"],
                    msg_id,
                    thread_id,
                    now,
                    now,
                    now,
                ),
            )
            conn.commit()
            sent_count += 1
            results.append({"draft_id": draft_id, "status": "SENT", "gmail_message_id": msg_id})
        except Exception as exc:
            failed_count += 1
            conn.execute("UPDATE email_drafts SET status = 'FAILED', updated_at = ? WHERE id = ?", (now, draft_id))
            conn.execute(
                """
                INSERT INTO outreach_messages (
                    draft_id, campaign_id, company_id, contact_id, recipient_email,
                    subject, status, last_error, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, 'FAILED', ?, ?, ?)
                ON CONFLICT(draft_id) DO UPDATE SET
                    status = 'FAILED',
                    last_error = excluded.last_error,
                    updated_at = excluded.updated_at
                """,
                (
                    draft_id,
                    draft["campaign_id"],
                    draft["company_id"],
                    draft["contact_id"],
                    recipient,
                    draft["subject"],
                    str(exc),
                    now,
                    now,
                ),
            )
            conn.commit()
            results.append({"draft_id": draft_id, "status": "FAILED", "error": str(exc)})

    return {"sent": sent_count, "failed": failed_count, "skipped": skipped_count, "results": results}


def sync_gmail_replies(conn: Any, *, service: Any = None) -> dict[str, Any]:
    gmail = service or build_gmail_service()
    conn_row = conn.execute("SELECT email_address FROM gmail_connections WHERE status = 'CONNECTED' ORDER BY id DESC LIMIT 1").fetchone()
    my_email = (conn_row["email_address"] or "").lower() if conn_row else ""

    rows = conn.execute(
        "SELECT * FROM outreach_messages WHERE status = 'SENT' AND gmail_thread_id IS NOT NULL"
    ).fetchall()

    replied = 0
    bounced = 0
    checked = 0
    now = utc_now()

    for row in rows:
        checked += 1
        thread = gmail.users().threads().get(userId="me", id=row["gmail_thread_id"]).execute()
        messages = thread.get("messages") or []
        for msg in messages:
            if msg.get("id") == row["gmail_message_id"]:
                continue
            headers = {
                h["name"].lower(): h["value"]
                for h in ((msg.get("payload") or {}).get("headers") or [])
                if "name" in h and "value" in h
            }
            sender = headers.get("from", "").lower()
            if my_email and my_email in sender:
                continue

            snippet = (msg.get("snippet") or "")[:300]
            if "mailer-daemon" in sender or "postmaster" in sender or "delivery status notification" in snippet.lower():
                conn.execute(
                    """
                    UPDATE outreach_messages
                    SET status = 'BOUNCED', reply_status = 'BOUNCED', reply_timestamp = ?,
                        reply_snippet = ?, follow_up_eligible = 0, updated_at = ?
                    WHERE id = ?
                    """,
                    (now, snippet, now, row["id"]),
                )
                conn.execute(
                    "INSERT OR IGNORE INTO suppression_records (email, reason, source, created_at) VALUES (?, 'BOUNCED', 'gmail_sync', ?)",
                    (row["recipient_email"].lower(), now),
                )
                bounced += 1
            else:
                is_unsub = "unsubscribe" in snippet.lower()
                new_status = "UNSUBSCRIBED" if is_unsub else "REPLIED"
                conn.execute(
                    """
                    UPDATE outreach_messages
                    SET status = ?, reply_status = ?, reply_timestamp = ?,
                        reply_snippet = ?, follow_up_eligible = 0, updated_at = ?
                    WHERE id = ?
                    """,
                    (new_status, new_status, now, snippet, now, row["id"]),
                )
                if is_unsub:
                    conn.execute(
                        "INSERT OR IGNORE INTO suppression_records (email, reason, source, created_at) VALUES (?, 'UNSUBSCRIBED', 'gmail_reply', ?)",
                        (row["recipient_email"].lower(), now),
                    )
                replied += 1
            conn.commit()
            break

    return {"checked": checked, "replied": replied, "bounced": bounced}
