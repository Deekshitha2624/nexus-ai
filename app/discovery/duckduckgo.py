from __future__ import annotations

import time
from dataclasses import dataclass, field

from ddgs import DDGS

from app.database import utc_now
from app.discovery.deduplicator import (
    is_excluded_domain,
    is_listicle_or_directory_result,
    normalize_domain,
)


@dataclass
class SearchHit:
    source_name: str
    search_query: str
    title: str
    url: str
    snippet: str
    domain: str
    retrieved_at: str


@dataclass
class DuckDuckGoSearchResult:
    hits: list[SearchHit] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    queries_executed: int = 0


class DuckDuckGoDiscovery:
    """Zero-cost public discovery adapter using the `ddgs` Python package."""

    source_name = "duckduckgo"

    def __init__(self, *, delay_seconds: float = 1.5, timeout_seconds: int = 15) -> None:
        self.delay_seconds = delay_seconds
        self.timeout_seconds = timeout_seconds

    def search_query(self, query: str, *, max_results: int = 10, region: str = "wt-wt") -> list[SearchHit]:
        retrieved_at = utc_now()
        raw_results = DDGS(timeout=self.timeout_seconds).text(
            query,
            region=region,
            safesearch="moderate",
            max_results=max_results,
        )
        hits: list[SearchHit] = []
        seen_urls: set[str] = set()
        for item in raw_results or []:
            url = (item.get("href") or item.get("url") or "").strip()
            title = (item.get("title") or "").strip()
            snippet = (item.get("body") or item.get("snippet") or "").strip()
            domain = normalize_domain(url)
            if not url or not domain or url in seen_urls:
                continue
            if is_excluded_domain(domain):
                continue
            if is_listicle_or_directory_result(title, url):
                continue
            seen_urls.add(url)
            hits.append(
                SearchHit(
                    source_name=self.source_name,
                    search_query=query,
                    title=title,
                    url=url,
                    snippet=snippet,
                    domain=domain,
                    retrieved_at=retrieved_at,
                )
            )
        return hits

    def search_batch(
        self,
        queries: list[str],
        *,
        results_per_query: int = 8,
        region: str = "wt-wt",
    ) -> DuckDuckGoSearchResult:
        output = DuckDuckGoSearchResult()
        seen_domains: set[str] = set()

        for idx, query in enumerate(queries):
            if idx > 0 and self.delay_seconds > 0:
                time.sleep(self.delay_seconds)
            output.queries_executed += 1
            try:
                hits = self.search_query(query, max_results=results_per_query, region=region)
                for hit in hits:
                    if hit.domain in seen_domains:
                        continue
                    seen_domains.add(hit.domain)
                    output.hits.append(hit)
            except Exception as exc:
                output.errors.append(f"Query '{query}' failed: {exc}")

        return output
