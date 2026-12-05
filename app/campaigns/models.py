from __future__ import annotations

from pydantic import BaseModel, Field

from app.config import TARGET_INDUSTRIES, TARGET_SERVICES


class CampaignCreateRequest(BaseModel):
    name: str = Field(..., min_length=2, max_length=120)
    target_lead_count: int = Field(default=30, ge=1, le=200)
    countries: list[str] = Field(default_factory=lambda: ["IN", "SG"])
    industries: list[str] = Field(default_factory=lambda: TARGET_INDUSTRIES[:6])
    min_employees: int = Field(default=15, ge=1, le=10000)
    max_employees: int = Field(default=1000, ge=1, le=50000)
    services: list[str] = Field(default_factory=lambda: TARGET_SERVICES)
    target_roles: list[str] = Field(
        default_factory=lambda: ["Founder", "Co-founder", "CEO", "CTO", "CIO", "VP Engineering", "Head of Engineering"]
    )
    min_score: int = Field(default=60, ge=0, le=100)
    max_discovery_attempts: int = Field(default=15, ge=1, le=100)
    max_pages_per_company: int = Field(default=8, ge=1, le=20)
    require_contact: bool = Field(default=False)
    outreach_settings: dict = Field(default_factory=dict)


class EmailDraftUpdateRequest(BaseModel):
    subject: str | None = Field(default=None, min_length=2, max_length=240)
    body: str | None = Field(default=None, min_length=10, max_length=8000)


class BatchApproveRequest(BaseModel):
    draft_ids: list[int] = Field(..., min_length=1)


class SuppressionRequest(BaseModel):
    email: str = Field(..., min_length=5, max_length=254)
    reason: str = Field(default="UNSUBSCRIBED", max_length=64)
