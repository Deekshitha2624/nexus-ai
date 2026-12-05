from __future__ import annotations

import json
from typing import Any

from app.agents.ollama_client import OllamaClient
from app.database import utc_now
from app.intelligence.scoring import LeadScoreResult, compute_lead_score


def qualify_company(
    conn: Any,
    *,
    company_row: Any,
    company_intel: dict[str, Any],
    signal_analysis: dict[str, Any],
    service_matches: list[dict[str, Any]],
    decision_makers: dict[str, Any],
    valid_evidence_ids: set[int],
    ollama_client: OllamaClient,
) -> LeadScoreResult:
    company_id = int(company_row["id"])
    emp_status = company_row["employee_count_status"] or "UNKNOWN"
    emp_count = company_row["employee_count"]
    ev_count = len(valid_evidence_ids)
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
    else:
        prompt = f"""You are Agent 6 (Lead Qualification Analyst) for {company_row['company_name']}.
Score ONLY from actual collected evidence (do not award points for missing/unknown info):
- icp_fit (0-20): Target country ({company_row['country']}), size (15-1000; currently {emp_count if emp_count is not None else 'UNKNOWN'}).
- industry_fit (0-15): Industry ({company_row['industry']}).
- service_fit (0-25): Matched services count = {len(service_matches)}.
- business_intent (0-20): Signal strength = {signal_analysis.get('signal_strength', 'UNKNOWN')}.
- evidence_strength (0-20): Stored evidence items = {ev_count}, named contacts = {len(decision_makers.get('named_decision_makers', []))}.

Return valid JSON only:
{{
  "icp_fit": 10,
  "industry_fit": 10,
  "service_fit": 12,
  "business_intent": 8,
  "evidence_strength": 10,
  "explanation": "..."
}}"""
        llm_explanation = ""
        try:
            resp = ollama_client.chat(
                [
                    {"role": "system", "content": "You score B2B leads conservatively from evidence. Output valid JSON only."},
                    {"role": "user", "content": prompt},
                ],
                json_mode=True,
                temperature=0.0,
            )
            p = resp.get("parsed") or {}
            llm_explanation = str(p.get("explanation") or "")
            score = compute_lead_score(
                icp_fit=int(p.get("icp_fit") or 0),
                industry_fit=int(p.get("industry_fit") or 0),
                service_fit=int(p.get("service_fit") or 0),
                business_intent=int(p.get("business_intent") or 0),
                evidence_strength=int(p.get("evidence_strength") or 0),
                employee_count_status=emp_status,
                evidence_count=ev_count,
                employee_count=emp_count,
            )
        except Exception as exc:
            llm_explanation = f"Deterministic fallback (Ollama error: {exc})."
            score = compute_lead_score(
                icp_fit=10 if emp_status != "UNKNOWN" else 6,
                industry_fit=10,
                service_fit=min(25, len(service_matches) * 7),
                business_intent=12 if signal_analysis.get("signal_strength") == "MODERATE" else 5,
                evidence_strength=min(20, ev_count * 2),
                employee_count_status=emp_status,
                evidence_count=ev_count,
                employee_count=emp_count,
            )

        if llm_explanation:
            score = LeadScoreResult(
                icp_fit_score=score.icp_fit_score,
                industry_fit_score=score.industry_fit_score,
                service_fit_score=score.service_fit_score,
                business_intent_score=score.business_intent_score,
                evidence_strength_score=score.evidence_strength_score,
                total_score=score.total_score,
                classification=score.classification,
                explanation=f"{llm_explanation} {score.explanation}".strip(),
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
            score.explanation,
            now,
        ),
    )

    used_ids = sorted(
        set(company_intel.get("evidence_ids", []))
        | set(signal_analysis.get("evidence_ids", []))
        | {eid for m in service_matches for eid in m.get("evidence_ids", [])}
    )
    conn.execute("DELETE FROM ai_assessments WHERE company_id = ?", (company_id,))
    conn.execute(
        """
        INSERT INTO ai_assessments (
            company_id, model_name, icp_fit, buying_intent, evidence_strength,
            summary, facts_json, inferences_json, supporting_evidence_ids, assessed_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            company_id,
            ollama_client.model,
            score.classification,
            signal_analysis.get("signal_strength", "UNKNOWN"),
            "STRONG" if len(used_ids) >= 4 else ("MODERATE" if len(used_ids) >= 2 else "WEAK"),
            score.explanation,
            json.dumps(company_intel.get("facts", [])),
            json.dumps(signal_analysis.get("inferences", [])),
            json.dumps(used_ids),
            now,
        ),
    )
    conn.commit()
    return score
