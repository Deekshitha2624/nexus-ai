from __future__ import annotations

from typing import Any

from app.agents.ollama_client import OllamaClient
from app.intelligence.validation import filter_valid_evidence_ids

VALID_STRENGTHS = {"STRONG", "MODERATE", "WEAK", "UNKNOWN"}


def analyze_business_signals(
    *,
    company_name: str,
    stored_signals: list[dict[str, Any]],
    evidence_context: str,
    valid_evidence_ids: set[int],
    ollama_client: OllamaClient,
) -> dict[str, Any]:
    if not evidence_context or not stored_signals:
        return {
            "signal_strength": "UNKNOWN",
            "explanation": "No verified business or hiring signals were found in stored evidence.",
            "inferences": [],
            "evidence_ids": [],
        }

    sig_summary = "\n".join(
        f"- [{s['classification']}] {s['signal_category']}: {s['summary']} (Evidence ID {s['evidence_id']})"
        for s in stored_signals
    )[:1500]

    prompt = f"""You are Agent 3 (Business Signal Analyst) for {company_name}.
Stored Signals:
{sig_summary}

Evidence:
{evidence_context[:2500]}

Classify overall buying-intent signal strength as STRONG, MODERATE, WEAK, or UNKNOWN.
Rules:
- Never convert weak marketing statements or ordinary job ads into STRONG buying intent.
- Reference valid integer evidence IDs for every inference.

Return valid JSON only:
{{
  "signal_strength": "STRONG | MODERATE | WEAK | UNKNOWN",
  "explanation": "...",
  "inferences": [{{"statement": "...", "evidence_ids": [1]}}]
}}"""

    try:
        resp = ollama_client.chat(
            [
                {"role": "system", "content": "You classify B2B business signals cautiously. Output valid JSON only."},
                {"role": "user", "content": prompt},
            ],
            json_mode=True,
            temperature=0.1,
        )
        parsed = resp.get("parsed") or {}
        strength = str(parsed.get("signal_strength") or "UNKNOWN").upper()
        if strength not in VALID_STRENGTHS:
            strength = "WEAK"
        clean_inferences = []
        used_ids: set[int] = set()
        for inf in parsed.get("inferences", []) or []:
            if not isinstance(inf, dict):
                continue
            ids = filter_valid_evidence_ids(inf.get("evidence_ids"), valid_evidence_ids)
            if ids and inf.get("statement"):
                clean_inferences.append({"statement": str(inf["statement"]), "evidence_ids": ids})
                used_ids.update(ids)
        return {
            "signal_strength": strength,
            "explanation": str(parsed.get("explanation") or ""),
            "inferences": clean_inferences,
            "evidence_ids": sorted(used_ids),
        }
    except Exception as exc:
        return {
            "signal_strength": "WEAK" if stored_signals else "UNKNOWN",
            "explanation": f"Fallback classification due to Ollama error: {exc}",
            "inferences": [],
            "evidence_ids": [],
        }
