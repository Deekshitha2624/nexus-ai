from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class LeadScoreResult:
    icp_fit_score: int
    industry_fit_score: int
    service_fit_score: int
    business_intent_score: int
    evidence_strength_score: int
    total_score: int
    classification: str
    explanation: str


def classify_score(total_score: int, *, employee_count_status: str) -> tuple[str, str]:
    """Classify 0-100 lead score; unknown employee count blocks HIGH PRIORITY."""
    if total_score >= 80:
        if employee_count_status == "UNKNOWN":
            return (
                "POTENTIAL",
                "Score >= 80 but employee count is UNKNOWN; capped at POTENTIAL until size (15-1000) is verified.",
            )
        return "HIGH PRIORITY", "Score 80-100 with verified evidence and employee count."
    if total_score >= 60:
        return "POTENTIAL", "Score 60-79 based on documented evidence."
    if total_score >= 40:
        return "REVIEW", "Score 40-59; human review needed due to partial evidence or unknown attributes."
    return "LOW PRIORITY", "Score 0-39 due to limited evidence or weak ICP alignment."


def compute_lead_score(
    *,
    icp_fit: int,
    industry_fit: int,
    service_fit: int,
    business_intent: int,
    evidence_strength: int,
    employee_count_status: str,
    evidence_count: int,
    employee_count: int | None = None,
) -> LeadScoreResult:
    # Clamp each component to its documented max, and zero out unsupported scores when no evidence exists.
    if evidence_count <= 0:
        icp = 0
        ind = 0
        svc = 0
        intent = 0
        ev_str = 0
    else:
        icp = max(0, min(20, int(icp_fit)))
        ind = max(0, min(15, int(industry_fit)))
        svc = max(0, min(25, int(service_fit)))
        intent = max(0, min(20, int(business_intent)))
        ev_str = max(0, min(20, int(evidence_strength)))

    if employee_count is not None and (employee_count < 15 or employee_count > 1000):
        icp = min(icp, 5)

    total = icp + ind + svc + intent + ev_str
    classification, rule_note = classify_score(total, employee_count_status=employee_count_status)
    return LeadScoreResult(
        icp_fit_score=icp,
        industry_fit_score=ind,
        service_fit_score=svc,
        business_intent_score=intent,
        evidence_strength_score=ev_str,
        total_score=total,
        classification=classification,
        explanation=rule_note,
    )
