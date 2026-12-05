from __future__ import annotations

import pytest

from app.discovery.identity_validator import (
    extract_explicit_employee_count,
    extract_identity_from_html,
    is_generic_or_seo_name,
)


@pytest.mark.parametrize(
    "bad_name",
    [
        "Home",
        "Company Information",
        "Software Company",
        "SAS Contact Information",
        "Software Development Company in India",
        "Offshore Software Development Company in India",
        "Welcome to Our Website",
        "Top 10 SaaS Companies",
        "",
        "   ",
    ],
)
def test_rejects_generic_titles_and_seo_phrases(bad_name: str) -> None:
    assert is_generic_or_seo_name(bad_name) is True


def test_extracts_real_name_from_jsonld_and_footer_over_generic_title() -> None:
    html = """
    <html>
      <head>
        <title>Home - Software Development Company in India</title>
        <meta property="og:site_name" content="Home" />
        <script type="application/ld+json">
          {"@context": "https://schema.org", "@type": "Organization", "legalName": "Mindfire Solutions Pvt. Ltd.", "name": "Mindfire Solutions"}
        </script>
      </head>
      <body>
        <h1>Leading Software Development Company in India</h1>
        <footer>© 2026 Mindfire Solutions Pvt. Ltd. All rights reserved.</footer>
      </body>
    </html>
    """
    candidates, _text = extract_identity_from_html(html, "https://www.mindfiresolutions.com/")
    assert len(candidates) >= 2
    best = sorted(candidates, key=lambda c: c.confidence, reverse=True)[0]
    assert best.name == "Mindfire Solutions Pvt. Ltd."
    assert best.source_url == "https://www.mindfiresolutions.com/"


def test_employee_count_only_when_explicit_never_inferred() -> None:
    count, excerpt = extract_explicit_employee_count("We are a global team of 250+ engineers building SaaS.")
    assert count == 250
    assert excerpt is not None

    no_count, _ = extract_explicit_employee_count("We are a leading enterprise cloud company with global offices.")
    assert no_count is None
