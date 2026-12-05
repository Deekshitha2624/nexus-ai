from __future__ import annotations

import json
from typing import Any

from app.agents.ollama_client import OllamaClient
from app.config import TARGET_SERVICES
from app.database import utc_now
from app.intelligence.validation import filter_valid_evidence_ids


def match_services(
    conn: Any,
    *,
    company_id: int,
    company_name: str,
    evidence_context: str,
    valid_evidence_ids: set[int],
    ollama_client: OllamaClient,
) -> list[dict[str, Any]]:
    if not evidence_context or not valid_evidence_ids:
        return []

    prompt = f"""You are Agent 4 (Service Matching Analyst) for {company_name}.
Evaluate which of these 9 target services may be relevant based ONLY on the stored evidence:
{', '.join(TARGET_SERVICES)}

Evidence:
{evidence_context[:3500]}

Rules:
- Only include services supported by specific evidence IDs (not generic keyword guesses).
- State missing information honestly.

Return valid JSON only:
{{
  "matches": [
    {{
      "service_name": "exact name from the 9 target services",
      "confidence": "HIGH | MEDIUM | LOW",
      "explanation": "...",
      "missing_information": "...",
      "evidence_ids": [1]
    }}
  ]
}}"""

    matches: list[dict[str, Any]] = []
    try:
        resp = ollama_client.chat(
            [
                {"role": "system", "content": "You match B2B services strictly from evidence. Output valid JSON only."},
                {"role": "user", "content": prompt},
            ],
            json_mode=True,
            temperature=0.1,
        )
        parsed = resp.get("parsed") or {}
        for item in parsed.get("matches", []) or []:
            if not isinstance(item, dict):
                continue
            svc = str(item.get("service_name") or "").strip()
            ids = filter_valid_evidence_ids(item.get("evidence_ids"), valid_evidence_ids)
            if svc in TARGET_SERVICES and ids:
                conf = str(item.get("confidence") or "LOW").upper()
                if conf not in ("HIGH", "MEDIUM", "LOW"):
                    conf = "LOW"
                matches.append(
                    {
                        "service_name": svc,
                        "confidence": conf,
                        "explanation": str(item.get("explanation") or ""),
                        "missing_information": str(item.get("missing_information") or ""),
                        "evidence_ids": ids,
                    }
                )
    except Exception:
        return []

    now = utc_now()
    conn.execute("DELETE FROM service_matches WHERE company_id = ?", (company_id,))
    for m in matches:
        conn.execute(
            """
            INSERT INTO service_matches (
                company_id, service_name, confidence, explanation,
                missing_information, supporting_evidence_ids, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                company_id,
                m["service_name"],
                m["confidence"],
                m["explanation"],
                m["missing_information"],
                json.dumps(m["evidence_ids"]),
                now,
            ),
        )
    conn.commit()
    return matches
