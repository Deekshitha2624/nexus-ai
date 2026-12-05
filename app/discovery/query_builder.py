from __future__ import annotations

from dataclasses import dataclass

from app.config import TARGET_COUNTRIES, TARGET_INDUSTRIES

# Directory, social, and aggregator domains that should not be treated as a target company's official website.
EXCLUDED_DIRECTORY_DOMAINS: frozenset[str] = frozenset(
    {
        "linkedin.com",
        "facebook.com",
        "instagram.com",
        "twitter.com",
        "x.com",
        "youtube.com",
        "wikipedia.org",
        "clutch.co",
        "goodfirms.co",
        "g2.com",
        "capterra.com",
        "trustpilot.com",
        "ambitionbox.com",
        "glassdoor.com",
        "glassdoor.co.in",
        "indeed.com",
        "naukri.com",
        "wellfound.com",
        "angel.co",
        "crunchbase.com",
        "tracxn.com",
        "pitchbook.com",
        "zaubacorp.com",
        "tofler.in",
        "justdial.com",
        "indiamart.com",
        "sulekha.com",
        "yelp.com",
        "bloomberg.com",
        "forbes.com",
        "techcrunch.com",
        "yourstory.com",
        "inc42.com",
        "medium.com",
        "github.com",
        "reddit.com",
        "quora.com",
        "f6s.com",
        "builtin.com",
        "kompass.com",
        "ensun.io",
        "analyticsinsight.net",
        "startupsindia.in",
        "ipocentral.in",
        "sortlist.com",
        "designrush.com",
        "themanifest.com",
        "techreviewer.co",
        "selectedfirms.co",
        "topdevelopers.co",
        "softwareworld.co",
        "ambitionbox.com",
        "zoominfo.com",
        "dnb.com",
        "apollo.io",
    }
)

DEFAULT_SIGNAL_TERMS: list[str] = [
    '"about us" "contact"',
    '"Pvt Ltd" "solutions"',
    '"careers" "products"',
    '"services" "headquarters"',
    '"platform" "team"',
]


@dataclass(frozen=True)
class DiscoveryQuery:
    country_code: str
    country_name: str
    industry: str
    query: str


def build_discovery_queries(
    countries: list[str] | None = None,
    industries: list[str] | None = None,
    *,
    max_queries: int = 12,
) -> list[DiscoveryQuery]:
    """Generate targeted Country + Industry + Company type + Signal queries."""
    country_codes = countries or ["IN"]
    industry_list = industries or TARGET_INDUSTRIES[:6]

    queries: list[DiscoveryQuery] = []
    seen_queries: set[str] = set()

    for code in country_codes:
        country_name = TARGET_COUNTRIES.get(code.upper(), code)
        for idx, industry in enumerate(industry_list):
            signal = DEFAULT_SIGNAL_TERMS[idx % len(DEFAULT_SIGNAL_TERMS)]
            q = f'"{industry}" {country_name} {signal} -top -best'
            if q.lower() not in seen_queries:
                seen_queries.add(q.lower())
                queries.append(
                    DiscoveryQuery(
                        country_code=code.upper(),
                        country_name=country_name,
                        industry=industry,
                        query=q,
                    )
                )
            if len(queries) >= max_queries:
                return queries

    return queries
