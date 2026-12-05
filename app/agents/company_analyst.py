from __future__ import annotations

from typing import Any

from app.agents.ollama_client import OllamaClient
from app.intelligence.validation import filter_valid_evidence_ids


def analyze_company_intelligence(
    *,
    company_name: str,
    domain: str,
    country: str,
    evidence_context: str,
    valid_evidence_ids: set[int],
    ollama_client: OllamaClient,
) -> dict[str, Any]:
    if not evidence_context or not valid_evidence_ids:
        return {
            "description": "UNKNOWN",
            "industry": "UNKNOWN",
            "business_model": "UNKNOWN",
            "products": [],
            "services": [],
            "technologies": [],
            "geography": country,
            "employee_count": "UNKNOWN",
            "facts": [],
            "evidence_ids": [],
        }

    prompt = f"""You are Agent 2 (Company Intelligence Analyst).
Analyze ONLY the stored evidence for {company_name} ({domain}, Country: {country}).

Evidence:
{evidence_context}

Rules:
- Every factual conclusion must cite valid integer evidence IDs (e.g. from [E12] use 12).
- Never invent employee counts, products, or technologies; return "UNKNOWN" if not stated.

Return valid JSON only:
{{
  "description": "...",
  "industry": "...",
  "business_model": "B2B SaaS / IT Services / UNKNOWN",
  "products": ["..."],
  "services": ["..."],
  "technologies": ["..."],
  "geography": "...",
  "employee_count": "UNKNOWN or explicit number",
  "facts": [{{"statement": "...", "evidence_ids": [1]}}]
}}"""

    try:
        resp = ollama_client.chat(
            [
                {"role": "system", "content": "You are an evidence-strict intelligence analyst. Output valid JSON only."},
                {"role": "user", "content": prompt},
            ],
            json_mode=True,
            temperature=0.1,
        )
        parsed = resp.get("parsed") or {}
        clean_facts = []
        used_ids: set[int] = set()
        for f in parsed.get("facts", []) or []:
            if not isinstance(f, dict):
                continue
            ids = filter_valid_evidence_ids(f.get("evidence_ids"), valid_evidence_ids)
            if ids and f.get("statement"):
                clean_facts.append({"statement": str(f["statement"]), "evidence_ids": ids})
                used_ids.update(ids)
        return {
            "description": str(parsed.get("description") or "UNKNOWN"),
            "industry": str(parsed.get("industry") or "UNKNOWN"),
            "business_model": str(parsed.get("business_model") or "UNKNOWN"),
            "products": [str(x) for x in (parsed.get("products") or []) if x][:10],
            "services": [str(x) for x in (parsed.get("services") or []) if x][:10],
            "technologies": [str(x) for x in (parsed.get("technologies") or []) if x][:15],
            "geography": str(parsed.get("geography") or country),
            "employee_count": str(parsed.get("employee_count") or "UNKNOWN"),
            "facts": clean_facts,
            "evidence_ids": sorted(used_ids),
        }
    except Exception as exc:
        return {
            "description": "UNKNOWN",
            "industry": "UNKNOWN",
            "business_model": "UNKNOWN",
            "products": [],
            "services": [],
            "technologies": [],
            "geography": country,
            "employee_count": "UNKNOWN",
            "facts": [],
            "evidence_ids": [],
            "error": str(exc),
        }
