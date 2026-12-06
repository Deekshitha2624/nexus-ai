"""Google Places (official API). Needs GOOGLE_PLACES_API_KEY and billing enabled.

Only businesses that publish a website are kept, because every later stage works
from a website. Check Google's current pricing and terms before running this at scale.
"""

from __future__ import annotations

from typing import Any

import httpx

from app.discovery.sources.base import Candidate, make_candidate

PLACES_URL = "https://places.googleapis.com/v1/places:searchText"


class GooglePlacesSource:
    name = "google_places"

    def __init__(self, api_key: str | None, *, client: httpx.Client | None = None, timeout: float = 15.0):
        if not api_key:
            raise ValueError("GOOGLE_PLACES_API_KEY is not set")
        self.api_key = api_key
        self.client = client or httpx.Client(timeout=timeout)

    def fetch(self, text_query: str, *, country: str | None = None, limit: int = 20) -> tuple[list[Candidate], list[tuple[str, str]]]:
        resp = self.client.post(
            PLACES_URL,
            json={"textQuery": text_query, "pageSize": max(1, min(limit, 20))},
            headers={
                "X-Goog-Api-Key": self.api_key,
                "X-Goog-FieldMask": "places.id,places.displayName,places.websiteUri",
            },
        )
        if resp.status_code != 200:
            raise RuntimeError(f"Google Places request failed with HTTP {resp.status_code}")
        payload: dict[str, Any] = resp.json()
        accepted: list[Candidate] = []
        rejected: list[tuple[str, str]] = []
        for place in payload.get("places", []):
            website = place.get("websiteUri")
            if not website:
                rejected.append(("", "no_website"))
                continue
            name = (place.get("displayName") or {}).get("text")
            candidate, reason = make_candidate(
                domain_or_url=website,
                source=self.name,
                name=name,
                country=country,
                source_ref=place.get("id"),
            )
            if candidate:
                accepted.append(candidate)
            else:
                rejected.append((website, reason))
        return accepted, rejected
