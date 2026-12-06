"""Import companies from a CSV you already have the right to use.

Accepted columns (case-insensitive, any one of each group):
  name | company_name | company
  domain | website | url
  country, industry, source_ref

Typical sources: your own list, a CRM export, a conference list, or a Google Maps
export you downloaded yourself. Imported rows are candidates only; they still go
through identity, evidence and qualification checks.
"""

from __future__ import annotations

import csv
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from app.discovery.sources.base import Candidate, make_candidate


def import_rows(rows: Iterable[Mapping[str, Any]], *, source: str = "csv_import") -> dict[str, Any]:
    accepted: list[Candidate] = []
    rejected: list[dict[str, Any]] = []
    for line_no, row in enumerate(rows, start=2):
        norm = {str(k or "").strip().lower(): str(v or "").strip() for k, v in row.items()}
        domain = norm.get("domain") or norm.get("website") or norm.get("url") or ""
        name = norm.get("name") or norm.get("company_name") or norm.get("company") or ""
        candidate, reason = make_candidate(
            domain_or_url=domain,
            source=source,
            name=name,
            country=norm.get("country"),
            industry=norm.get("industry"),
            source_ref=norm.get("source_ref") or f"line {line_no}",
        )
        if candidate:
            accepted.append(candidate)
        else:
            rejected.append({"line": line_no, "domain": domain, "reason": reason})
    return {"accepted": accepted, "rejected": rejected}


def import_csv_file(path: str | Path, *, source: str = "csv_import") -> dict[str, Any]:
    with Path(path).open(newline="", encoding="utf-8-sig") as fh:
        return import_rows(csv.DictReader(fh), source=source)
