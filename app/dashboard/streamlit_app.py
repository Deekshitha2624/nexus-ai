from __future__ import annotations

import sys
from pathlib import Path

import streamlit as st

ROOT_DIR = Path(__file__).resolve().parent.parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from app.dashboard.pages_ui import (
    render_campaigns_page,
    render_contacts_page,
    render_email_outreach_page,
    render_exports_page,
    render_lead_intelligence_page,
    render_live_monitor_page,
    render_outreach_tracking_page,
    render_overview_page,
    render_settings_page,
)

st.set_page_config(page_title="NEXUS AI 2.0 — B2B Lead & Outreach", page_icon="🧭", layout="wide")

st.markdown(
    """
    <style>
    .nexus-hero {
        background: linear-gradient(135deg, #0f172a 0%, #1e293b 60%, #1d4ed8 100%);
        padding: 1.5rem 2rem;
        border-radius: 14px;
        color: #f8fafc;
        margin-bottom: 1.25rem;
        border: 1px solid rgba(148, 163, 184, 0.2);
    }
    .nexus-hero h1 {
        margin: 0;
        font-size: 1.75rem;
        font-weight: 700;
        letter-spacing: -0.02em;
        color: #ffffff;
    }
    .nexus-hero p {
        margin: 0.35rem 0 0 0;
        font-size: 0.95rem;
        color: #cbd5e1;
    }
    div[data-testid="stMetric"] {
        background-color: #f8fafc;
        border: 1px solid #e2e8f0;
        padding: 0.85rem 1rem;
        border-radius: 10px;
    }
    </style>
    <div class="nexus-hero">
        <h1>NEXUS AI 2.0 — Autonomous B2B Lead &amp; Outreach</h1>
        <p>Zero-Budget Local AI (Ollama llama3:latest) · FastAPI · SQLite · Gmail OAuth 2.0</p>
    </div>
    """,
    unsafe_allow_html=True,
)

PAGES = {
    "Overview": render_overview_page,
    "Campaigns": render_campaigns_page,
    "Live Campaign Monitor": render_live_monitor_page,
    "Lead Intelligence": render_lead_intelligence_page,
    "Contacts": render_contacts_page,
    "Email Outreach": render_email_outreach_page,
    "Outreach Tracking": render_outreach_tracking_page,
    "Exports": render_exports_page,
    "Settings": render_settings_page,
}

if "nav_page" not in st.session_state or st.session_state["nav_page"] not in PAGES:
    st.session_state["nav_page"] = "Overview"

selected_page = st.sidebar.radio("Navigation", list(PAGES.keys()), key="nav_page")
PAGES[selected_page]()
