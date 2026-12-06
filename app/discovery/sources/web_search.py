"""Web search source (DuckDuckGo via ddgs). Free, rate-limited, best effort."""

from __future__ import annotations

from typing import Any

from app.discovery.deduplicator import infer_company_name_from_result, is_listicle_or_directory_result
from app.discovery.sources.base import Candidate, make_candidate


class WebSearchSource:
    name = "web_search"

    def __init__(self, ddg: Any = None, *, max_results: int = 8, delay_seconds: float = 2.0, timeout_seconds: int = 15):
        if ddg is None:
            from app.discovery.duckduckgo import DuckDuckGoDiscovery

            ddg = DuckDuckGoDiscovery(delay_seconds=delay_seconds, timeout_seconds=timeout_seconds)
        self.ddg = ddg
        self.max_results = max_results

    def fetch(self, query: str, *, region: str = "wt-wt", country: str | None = None) -> tuple[list[Candidate], list[tuple[str, str]]]:
        hits = self.ddg.search_query(query, max_results=self.max_results, region=region)
        accepted: list[Candidate] = []
        rejected: list[tuple[str, str]] = []
        for hit in hits:
            if is_listicle_or_directory_result(hit.title, hit.url):
                rejected.append((hit.domain, "directory_or_listicle"))
                continue
            candidate, reason = make_candidate(
                domain_or_url=hit.domain,
                source=self.name,
                name=infer_company_name_from_result(hit.title, hit.domain),
                country=country,
                source_ref=query[:200],
            )
            if candidate:
                accepted.append(candidate)
            else:
                rejected.append((hit.domain, reason))
        return accepted, rejected
