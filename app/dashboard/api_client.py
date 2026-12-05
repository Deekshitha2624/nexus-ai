from __future__ import annotations

import os
from typing import Any

import httpx


class APIError(RuntimeError):
    """Raised when the FastAPI backend is unreachable or returns an error."""


class NexusAPIClient:
    """Thin HTTP client connecting Streamlit to the FastAPI backend."""

    def __init__(self, base_url: str | None = None, timeout: float = 30.0) -> None:
        self.base_url = (base_url or os.getenv("NEXUS_API_URL", "http://127.0.0.1:8000")).rstrip("/")
        self.timeout = timeout

    def _request(self, method: str, path: str, *, json: dict[str, Any] | None = None) -> Any:
        url = f"{self.base_url}{path}"
        try:
            with httpx.Client(timeout=self.timeout) as client:
                resp = client.request(method, url, json=json)
        except httpx.ConnectError as exc:
            raise APIError(
                f"Cannot reach NEXUS AI FastAPI backend at {self.base_url}. "
                "Start it with `python run.py api`."
            ) from exc
        except Exception as exc:
            raise APIError(f"Request to {path} failed: {exc}") from exc

        if resp.status_code >= 400:
            detail = ""
            try:
                detail = resp.json().get("detail", "")
            except Exception:
                detail = resp.text[:300]
            raise APIError(f"API {method} {path} returned {resp.status_code}: {detail}")

        return resp.json()

    # --- Overview & System ---
    def get_overview(self) -> dict[str, Any]:
        return self._request("GET", "/api/dashboard/overview")

    def get_campaign_metrics(self) -> dict[str, Any]:
        return self._request("GET", "/api/dashboard/campaign-metrics")

    def get_outreach_metrics(self) -> dict[str, Any]:
        return self._request("GET", "/api/dashboard/outreach-metrics")

    def get_system_status(self) -> dict[str, Any]:
        return self._request("GET", "/api/system/status")

    def test_ollama(self) -> dict[str, Any]:
        return self._request("POST", "/ollama/test")

    # --- Campaigns ---
    def list_campaigns(self) -> list[dict[str, Any]]:
        return self._request("GET", "/api/campaigns")

    def create_campaign(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self._request("POST", "/api/campaigns", json=payload)

    def run_campaign(self, campaign_id: int) -> dict[str, Any]:
        return self._request("POST", f"/api/campaigns/{campaign_id}/run")

    def pause_campaign(self, campaign_id: int) -> dict[str, Any]:
        return self._request("POST", f"/api/campaigns/{campaign_id}/pause")

    def resume_campaign(self, campaign_id: int) -> dict[str, Any]:
        return self._request("POST", f"/api/campaigns/{campaign_id}/resume")

    def cancel_campaign(self, campaign_id: int) -> dict[str, Any]:
        return self._request("POST", f"/api/campaigns/{campaign_id}/cancel")

    def get_campaign_progress(self, campaign_id: int) -> dict[str, Any]:
        return self._request("GET", f"/api/campaigns/{campaign_id}/progress")

    def get_campaign_companies(self, campaign_id: int) -> list[dict[str, Any]]:
        return self._request("GET", f"/api/campaigns/{campaign_id}/companies")

    # --- Companies & Contacts ---
    def list_companies(self) -> list[dict[str, Any]]:
        return self._request("GET", "/api/companies")

    def get_company_detail(self, company_id: int) -> dict[str, Any]:
        return self._request("GET", f"/api/companies/{company_id}")

    def list_contacts(self) -> list[dict[str, Any]]:
        return self._request("GET", "/api/contacts")

    def get_campaign_contacts(self, campaign_id: int) -> list[dict[str, Any]]:
        return self._request("GET", f"/api/campaigns/{campaign_id}/contacts")

    # --- Email Drafts & Approval ---
    def generate_emails(self, campaign_id: int) -> dict[str, Any]:
        return self._request("POST", f"/api/campaigns/{campaign_id}/generate-emails")

    def list_campaign_drafts(self, campaign_id: int) -> list[dict[str, Any]]:
        return self._request("GET", f"/api/campaigns/{campaign_id}/email-drafts")

    def update_draft(self, draft_id: int, *, subject: str | None = None, body: str | None = None) -> dict[str, Any]:
        return self._request("PATCH", f"/api/email-drafts/{draft_id}", json={"subject": subject, "body": body})

    def approve_draft(self, draft_id: int) -> dict[str, Any]:
        return self._request("POST", f"/api/email-drafts/{draft_id}/approve")

    def reject_draft(self, draft_id: int) -> dict[str, Any]:
        return self._request("POST", f"/api/email-drafts/{draft_id}/reject")

    def approve_emails_batch(self, campaign_id: int, draft_ids: list[int]) -> dict[str, Any]:
        return self._request("POST", f"/api/campaigns/{campaign_id}/approve-emails", json={"draft_ids": draft_ids})

    def send_approved_emails(self, campaign_id: int) -> dict[str, Any]:
        return self._request("POST", f"/api/campaigns/{campaign_id}/send-approved")

    # --- Gmail & Outreach Tracking ---
    def get_gmail_status(self) -> dict[str, Any]:
        return self._request("GET", "/api/gmail/status")

    def connect_gmail(self) -> dict[str, Any]:
        return self._request("POST", "/api/gmail/connect")

    def disconnect_gmail(self) -> dict[str, Any]:
        return self._request("POST", "/api/gmail/disconnect")

    def sync_gmail_replies(self) -> dict[str, Any]:
        return self._request("POST", "/api/gmail/sync-replies")

    def list_outreach_messages(self) -> list[dict[str, Any]]:
        return self._request("GET", "/api/outreach/messages")

    def list_suppression(self) -> list[dict[str, Any]]:
        return self._request("GET", "/api/suppression")


def get_api_client() -> NexusAPIClient:
    return NexusAPIClient()
