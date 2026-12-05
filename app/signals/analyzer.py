from __future__ import annotations

import json
from typing import Any

from app.agents.ollama_client import OllamaClient
from app.config import TARGET_SERVICES, get_settings
from app.database import utc_now


def validate_evidence_ids(
    claimed_ids: list[Any],
    valid_company_evidence_ids: set[int],
) -> list[int]:
    """Keep only integer evidence IDs that actually exist and belong to this company."""
    valid: list[int] = []
    for raw_id in claimed_ids or []:
        try:
            eid = int(raw_id)
        except (TypeError, ValueError):
            continue
        if eid in valid_company_evidence_ids and eid not in valid:
            valid.append(eid)
    return valid


def sanitize_assessment_payload(
    raw_payload: dict[str, Any],
    valid_evidence_ids: set[int],
) -> dict[str, Any]:
    """Reject unsupported claims or foreign/invalid evidence IDs from LLM output."""
    facts: list[dict[str, Any]] = []
    for item in raw_payload.get("facts", []) or []:
        if not isinstance(item, dict):
            continue
        ids = validate_evidence_ids(item.get("evidence_ids") or [], valid_evidence_ids)
        if ids and item.get("statement"):
            facts.append({"statement": str(item["statement"]), "evidence_ids": ids})

    inferences: list[dict[str, Any]] = []
    for item in raw_payload.get("inferences", []) or []:
        if not isinstance(item, dict):
            continue
        ids = validate_evidence_ids(item.get("evidence_ids") or [], valid_evidence_ids)
        if ids and item.get("statement"):
            inferences.append({"statement": str(item["statement"]), "evidence_ids": ids})

    relevant_services: list[dict[str, Any]] = []
    for svc in raw_payload.get("relevant_services", []) or []:
        if not isinstance(svc, dict):
            continue
        name = str(svc.get("service_name") or "").strip()
        ids = validate_evidence_ids(svc.get("evidence_ids") or [], valid_evidence_ids)
        if name in TARGET_SERVICES and ids:
            relevant_services.append(
                {
                    "service_name": name,
                    "reason": str(svc.get("reason") or ""),
                    "evidence_ids": ids,
                }
            )

    all_used_ids = sorted(
        {
            eid
            for group in (facts, inferences, relevant_services)
            for entry in group
            for eid in entry["evidence_ids"]
        }
    )

    return {
        "strongest_signals": [str(s) for s in (raw_payload.get("strongest_signals") or []) if s],
        "relevant_services": relevant_services,
        "facts": facts,
        "inferences": inferences,
        "missing_evidence": [str(m) for m in (raw_payload.get("missing_evidence") or []) if m],
        "evidence_ids": all_used_ids,
        "limitations": str(
            raw_payload.get("limitations")
            or "Assessment based strictly on stored public evidence; no external verification performed."
        ),
    }


def analyze_company_signals_with_ollama(
    conn: Any,
    company_id: int,
    *,
    ollama_client: OllamaClient | None = None,
) -> dict[str, Any]:
    settings = get_settings()
    client = ollama_client or OllamaClient(settings)
    company = conn.execute("SELECT * FROM companies WHERE id = ?", (company_id,)).fetchone()
    if not company:
        raise ValueError(f"Company {company_id} not found")

    ev_rows = conn.execute(
        "SELECT id, source_url, evidence_category, extracted_text FROM evidence WHERE company_id = ? ORDER BY id DESC LIMIT 12",
        (company_id,),
    ).fetchall()
    sig_rows = conn.execute(
        "SELECT signal_category, summary, classification, evidence_id, source_url FROM business_signals WHERE company_id = ?",
        (company_id,),
    ).fetchall()

    valid_ids = {int(r["id"]) for r in conn.execute("SELECT id FROM evidence WHERE company_id = ?", (company_id,)).fetchall()}
    now = utc_now()

    if not ev_rows:
        assessment = {
            "strongest_signals": [],
            "relevant_services": [],
            "facts": [],
            "inferences": [],
            "missing_evidence": ["No accessible public evidence was collected (e.g. robots.txt or unreachable site)."],
            "evidence_ids": [],
            "limitations": "No stored evidence available for analysis.",
        }
        _store_assessment(conn, company_id, client.model, assessment, now)
        return {"status": "NO_EVIDENCE", "assessment": assessment}

    evidence_text = "\n".join(
        f"[Evidence ID {r['id']}] ({r['evidence_category']} | {r['source_url']}): {r['extracted_text'][:350]}"
        for r in ev_rows
    )[: settings.max_text_length_per_llm_call]

    signals_text = "\n".join(
        f"- [{s['classification']}] {s['signal_category']}: {s['summary']} (Evidence ID {s['evidence_id']})"
        for s in sig_rows
    )[:1500]

    prompt = f"""Analyze ONLY the supplied stored evidence for {company['company_name']} ({company['official_domain']}).
Allowed target services: {', '.join(TARGET_SERVICES)}.

Stored Evidence:
{evidence_text}

Detected Signals:
{signals_text or 'None'}

Rules:
- Every fact, inference, and service match MUST reference valid Evidence IDs from the list above.
- Never invent evidence IDs, URLs, employee counts, or hiring claims.
- Distinguish FACT (explicitly stated) from INFERENCE (cautious interpretation).

Return valid JSON only:
{{
  "strongest_signals": ["..."],
  "relevant_services": [{{"service_name": "one of the 9 target services", "reason": "...", "evidence_ids": [1]}}],
  "facts": [{{"statement": "...", "evidence_ids": [1]}}],
  "inferences": [{{"statement": "...", "evidence_ids": [1]}}],
  "missing_evidence": ["..."],
  "limitations": "..."
}}"""

    try:
        resp = client.chat(
            [
                {"role": "system", "content": "You are an evidence-strict B2B analyst. Output valid JSON only."},
                {"role": "user", "content": prompt},
            ],
            json_mode=True,
            temperature=0.1,
        )
        sanitized = sanitize_assessment_payload(resp.get("parsed") or {}, valid_ids)
        _store_assessment(conn, company_id, client.model, sanitized, now)
        return {"status": "OK", "assessment": sanitized}
    except Exception as exc:
        fallback = {
            "strongest_signals": [s["summary"] for s in sig_rows[:3]],
            "relevant_services": [],
            "facts": [],
            "inferences": [],
            "missing_evidence": ["Ollama analysis failed; see limitations."],
            "evidence_ids": [],
            "limitations": f"Ollama error: {exc}",
        }
        _store_assessment(conn, company_id, client.model, fallback, now)
        return {"status": "OLLAMA_ERROR", "error": str(exc), "assessment": fallback}


def _store_assessment(conn: Any, company_id: int, model_name: str, data: dict[str, Any], now: str) -> None:
    conn.execute("DELETE FROM signal_assessments WHERE company_id = ?", (company_id,))
    conn.execute(
        """
        INSERT INTO signal_assessments (
            company_id, model_name, strongest_signals_json, relevant_services_json,
            facts_json, inferences_json, missing_evidence_json, evidence_ids_json,
            limitations, assessed_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            company_id,
            model_name,
            json.dumps(data["strongest_signals"]),
            json.dumps(data["relevant_services"]),
            json.dumps(data["facts"]),
            json.dumps(data["inferences"]),
            json.dumps(data["missing_evidence"]),
            json.dumps(data["evidence_ids"]),
            data["limitations"],
            now,
        ),
    )
    conn.commit()
