from __future__ import annotations

import time
from dataclasses import dataclass
from urllib.parse import urljoin, urlparse
from urllib.robotparser import RobotFileParser

import httpx
from bs4 import BeautifulSoup

PRIORITY_PATH_RULES: list[tuple[str, int]] = [
    ("/contact", 100),
    ("/contact-us", 100),
    ("/about", 90),
    ("/about-us", 90),
    ("/company", 85),
    ("/leadership", 85),
    ("/team", 85),
    ("/management", 80),
    ("/services", 75),
    ("/solutions", 75),
    ("/products", 75),
    ("/careers", 65),
    ("/jobs", 65),
    ("/news", 50),
    ("/blog", 45),
]

SKIP_EXTENSIONS = (
    ".pdf",
    ".jpg",
    ".jpeg",
    ".png",
    ".gif",
    ".svg",
    ".webp",
    ".ico",
    ".css",
    ".js",
    ".zip",
    ".mp4",
    ".mp3",
    ".woff",
    ".woff2",
)


@dataclass
class CrawledPage:
    url: str
    status_code: int
    html: str
    page_category: str


class WebsiteCrawler:
    """Polite, robots-aware internal crawler for official company websites."""

    def __init__(
        self,
        *,
        max_pages: int = 8,
        timeout_seconds: float = 15.0,
        crawl_delay_seconds: float = 1.5,
        user_agent: str = "NexusAIBot",
    ) -> None:
        self.max_pages = max_pages
        self.timeout_seconds = timeout_seconds
        self.crawl_delay_seconds = crawl_delay_seconds
        self.user_agent = user_agent
        self._robots_cache: dict[str, RobotFileParser | None] = {}
        self._page_cache: dict[str, CrawledPage] = {}

    def _get_robot_parser(self, base_url: str) -> RobotFileParser | None:
        parsed = urlparse(base_url)
        origin = f"{parsed.scheme}://{parsed.netloc}"
        if origin in self._robots_cache:
            return self._robots_cache[origin]

        rp = RobotFileParser()
        try:
            with httpx.Client(timeout=5.0, follow_redirects=True) as client:
                resp = client.get(f"{origin}/robots.txt", headers={"User-Agent": self.user_agent})
                if resp.status_code == 200:
                    rp.parse(resp.text.splitlines())
                    self._robots_cache[origin] = rp
                    return rp
        except Exception:
            pass
        self._robots_cache[origin] = None
        return None

    def can_fetch(self, url: str) -> bool:
        rp = self._get_robot_parser(url)
        if rp is None:
            return True
        return rp.can_fetch(self.user_agent, url)

    def _classify_url(self, url: str) -> tuple[str, int]:
        path = (urlparse(url).path or "/").lower().rstrip("/") or "/"
        if path == "/":
            return "homepage", 110
        best_cat = "other"
        best_score = 0
        for prefix, score in PRIORITY_PATH_RULES:
            if path == prefix or path.startswith(f"{prefix}/") or prefix.strip("/") in path:
                if score > best_score:
                    best_score = score
                    best_cat = prefix.strip("/")
        return best_cat, best_score

    def _discover_priority_links(self, html: str, base_url: str, domain: str) -> list[tuple[str, str, int]]:
        soup = BeautifulSoup(html, "lxml")
        candidates: dict[str, tuple[str, int]] = {}

        for a in soup.find_all("a", href=True):
            href = a["href"].strip()
            if not href or href.startswith(("#", "mailto:", "tel:", "javascript:")):
                continue
            full = urljoin(base_url, href)
            parsed = urlparse(full)
            if parsed.scheme not in ("http", "https"):
                continue
            host = (parsed.hostname or "").lower().removeprefix("www.")
            if host != domain and not host.endswith(f".{domain}"):
                continue
            path_lower = (parsed.path or "").lower()
            if any(path_lower.endswith(ext) for ext in SKIP_EXTENSIONS):
                continue

            clean_url = f"{parsed.scheme}://{parsed.netloc}{parsed.path or '/'}"
            cat, score = self._classify_url(clean_url)
            link_text = a.get_text(" ", strip=True).lower()
            if score == 0:
                for kw, kw_score in (
                    ("contact", 95),
                    ("about", 85),
                    ("leadership", 85),
                    ("team", 80),
                    ("service", 70),
                    ("product", 70),
                    ("solution", 70),
                    ("career", 60),
                    ("job", 60),
                ):
                    if kw in link_text:
                        cat = kw
                        score = kw_score
                        break
            if score > 0:
                prev = candidates.get(clean_url)
                if not prev or score > prev[1]:
                    candidates[clean_url] = (cat, score)

        ranked = [(url, cat, score) for url, (cat, score) in candidates.items()]
        ranked.sort(key=lambda item: item[2], reverse=True)
        return ranked

    def _fetch(self, url: str) -> tuple[CrawledPage | None, str | None]:
        if url in self._page_cache:
            return self._page_cache[url], None
        if not self.can_fetch(url):
            return None, "Blocked by robots.txt"

        headers = {
            "User-Agent": "Mozilla/5.0 (compatible; NexusAIBot/1.0; +https://localhost)",
            "Accept": "text/html,application/xhtml+xml",
        }
        try:
            with httpx.Client(timeout=self.timeout_seconds, follow_redirects=True) as client:
                resp = client.get(url, headers=headers)
                ctype = (resp.headers.get("content-type") or "").lower()
                if resp.status_code >= 400:
                    return None, f"HTTP {resp.status_code}"
                if "html" not in ctype and "xml" not in ctype:
                    return None, f"Non-HTML content-type: {ctype}"
                final_url = str(resp.url)
                cat, _ = self._classify_url(final_url)
                page = CrawledPage(
                    url=final_url,
                    status_code=resp.status_code,
                    html=resp.text,
                    page_category=cat,
                )
                self._page_cache[url] = page
                self._page_cache[final_url] = page
                return page, None
        except Exception as exc:
            return None, str(exc)

    def crawl_company(self, website_url: str, domain: str) -> tuple[list[CrawledPage], list[str]]:
        pages: list[CrawledPage] = []
        errors: list[str] = []

        home_page, home_err = self._fetch(website_url)
        if not home_page:
            if home_err:
                errors.append(f"{website_url}: {home_err}")
            return pages, errors

        pages.append(home_page)
        visited_urls = {website_url.rstrip("/"), home_page.url.rstrip("/")}
        links = self._discover_priority_links(home_page.html, home_page.url, domain)

        for url, _cat, _score in links:
            if len(pages) >= self.max_pages:
                break
            norm = url.rstrip("/")
            if norm in visited_urls:
                continue
            visited_urls.add(norm)

            if self.crawl_delay_seconds > 0:
                time.sleep(self.crawl_delay_seconds)
            page, err = self._fetch(url)
            if page:
                if page.url.rstrip("/") not in {p.url.rstrip("/") for p in pages}:
                    pages.append(page)
            elif err:
                errors.append(f"{url}: {err}")

        return pages, errors
