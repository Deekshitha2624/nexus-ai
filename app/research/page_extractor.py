from __future__ import annotations

import re
from dataclasses import dataclass, field

import trafilatura
from bs4 import BeautifulSoup

TECH_KEYWORDS: list[str] = [
    "AWS",
    "Azure",
    "Google Cloud",
    "GCP",
    "Kubernetes",
    "Docker",
    "Python",
    "Java",
    "Node.js",
    "React",
    "Angular",
    ".NET",
    "SAP",
    "Salesforce",
    "Snowflake",
    "Databricks",
    "Power BI",
    "Tableau",
    "AI",
    "Machine Learning",
    "Generative AI",
    "Cybersecurity",
    "SOC 2",
    "ISO 27001",
    "DevOps",
    "CI/CD",
    "Microservices",
    "SaaS",
]

SERVICE_KEYWORDS: list[str] = [
    "Custom Software Development",
    "SaaS",
    "Cloud",
    "Mobile App",
    "Data Analytics",
    "Business Intelligence",
    "Cybersecurity",
    "IT Consulting",
    "Digital Transformation",
    "QA & Testing",
    "AI & ML",
    "DevOps",
    "ERP",
    "CRM",
    "SEO",
]

HQ_RE = re.compile(
    r"(?:Headquarters|Head Office|Registered Office|Corporate Office)\s*[:\-–]?\s*([A-Z][A-Za-z0-9,.\-\s]{4,90})",
    re.IGNORECASE,
)


@dataclass
class PageExtraction:
    url: str
    page_category: str
    main_text: str
    description: str | None = None
    services: list[str] = field(default_factory=list)
    products: list[str] = field(default_factory=list)
    technologies: list[str] = field(default_factory=list)
    headquarters: str | None = None


def extract_page_content(html: str, url: str, page_category: str) -> PageExtraction:
    soup = BeautifulSoup(html, "lxml")
    main_text = trafilatura.extract(html, include_comments=False, include_tables=False) or ""
    if not main_text:
        main_text = soup.get_text(" ", strip=True)
    main_text = re.sub(r"\s+", " ", main_text).strip()

    meta_desc = None
    desc_tag = soup.find("meta", attrs={"name": "description"}) or soup.find(
        "meta", attrs={"property": "og:description"}
    )
    if desc_tag and desc_tag.get("content"):
        meta_desc = desc_tag["content"].strip()[:400]

    description = meta_desc or (main_text[:350] if main_text else None)

    found_tech = [
        tech
        for tech in TECH_KEYWORDS
        if re.search(rf"\b{re.escape(tech)}\b", main_text, re.IGNORECASE)
    ]

    found_services: list[str] = []
    if page_category in ("services", "solutions", "homepage", "about", "about-us"):
        for svc in SERVICE_KEYWORDS:
            if re.search(rf"\b{re.escape(svc)}\b", main_text, re.IGNORECASE):
                found_services.append(svc)

    found_products: list[str] = []
    if page_category in ("products", "solutions", "homepage"):
        for h in soup.find_all(["h1", "h2", "h3"]):
            heading = h.get_text(" ", strip=True)
            if 3 <= len(heading) <= 60 and any(
                w in heading.lower() for w in ("platform", "suite", "cloud", "studio", "crm", "erp", "analytics", "ai")
            ):
                if heading not in found_products:
                    found_products.append(heading)

    hq_match = HQ_RE.search(main_text)
    headquarters = hq_match.group(1).strip(" ,.-")[:120] if hq_match else None

    return PageExtraction(
        url=url,
        page_category=page_category,
        main_text=main_text,
        description=description,
        services=found_services[:12],
        products=found_products[:10],
        technologies=found_tech[:15],
        headquarters=headquarters,
    )
