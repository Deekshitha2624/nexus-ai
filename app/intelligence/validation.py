from __future__ import annotations

from typing import Any


def filter_valid_evidence_ids(raw_ids: Any, valid_ids: set[int]) -> list[int]:
    """Return only integer evidence IDs that exist for the target company."""
    if not isinstance(raw_ids, list):
        return []
    result: list[int] = []
    for item in raw_ids:
        try:
            eid = int(item)
        except (TypeError, ValueError):
            continue
        if eid in valid_ids and eid not in result:
            result.append(eid)
    return result


def build_evidence_context(conn: Any, company_id: int, max_chars: int = 6000) -> tuple[str, set[int]]:
    """Build compact, bounded evidence context for 12 GB RAM Llama 3 calls."""
    rows = conn.execute(
        """
        SELECT id, source_url, source_type, evidence_category, extracted_text
        FROM evidence
        WHERE company_id = ?
        ORDER BY id DESC
        LIMIT 15
        """,
        (company_id,),
    ).fetchall()
    valid_ids = {
        int(r["id"])
        for r in conn.execute("SELECT id FROM evidence WHERE company_id = ?", (company_id,)).fetchall()
    }
    lines: list[str] = []
    used = 0
    for r in rows:
        line = f"[E{r['id']}] ({r['evidence_category']} | {r['source_url']}): {r['extracted_text'][:320]}"
        if used + len(line) > max_chars:
            break
        lines.append(line)
        used += len(line) + 1
    return "\n".join(lines), valid_ids
