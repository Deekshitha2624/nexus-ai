from __future__ import annotations

from app.research.contact_extractor import extract_emails_and_phones, extract_leadership
from app.research.page_extractor import extract_page_content


def test_extracts_mailto_tel_and_visible_contacts_without_guessing() -> None:
    html = """
    <html>
      <body>
        <p>Reach our sales team at <a href="mailto:sales@acmeindia.in">sales@acmeindia.in</a></p>
        <p>Support: info@acmeindia.in | Ignore: icon@2x.png | test@example.com</p>
        <p>Call us: <a href="tel:+91-80-4123-4567">+91 80 4123 4567</a></p>
        <p>Copyright 2020-2026 Acme India</p>
      </body>
    </html>
    """
    emails, phones = extract_emails_and_phones(html, "https://acmeindia.in/contact")
    email_addrs = [e.email for e in emails]
    assert "sales@acmeindia.in" in email_addrs
    assert "info@acmeindia.in" in email_addrs
    assert "test@example.com" not in email_addrs
    assert "icon@2x.png" not in email_addrs
    assert all(e.status == "PUBLICLY_LISTED" for e in emails)
    assert all(e.source_url == "https://acmeindia.in/contact" for e in emails)

    phone_vals = [p.phone for p in phones]
    assert any("4123" in p for p in phone_vals)
    assert not any("2020-2026" in p for p in phone_vals)


def test_extracts_leadership_only_when_explicitly_named() -> None:
    html = """
    <html>
      <body>
        <div class="team-card">
          <h3>Ananya Sharma</h3>
          <p>Co-Founder &amp; CTO</p>
        </div>
        <div class="team-card">
          <h3>Our Engineering Team</h3>
          <p>We build cloud software.</p>
        </div>
      </body>
    </html>
    """
    leaders = extract_leadership(html, "https://acmeindia.in/leadership", "leadership")
    assert len(leaders) == 1
    assert leaders[0].person_name == "Ananya Sharma"
    assert "Founder" in leaders[0].job_title or "CTO" in leaders[0].job_title
    assert leaders[0].source_url == "https://acmeindia.in/leadership"


def test_extracts_page_services_and_technologies() -> None:
    html = """
    <html>
      <head><meta name="description" content="Acme builds Cloud and SaaS analytics on AWS and Python." /></head>
      <body>
        <main>
          <h1>Cloud &amp; Custom Software Development</h1>
          <p>We use AWS, Kubernetes, Python, and React to deliver SaaS and Cybersecurity solutions.</p>
        </main>
      </body>
    </html>
    """
    extracted = extract_page_content(html, "https://acmeindia.in/services", "services")
    assert extracted.description is not None
    assert "AWS" in extracted.technologies
    assert "Python" in extracted.technologies
    assert "Custom Software Development" in extracted.services
