from __future__ import annotations

import json
import re
from typing import Any

from app.agents.ollama_client import OllamaClient
from app.config import TARGET_SERVICES
from app.database import utc_now
from app.intelligence.scoring import compute_lead_score
from app.intelligence.validation import build_evidence_context, filter_valid_evidence_ids

VALID_BUSINESS_MODELS = {
    "PRODUCT_COMPANY",
    "IT_SERVICES_VENDOR",
    "SOFTWARE_DEVELOPMENT_AGENCY",
    "CONSULTING_VENDOR",
    "NON_TECH_BUSINESS",
    "UNKNOWN",
}

AGENCY_HEURISTIC_RE = re.compile(
    r"\b(offshore software development|software development company in|custom software development services|it consulting services|hire dedicated developers|staff augmentation)\b",
    re.IGNORECASE,
)


def classify_business_model_and_qualify(
    conn: Any,
    company_id: int,
    *,
    min_score: int = 60,
    ollama_client: OllamaClient | None = None,
    max_text_chars: int = 6000,
) -> dict[str, Any]:
    """Qualify a company using business-model awareness and strict evidence rules."""
    client = ollama_client or OllamaClient()
    comp = conn.execute("SELECT * FROM companies WHERE id = ?", (company_id,)).fetchone()
    if not comp:
        raise ValueError(f"Company {company_id} not found")

    evidence_context, valid_ids = build_evidence_context(conn, company_id, max_chars=max_text_chars)
    sig_rows = conn.execute(
        "SELECT signal_category, summary, classification, evidence_id FROM business_signals WHERE company_id = ?",
        (company_id,),
    ).fetchall()
    ev_count = len(valid_ids)
    emp_status = comp["employee_count_status"] or "UNKNOWN"
    emp_count = comp["employee_count"]
    now = utc_now()

    if ev_count == 0:
        score = compute_lead_score(
            icp_fit=0,
            industry_fit=0,
            service_fit=0,
            business_intent=0,
            evidence_strength=0,
            employee_count_status=emp_status,
            evidence_count=0,
            employee_count=emp_count,
        )
        return _persist_v2_qualification(
            conn,
            company_id=company_id,
            model_name=client.model,
            business_model="UNKNOWN",
            score=score,
            recommended_service="",
            reason="No accessible public evidence collected.",
            supporting_ids=[],
            confidence="LOW",
            min_score=min_score,
            now=now,
        )

    prompt = f"""Evaluate {comp['company_name']} ({comp['official_domain']}, Country: {comp['country']}, Industry: {comp['industry']}) strictly from stored evidence.
Target services we sell: {', '.join(TARGET_SERVICES)}.

Stored Evidence:
{evidence_context}

Detected Signals:
{chr(10).join(f"- [{s['classification']}] {s['signal_category']}: {s['summary']} (E{s['evidence_id']})" for s in sig_rows) or 'None'}

Rules:
1. Classify business_model as one of: PRODUCT_COMPANY, IT_SERVICES_VENDOR, SOFTWARE_DEVELOPMENT_AGENCY, CONSULTING_VENDOR, NON_TECH_BUSINESS, UNKNOWN.
2. Do NOT confuse a company's own service capability (what it sells) with a buying need. An IT_SERVICES_VENDOR or SOFTWARE_DEVELOPMENT_AGENCY selling software development must NOT score high for Software Development buying intent.
3. Only award business_intent > 0 when concrete internal initiatives, expansion, or external needs exist.
4. Cite valid integer evidence IDs (e.g., from [E12] use 12).

Return valid JSON only:
{{
  "business_model": "PRODUCT_COMPANY",
  "icp_fit": 12,
  "industry_fit": 12,
  "service_fit": 14,
  "business_intent": 6,
  "evidence_strength": 12,
  "recommended_service": "Cloud Application Development",
  "reason": "...",
  "supporting_evidence_ids": [1],
  "confidence": "MEDIUM"
}}"""

    try:
        resp = client.chat(
            [
                {"role": "system", "content": "You are a strict B2B buyer-qualification analyst. Output valid JSON only."},
                {"role": "user", "content": prompt},
            ],
            json_mode=True,
            temperature=0.0,
        )
        parsed = resp.get("parsed") or {}
    except Exception as exc:
        parsed = {
            "business_model": "UNKNOWN",
            "icp_fit": 8 if emp_status != "UNKNOWN" else 5,
            "industry_fit": 10,
            "service_fit": 6,
            "business_intent": 4 if sig_rows else 0,
            "evidence_strength": min(20, ev_count * 2),
            "recommended_service": "IT Consulting",
            "reason": f"Deterministic fallback (Ollama error: {exc}).",
            "supporting_evidence_ids": sorted(valid_ids)[:3],
            "confidence": "LOW",
        }

    bmodel = str(parsed.get("business_model") or "UNKNOWN").upper()
    if bmodel not in VALID_BUSINESS_MODELS:
        bmodel = "UNKNOWN"
    if bmodel == "UNKNOWN" and AGENCY_HEURISTIC_RE.search(evidence_context):
        bmodel = "SOFTWARE_DEVELOPMENT_AGENCY"

    icp_fit = int(parsed.get("icp_fit") or 0)
    industry_fit = int(parsed.get("industry_fit") or 0)
    service_fit = int(parsed.get("service_fit") or 0)
    business_intent = int(parsed.get("business_intent") or 0)
    evidence_strength = int(parsed.get("evidence_strength") or 0)

    # Deterministic anti-inflation guardrails
    if bmodel in ("IT_SERVICES_VENDOR", "SOFTWARE_DEVELOPMENT_AGENCY", "CONSULTING_VENDOR"):
        service_fit = min(service_fit, 8)
        business_intent = min(business_intent, 5)
    if not sig_rows:
        business_intent = 0
    if ev_count <= 2:
        evidence_strength = min(evidence_strength, 4)

    score = compute_lead_score(
        icp_fit=icp_fit,
        industry_fit=industry_fit,
        service_fit=service_fit,
        business_intent=business_intent,
        evidence_strength=evidence_strength,
        employee_count_status=emp_status,
        evidence_count=ev_count,
        employee_count=emp_count,
    )

    rec_svc = str(parsed.get("recommended_service") or "").strip()
    if rec_svc not in TARGET_SERVICES:
        rec_svc = ""
    sup_ids = filter_valid_evidence_ids(parsed.get("supporting_evidence_ids"), valid_ids)
    conf = str(parsed.get("confidence") or "MEDIUM").upper()
    if conf not in ("HIGH", "MEDIUM", "LOW"):
        conf = "MEDIUM"
    reason = f"[{bmodel}] {str(parsed.get('reason') or score.explanation)}".strip()

    return _persist_v2_qualification(
        conn,
        company_id=company_id,
        model_name=client.model,
        business_model=bmodel,
        score=score,
        recommended_service=rec_svc,
        reason=reason,
        supporting_ids=sup_ids,
        confidence=conf,
        min_score=min_score,
        now=now,
    )


def _persist_v2_qualification(
    conn: Any,
    *,
    company_id: int,
    model_name: str,
    business_model: str,
    score: Any,
    recommended_service: str,
    reason: str,
    supporting_ids: list[int],
    confidence: str,
    min_score: int,
    now: str,
) -> dict[str, Any]:
    conn.execute(
        "UPDATE companies SET business_model = ?, updated_at = ? WHERE id = ?",
        (business_model, now, company_id),
    )
    conn.execute(
        """
        INSERT INTO lead_scores (
            company_id, icp_fit_score, industry_fit_score, service_fit_score,
            business_intent_score, evidence_strength_score, total_score,
            classification, explanation, scored_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(company_id) DO UPDATE SET
            icp_fit_score = excluded.icp_fit_score,
            industry_fit_score = excluded.industry_fit_score,
            service_fit_score = excluded.service_fit_score,
            business_intent_score = excluded.business_intent_score,
            evidence_strength_score = excluded.evidence_strength_score,
            total_score = excluded.total_score,
            classification = excluded.classification,
            explanation = excluded.explanation,
            scored_at = excluded.scored_at
        """,
        (
            company_id,
            score.icp_fit_score,
            score.industry_fit_score,
            score.service_fit_score,
            score.business_intent_score,
            score.evidence_strength_score,
            score.total_score,
            score.classification,
            reason,
            now,
        ),
    )
    conn.execute("DELETE FROM ai_assessments WHERE company_id = ?", (company_id,))
    conn.execute(
        """
        INSERT INTO ai_assessments (
            company_id, model_name, icp_fit, buying_intent, evidence_strength,
            summary, facts_json, inferences_json, supporting_evidence_ids, assessed_at
        ) VALUES (?, ?, ?, ?, ?, ?, '[]', '[]', ?, ?)
        """,
        (
            company_id,
            model_name,
            score.classification,
            "MODERATE" if score.business_intent_score >= 10 else ("WEAK" if score.business_intent_score > 0 else "UNKNOWN"),
            confidence,
            reason,
            json.dumps(supporting_ids),
            now,
        ),
    )
    if recommended_service and supporting_ids:
        conn.execute(
            """
            INSERT INTO service_matches (
                company_id, service_name, confidence, explanation,
                missing_information, supporting_evidence_ids, created_at
            ) VALUES (?, ?, ?, ?, '', ?, ?)
            ON CONFLICT(company_id, service_name) DO UPDATE SET
                confidence = excluded.confidence,
                explanation = excluded.explanation,
                supporting_evidence_ids = excluded.supporting_evidence_ids
            """,
            (company_id, recommended_service, confidence, reason, json.dumps(supporting_ids), now),
        )
    conn.commit()

    qualified = score.total_score >= min_score and score.classification in ("HIGH PRIORITY", "POTENTIAL")
    return {
        "company_id": company_id,
        "business_model": business_model,
        "total_score": score.total_score,
        "score_breakdown": {
            "icp_fit": score.icp_fit_score,
            "industry_fit": score.industry_fit_score,
            "service_fit": score.service_fit_score,
            "business_intent": score.business_intent_score,
            "evidence_strength": score.evidence_strength_score,
        },
        "recommended_service": recommended_service,
        "reason": reason,
        "supporting_evidence_ids": supporting_ids,
        "confidence": confidence,
        "classification": score.classification,
        "qualified": qualified,
    }
