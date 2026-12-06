"""Shared candidate type for every discovery source.

A candidate is only a *lead to research*. It is not a verified lead. Verification
happens later, from evidence, in the research and qualification stages.
"""

from __future__ import annotations

from dataclasses import dataclass

from app.discovery.deduplicator import is_excluded_domain, normalize_domain


@dataclass(frozen=True)
class Candidate:
    domain: str
    name: str | None
    country: str | None
    source: str
    source_ref: str | None = None
    industry: str | None = None


def make_candidate(
    *,
    domain_or_url: str | None,
    source: str,
    name: str | None = None,
    country: str | None = None,
    source_ref: str | None = None,
    industry: str | None = None,
) -> tuple[Candidate | None, str]:
    """Return (candidate, "ok") or (None, reason). Reasons feed the pipeline ledger."""
    domain = normalize_domain(domain_or_url or "")
    if not domain:
        return None, "invalid_domain"
    if is_excluded_domain(domain):
        return None, "excluded_domain"
    return (
        Candidate(
            domain=domain,
            name=(name or "").strip() or None,
            country=(country or "").strip().upper() or None,
            source=source,
            source_ref=(source_ref or "").strip() or None,
            industry=(industry or "").strip() or None,
        ),
        "ok",
    )
