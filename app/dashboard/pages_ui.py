from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pandas as pd
import streamlit as st

from app.config import TARGET_COUNTRIES, TARGET_INDUSTRIES, TARGET_SERVICES, get_settings
from app.dashboard.api_client import APIError, get_api_client
from app.dashboard.queries import save_manual_review
from app.database import get_connection
from app.exports.complete_export import QUALIFICATION_THRESHOLD_SCORE, export_complete_intelligence

BUYER_MODELS = {"PRODUCT_COMPANY", "NON_TECH_BUSINESS"}
VENDOR_MODELS = {"IT_SERVICES_VENDOR", "SOFTWARE_DEVELOPMENT_AGENCY", "CONSULTING_VENDOR"}


def _go_to_page(page_name: str, campaign_id: int | None = None) -> None:
    if campaign_id is not None:
        st.session_state["active_campaign_id"] = int(campaign_id)
    st.session_state["nav_page"] = page_name


def _paginate(items: list[Any], key_prefix: str, page_size: int = 12) -> list[Any]:
    if len(items) <= page_size:
        return items
    total_pages = max(1, (len(items) + page_size - 1) // page_size)
    page_num = st.number_input(
        f"Page (1–{total_pages})", min_value=1, max_value=total_pages, value=1, key=f"{key_prefix}_page"
    )
    start = (int(page_num) - 1) * page_size
    return items[start : start + page_size]


def _model_role_label(business_model: str | None) -> str:
    bm = (business_model or "UNKNOWN").upper()
    if bm in BUYER_MODELS:
        return f"Potential Buyer ({bm})"
    if bm in VENDOR_MODELS:
        return f"IT/Software Vendor ({bm})"
    return f"Unknown ({bm})"


def render_overview_page() -> None:
    st.subheader("Lead Discovery & Outreach Workspace")
    client = get_api_client()
    settings = get_settings()
    try:
        m = client.get_overview()
        camp_m = client.get_campaign_metrics()
        out_m = client.get_outreach_metrics()
        all_companies = client.list_companies()
        all_contacts = client.list_contacts()
        gmail = client.get_gmail_status()
    except APIError as exc:
        st.error(str(exc))
        return

    campaigns = camp_m.get("campaigns", [])

    # --- 1. Quick Run Section right on the Home Page ---
    with st.container(border=True):
        st.markdown("#### 1. Run Lead Discovery Campaign")
        with st.form("home_quick_run_form"):
            r1, r2, r3, r4 = st.columns([2, 1, 2, 2])
            q_name = r1.text_input("Campaign Name", value="B2B Lead Run")
            q_target = r2.number_input("Target Leads", min_value=1, max_value=100, value=10)
            q_countries = r3.multiselect(
                "Countries",
                options=list(TARGET_COUNTRIES.keys()),
                default=["IN", "SG"],
                format_func=lambda c: f"{TARGET_COUNTRIES[c]} ({c})",
            )
            q_industries = r4.multiselect(
                "Industries",
                options=TARGET_INDUSTRIES,
                default=["Fintech", "Healthcare Technology", "SaaS"],
            )
            run_clicked = st.form_submit_button("▶ Run Lead Discovery", type="primary")

        if run_clicked:
            if len(q_name.strip()) < 2 or not q_countries or not q_industries:
                st.error("Provide a campaign name and select at least one country and industry.")
            else:
                try:
                    created = client.create_campaign(
                        {
                            "name": q_name.strip(),
                            "target_lead_count": int(q_target),
                            "countries": q_countries,
                            "industries": q_industries,
                            "min_employees": settings.min_employees,
                            "max_employees": settings.max_employees,
                            "services": TARGET_SERVICES[:5],
                            "min_score": 60,
                            "max_discovery_attempts": max(5, int(q_target)),
                            "max_pages_per_company": settings.max_pages_per_company,
                        }
                    )
                    cid = int(created["id"])
                    st.session_state["active_campaign_id"] = cid
                    started = client.run_campaign(cid)
                    st.success(f"Campaign #{cid} ('{started['name']}') is now RUNNING in background.")
                    st.button("Open Live Monitor →", on_click=_go_to_page, args=("Live Campaign Monitor", cid))
                except APIError as exc:
                    st.error(str(exc))

    # --- 2. Verified Companies & Public Emails (Tabular Format) ---
    st.markdown("#### 2. Verified Companies & Public Contact Table")
    email_by_company: dict[int, list[str]] = {}
    phone_by_company: dict[int, list[str]] = {}
    source_by_company: dict[int, str] = {}
    for ct in all_contacts:
        cid_key = int(ct["company_id"])
        if ct.get("email"):
            email_by_company.setdefault(cid_key, []).append(ct["email"])
        if ct.get("phone"):
            phone_by_company.setdefault(cid_key, []).append(ct["phone"])
        if ct.get("source_url") and cid_key not in source_by_company:
            source_by_company[cid_key] = ct["source_url"]

    f1, f2, f3 = st.columns([2, 1, 1])
    scope_choice = f1.selectbox(
        "Show Companies From",
        ["All Verified & Researched Companies"] + [f"Campaign #{c['id']}: {c['name']}" for c in campaigns],
        key="home_tbl_scope",
    )
    only_with_email = f2.checkbox("Only with Public Email ID", value=False, key="home_only_email")
    only_verified = f3.checkbox("Only Verified Identity", value=False, key="home_only_ver")

    if scope_choice == "All Verified & Researched Companies":
        table_companies = all_companies
    else:
        sc_cid = int(scope_choice.split("#", 1)[1].split(":", 1)[0])
        try:
            table_companies = client.get_campaign_companies(sc_cid)
        except APIError:
            table_companies = []

    table_rows = []
    for c in table_companies:
        cid_val = int(c["id"])
        emails = email_by_company.get(cid_val, [])
        phones = phone_by_company.get(cid_val, [])
        if only_with_email and not emails:
            continue
        if only_verified and c.get("identity_status") != "VERIFIED":
            continue
        table_rows.append(
            {
                "ID": cid_val,
                "Company Name": c["company_name"],
                "Email ID": ", ".join(dict.fromkeys(emails)) if emails else "CONTACT_NOT_FOUND",
                "Phone": phones[0] if phones else "",
                "Website": f"https://{c['official_domain']}" if c.get("official_domain") else "",
                "Country": c["country"],
                "Industry": c.get("industry") or "UNKNOWN",
                "Business Model": _model_role_label(c.get("business_model")),
                "Score": c["total_score"] if c.get("total_score") is not None else "N/A",
                "Qualification": c.get("classification") or "UNSCORED",
                "Identity": c.get("identity_status") or "UNKNOWN",
                "Source URL": source_by_company.get(cid_val) or c.get("identity_source_url") or "",
            }
        )

    if table_rows:
        st.dataframe(table_rows, use_container_width=True, hide_index=True)
    else:
        st.info("No companies match this filter yet. Click **▶ Run Lead Discovery** above or uncheck filters.")

    # --- 3. Send Mail Section ---
    with st.container(border=True):
        st.markdown("#### 3. Approve & Send Mail (Gmail OAuth 2.0)")
        g_col1, g_col2 = st.columns([3, 1])
        if gmail.get("connected"):
            g_col1.success(f"Gmail Connected: **{gmail.get('email_address')}**")
        else:
            g_col1.warning(
                f"Gmail Status: **{gmail.get('status')}** — Configure `secrets/gmail_client_secret.json` and connect Gmail to send."
            )
        if not gmail.get("connected") and g_col2.button("Connect Gmail", key="home_connect_gmail"):
            try:
                client.connect_gmail()
                st.rerun()
            except APIError as exc:
                st.error(str(exc))

        if campaigns:
            sel_out_cid = st.selectbox(
                "Select Campaign for Outreach",
                options=[c["id"] for c in campaigns],
                format_func=lambda x: next((f"#{c['id']} — {c['name']} ({c['status']})" for c in campaigns if c["id"] == x), str(x)),
                key="home_out_cid",
            )
            b1, b2, b3 = st.columns(3)
            if b1.button("Generate Personalized Drafts", key="home_gen_drafts"):
                try:
                    gres = client.generate_emails(int(sel_out_cid))
                    st.success(f"Processed {gres['processed']} qualified leads.")
                except APIError as exc:
                    st.error(str(exc))

            confirm_auto_send = b2.checkbox("Confirm sending to approved campaign drafts", key="home_confirm_send")
            if b3.button("✉ Send Mail", type="primary", disabled=not confirm_auto_send, key="home_send_mail"):
                try:
                    drafts = client.list_campaign_drafts(int(sel_out_cid))
                    pending = [d["id"] for d in drafts if d["status"] in ("GENERATED", "PENDING_APPROVAL")]
                    if pending:
                        client.approve_emails_batch(int(sel_out_cid), pending)
                    sres = client.send_approved_emails(int(sel_out_cid))
                    st.json(sres)
                except APIError as exc:
                    st.error(str(exc))
        else:
            st.caption("Run a campaign above to generate personalized drafts and send mail.")

    # --- 4. Selected Campaign vs All-Time KPI Summary ---
    st.markdown("#### 4. Database & Pipeline Summary")
    a1, a2, a3, a4, a5 = st.columns(5)
    a1.metric("All-Time Companies", m["total_companies"])
    a2.metric("Verified Identity", m["verified_identity"])
    a3.metric("Public Contacts", m["total_contacts"])
    a4.metric("Evidence Records", m["total_evidence"])
    a5.metric("Emails Sent", out_m["messages_by_status"].get("SENT", 0) + out_m["messages_by_status"].get("REPLIED", 0))

    q = m["qualification_counts"]
    scored_total = sum(q.values())
    unscored_count = max(0, m["total_companies"] - scored_total)
    ch1, ch2 = st.columns(2)
    with ch1:
        chart_rows = [{"Status": k, "Count": v} for k, v in q.items()]
        if unscored_count > 0:
            chart_rows.append({"Status": "UNSCORED", "Count": unscored_count})
        st.bar_chart(pd.DataFrame(chart_rows).set_index("Status"))
    with ch2:
        if m["industry_dist"]:
            st.bar_chart(pd.DataFrame(m["industry_dist"]).set_index("industry"))


def render_campaigns_page() -> None:
    st.subheader("Campaigns — Configure & Run")
    st.caption(
        "**How targets work:** `Target Qualified Leads` is the goal of qualified, deduplicated buyers. "
        "`Max Discovery Attempts` limits how many search queries are executed to find new candidates."
    )
    client = get_api_client()
    settings = get_settings()

    with st.form("create_run_campaign_form"):
        name = st.text_input("Campaign Name", value="India & Singapore B2B Outreach")
        col1, col2, col3 = st.columns(3)
        target_count = col1.number_input("Target Qualified Leads", min_value=1, max_value=200, value=30)
        min_score = col2.number_input("Minimum Qualification Score", min_value=0, max_value=100, value=60)
        max_attempts = col3.number_input("Max Discovery Attempts", min_value=1, max_value=100, value=15)

        countries = st.multiselect(
            "Target Countries",
            options=list(TARGET_COUNTRIES.keys()),
            default=["IN", "SG"],
            format_func=lambda c: f"{TARGET_COUNTRIES[c]} ({c})",
        )
        industries = st.multiselect(
            "Target Industries",
            options=TARGET_INDUSTRIES,
            default=["Fintech", "Healthcare Technology", "SaaS", "E-commerce"],
        )
        services = st.multiselect(
            "Target Services",
            options=TARGET_SERVICES,
            default=TARGET_SERVICES[:5],
        )
        e1, e2, e3 = st.columns(3)
        min_emp = e1.number_input("Min Employees", min_value=1, max_value=10000, value=settings.min_employees)
        max_emp = e2.number_input("Max Employees", min_value=1, max_value=50000, value=settings.max_employees)
        max_pages = e3.number_input("Max Pages / Company", min_value=1, max_value=20, value=settings.max_pages_per_company)

        submitted = st.form_submit_button("RUN CAMPAIGN", type="primary")

    if int(target_count) > int(max_attempts) * 3:
        st.warning(
            f"Note: Requesting {int(target_count)} qualified leads with {int(max_attempts)} discovery attempts "
            "may finish as PARTIALLY_COMPLETED if free search yields fewer qualifying buyers."
        )

    if submitted:
        if len(name.strip()) < 2:
            st.error("Campaign name must be at least 2 characters.")
        elif not countries:
            st.error("Select at least one target country.")
        elif not industries:
            st.error("Select at least one target industry.")
        elif min_emp > max_emp:
            st.error("Minimum employees cannot exceed maximum employees.")
        else:
            try:
                created = client.create_campaign(
                    {
                        "name": name.strip(),
                        "target_lead_count": int(target_count),
                        "countries": countries,
                        "industries": industries,
                        "min_employees": int(min_emp),
                        "max_employees": int(max_emp),
                        "services": services or TARGET_SERVICES,
                        "min_score": int(min_score),
                        "max_discovery_attempts": int(max_attempts),
                        "max_pages_per_company": int(max_pages),
                    }
                )
                cid = int(created["id"])
                st.session_state["active_campaign_id"] = cid
                started = client.run_campaign(cid)
                st.success(f"Campaign #{cid} ('{started['name']}') started in background (status: {started['status']}).")
                st.button(
                    f"Open Live Campaign Monitor for #{cid} →",
                    on_click=_go_to_page,
                    args=("Live Campaign Monitor", cid),
                    type="primary",
                )
            except APIError as exc:
                st.error(str(exc))

    try:
        campaigns = client.list_campaigns()
        if campaigns:
            st.markdown("### Existing Campaigns")
            st.dataframe(
                [
                    {
                        "ID": c["id"],
                        "Name": c["name"],
                        "Status": c["status"],
                        "Target": c["target_lead_count"],
                        "Discovered": c["companies_discovered"],
                        "Researched": c["companies_researched"],
                        "Qualified": c["qualified_leads_count"],
                        "Created": c["created_at"][:19],
                    }
                    for c in campaigns
                ],
                use_container_width=True,
                hide_index=True,
            )
    except APIError as exc:
        st.warning(str(exc))


def render_live_monitor_page() -> None:
    st.subheader("Live Campaign Monitor")
    client = get_api_client()
    try:
        campaigns = client.list_campaigns()
    except APIError as exc:
        st.error(str(exc))
        return

    if not campaigns:
        st.info("No campaigns created yet. Create and run a campaign first.")
        st.button("Go to Campaigns →", on_click=_go_to_page, args=("Campaigns",))
        return

    default_id = st.session_state.get("active_campaign_id")
    ids = [c["id"] for c in campaigns]
    default_idx = ids.index(default_id) if default_id in ids else 0
    selected_id = st.selectbox(
        "Select Campaign",
        options=ids,
        index=default_idx,
        format_func=lambda cid: next((f"#{c['id']} — {c['name']} ({c['status']})" for c in campaigns if c["id"] == cid), str(cid)),
    )
    st.session_state["active_campaign_id"] = selected_id

    try:
        prog = client.get_campaign_progress(int(selected_id))
    except APIError as exc:
        st.error(str(exc))
        return

    m1, m2, m3, m4 = st.columns(4)
    m1.metric("Campaign Status", prog["status"])
    m2.metric("Target Qualified Leads", prog["target_lead_count"])
    m3.metric("Current Qualified Leads", prog["qualified_leads_count"])
    m4.metric("Discovery Attempts", f"{prog.get('discovery_attempts_used', 0)} / {prog.get('max_discovery_attempts', 0)}")

    n1, n2, n3, n4 = st.columns(4)
    n1.metric("New Companies Discovered", prog["companies_discovered"])
    n2.metric("Research Completed", prog["companies_researched"])
    n3.metric("Contacts Extracted", prog.get("contacts_found", 0))
    n4.metric("Drafts Generated", prog.get("drafts_generated", 0))

    r1, r2, r3 = st.columns(3)
    r1.metric("Rejected (Low Priority)", prog["rejected_count"])
    r2.metric("Awaiting Review", prog["review_count"])
    r3.metric("Last Activity", (prog.get("last_activity_at") or "N/A")[:19])

    if prog.get("completion_reason"):
        if prog["status"] == "PARTIALLY_COMPLETED":
            st.warning(f"Partial completion: {prog['completion_reason']}")
        elif prog["status"] == "FAILED":
            st.error(f"Campaign failed: {prog['completion_reason']}")
        else:
            st.info(f"Status note: {prog['completion_reason']}")

    b1, b2, b3, b4 = st.columns(4)
    if b1.button("Pause", disabled=prog["status"] != "RUNNING"):
        client.pause_campaign(int(selected_id))
        st.rerun()
    if b2.button("Resume", disabled=prog["status"] != "PAUSED"):
        client.resume_campaign(int(selected_id))
        st.rerun()
    if b3.button("Cancel", disabled=prog["status"] not in ("CREATED", "RUNNING", "PAUSED")):
        client.cancel_campaign(int(selected_id))
        st.rerun()
    if b4.button("Refresh Progress"):
        st.rerun()

    st.markdown("#### Explore This Campaign's Results")
    nav1, nav2, nav3 = st.columns(3)
    nav1.button("View Campaign Leads →", on_click=_go_to_page, args=("Lead Intelligence", int(selected_id)), key="lm_leads")
    nav2.button("View Campaign Contacts →", on_click=_go_to_page, args=("Contacts", int(selected_id)), key="lm_cts")
    nav3.button("View Campaign Drafts →", on_click=_go_to_page, args=("Email Outreach", int(selected_id)), key="lm_drafts")

    if prog.get("stages"):
        st.markdown("#### Current Pipeline Stages")
        st.dataframe(prog["stages"], use_container_width=True, hide_index=True)

    if prog.get("rejected_companies"):
        with st.expander(f"Rejected Companies ({len(prog['rejected_companies'])})"):
            st.dataframe(prog["rejected_companies"], use_container_width=True, hide_index=True)

    if prog.get("recent_errors"):
        with st.expander(f"Recent Company Errors ({len(prog['recent_errors'])})"):
            st.dataframe(prog["recent_errors"], use_container_width=True, hide_index=True)


def render_lead_intelligence_page() -> None:
    st.subheader("Lead Intelligence — Discovered & Qualified Companies")
    client = get_api_client()
    try:
        campaigns = client.list_campaigns()
        scope_opts = ["All Companies"] + [f"Campaign #{c['id']}: {c['name']}" for c in campaigns]
        active_cid = st.session_state.get("active_campaign_id")
        default_scope_idx = 0
        if active_cid:
            for i, opt in enumerate(scope_opts):
                if opt.startswith(f"Campaign #{active_cid}:"):
                    default_scope_idx = i
                    break

        scope = st.selectbox("Campaign Scope", scope_opts, index=default_scope_idx)
        if scope == "All Companies":
            companies = client.list_companies()
        else:
            cid = int(scope.split("#", 1)[1].split(":", 1)[0])
            companies = client.get_campaign_companies(cid)
    except APIError as exc:
        st.error(str(exc))
        return

    if not companies:
        st.info(
            "No companies found for this scope yet. "
            "If you just started a campaign, check **Live Campaign Monitor** or select **All Companies**."
        )
        return

    f1, f2, f3, f4, f5 = st.columns(5)
    search = f1.text_input("Search name or website")
    sel_country = f2.selectbox("Country", ["All"] + sorted({c["country"] for c in companies if c.get("country")}))
    sel_ind = f3.selectbox("Industry", ["All"] + sorted({c.get("industry") or "UNKNOWN" for c in companies}))
    sel_cls = f4.selectbox("Qualification", ["All", "HIGH PRIORITY", "POTENTIAL", "REVIEW", "LOW PRIORITY", "UNSCORED"])
    sel_ct = f5.selectbox("Contact Availability", ["All", "Has Email", "Has Phone", "Has Email or Phone", "No Contact"])

    filtered = []
    q = search.strip().lower()
    for c in companies:
        if q and q not in (c.get("company_name") or "").lower() and q not in (c.get("official_domain") or "").lower():
            continue
        if sel_country != "All" and c.get("country") != sel_country:
            continue
        if sel_ind != "All" and (c.get("industry") or "UNKNOWN") != sel_ind:
            continue
        if sel_cls != "All" and (c.get("classification") or "UNSCORED") != sel_cls:
            continue
        em_cnt = int(c.get("email_count") or 0)
        ph_cnt = int(c.get("phone_count") or 0)
        if sel_ct == "Has Email" and em_cnt == 0:
            continue
        if sel_ct == "Has Phone" and ph_cnt == 0:
            continue
        if sel_ct == "Has Email or Phone" and (em_cnt + ph_cnt) == 0:
            continue
        if sel_ct == "No Contact" and (em_cnt + ph_cnt) > 0:
            continue
        filtered.append(c)

    st.dataframe(
        [
            {
                "ID": c["id"],
                "Company Name": c["company_name"],
                "Website": c.get("official_domain") or "UNRESOLVED",
                "Country": c["country"],
                "Industry": c.get("industry") or "UNKNOWN",
                "Employees": c["employee_count"] if c.get("employee_count") is not None else "UNKNOWN",
                "Buyer vs Vendor": _model_role_label(c.get("business_model")),
                "Score": c["total_score"] if c.get("total_score") is not None else "N/A",
                "Category": c.get("classification") or "UNSCORED",
                "Email / Phone": f"{int(c.get('email_count') or 0)} email / {int(c.get('phone_count') or 0)} phone",
                "Potential Need": c.get("recommended_service") or "Not established",
            }
            for c in _paginate(filtered, "li", page_size=15)
        ],
        use_container_width=True,
        hide_index=True,
    )

    if not filtered:
        st.info("No companies match the selected filters.")
        return

    selected_cid = st.selectbox(
        "Open Company Detail View",
        options=[c["id"] for c in filtered],
        format_func=lambda cid: next((f"#{c['id']} — {c['company_name']} ({c.get('official_domain')})" for c in filtered if c["id"] == cid), str(cid)),
    )
    try:
        detail = client.get_company_detail(int(selected_cid))
    except APIError as exc:
        st.error(str(exc))
        return

    comp = detail["company"]
    role_badge = _model_role_label(comp.get("business_model"))
    if (comp.get("business_model") or "") in VENDOR_MODELS:
        st.warning(f"Vendor Notice: **{comp['company_name']}** is classified as `{role_badge}` — do not treat its own service offerings as external buying intent.")
    elif (comp.get("business_model") or "") in BUYER_MODELS:
        st.success(f"Buyer Profile: **{comp['company_name']}** is classified as `{role_badge}`.")

    tabs = st.tabs(["Overview & Research", "Supporting Evidence", "Business Signals", "Qualification", "Contacts", "Email Drafts", "Human Review"])
    with tabs[0]:
        st.write(f"**Company:** {comp['company_name']} (`{comp.get('official_domain') or 'UNRESOLVED'}`)")
        st.write(f"**Identity Status:** `{comp.get('identity_status', 'UNKNOWN')}` | **Research Status:** `{comp.get('research_status', 'UNKNOWN')}`")
        st.write(f"**Employee Count:** {comp['employee_count'] if comp.get('employee_count') is not None else 'UNKNOWN'} (`{comp.get('employee_count_status')}`)")
        st.write(f"**Description:** {comp.get('description') or 'UNKNOWN'}")
        st.write(f"**Services:** {comp.get('services') or 'None'} | **Technologies:** {comp.get('technologies') or 'None'}")
    with tabs[1]:
        if detail["evidence"]:
            st.dataframe(detail["evidence"], use_container_width=True, hide_index=True)
        else:
            st.info("No evidence stored for this company.")
    with tabs[2]:
        if detail["signals"]:
            st.dataframe(detail["signals"], use_container_width=True, hide_index=True)
        else:
            st.info("No business signals detected.")
    with tabs[3]:
        if detail["lead_score"]:
            ls = detail["lead_score"]
            st.metric("Total Score", f"{ls['total_score']} / 100", ls["classification"])
            st.write(
                f"ICP: `{ls['icp_fit_score']}/20` | Industry: `{ls['industry_fit_score']}/15` | "
                f"Service: `{ls['service_fit_score']}/25` | Intent: `{ls['business_intent_score']}/20` | "
                f"Evidence: `{ls['evidence_strength_score']}/20`"
            )
            st.write(f"**Explanation:** {ls['explanation']}")
        else:
            st.info("Not yet scored.")
        if detail["service_matches"]:
            st.markdown("**Evidence-Backed Service Matches**")
            st.dataframe(detail["service_matches"], use_container_width=True, hide_index=True)
    with tabs[4]:
        if detail["contacts"]:
            st.dataframe(detail["contacts"], use_container_width=True, hide_index=True)
        else:
            st.info("No public contacts extracted (`CONTACT_NOT_FOUND`).")
    with tabs[5]:
        drafts = detail.get("email_drafts", [])
        if drafts:
            st.dataframe(drafts, use_container_width=True, hide_index=True)
        else:
            st.info("No email drafts generated for this company yet.")
    with tabs[6]:
        mr_status = st.selectbox("Manual Review Status", ["PENDING", "APPROVED", "REJECTED", "NEEDS_MORE_RESEARCH"], key="li_mr")
        mr_notes = st.text_input("Notes", key="li_mr_notes")
        if st.button("Save Review Decision", key="li_mr_btn"):
            with get_connection() as conn:
                save_manual_review(conn, company_id=int(selected_cid), review_status=mr_status, reviewer_notes=mr_notes)
            st.success("Saved manual review decision (AI assessment preserved).")


def render_contacts_page() -> None:
    st.subheader("Contacts — Publicly Extracted Business Contacts")
    st.caption(
        "Status definitions: `PUBLICLY_LISTED` (found on public page, not mailbox-verified) · "
        "`FORMAT_VALID` · `DOMAIN_CHECKED` · `MAILBOX_VERIFIED` · `UNVERIFIED` · `UNKNOWN`."
    )
    client = get_api_client()
    try:
        campaigns = client.list_campaigns()
        scope_opts = ["All Companies"] + [f"Campaign #{c['id']}: {c['name']}" for c in campaigns]
        active_cid = st.session_state.get("active_campaign_id")
        default_idx = 0
        if active_cid:
            for i, opt in enumerate(scope_opts):
                if opt.startswith(f"Campaign #{active_cid}:"):
                    default_idx = i
                    break
        scope = st.selectbox("Campaign Scope", scope_opts, index=default_idx, key="ct_scope")
        if scope == "All Companies":
            contacts = client.list_contacts()
        else:
            cid = int(scope.split("#", 1)[1].split(":", 1)[0])
            contacts = client.get_campaign_contacts(cid)
    except APIError as exc:
        st.error(str(exc))
        return

    if not contacts:
        st.info("No contacts extracted for this scope yet. Run a campaign or switch to **All Companies**.")
        return

    f1, f2 = st.columns(2)
    avail = f1.selectbox("Contact Availability", ["All", "Has Email", "Has Phone", "Named Person"])
    qual = f2.selectbox("Company Qualification", ["All", "HIGH PRIORITY", "POTENTIAL", "REVIEW", "LOW PRIORITY"])

    filtered = []
    for c in contacts:
        if avail == "Has Email" and not c.get("email"):
            continue
        if avail == "Has Phone" and not c.get("phone"):
            continue
        if avail == "Named Person" and not c.get("person_name"):
            continue
        if qual != "All" and c.get("classification") != qual:
            continue
        filtered.append(c)

    st.dataframe(
        [
            {
                "Company": c["company_name"],
                "Contact Name": c.get("person_name") or "",
                "Role": c.get("job_title") or "",
                "Email": c.get("email") or "",
                "Email Status": c.get("email_status") or "UNKNOWN",
                "Email Source URL": c.get("email_source_url") or c.get("source_url") or "",
                "Phone": c.get("phone") or "",
                "Phone Source URL": c.get("phone_source_url") or "",
            }
            for c in _paginate(filtered, "ct", page_size=20)
        ],
        use_container_width=True,
        hide_index=True,
    )


def render_email_outreach_page() -> None:
    st.subheader("Email Outreach — Draft Approval & Gmail Sending")
    client = get_api_client()
    try:
        campaigns = client.list_campaigns()
        gmail = client.get_gmail_status()
    except APIError as exc:
        st.error(str(exc))
        return

    with st.container(border=True):
        g1, g2, g3 = st.columns([2, 1, 1])
        if gmail.get("connected"):
            g1.success(f"Gmail Connected: **{gmail.get('email_address')}**")
        else:
            g1.warning(f"Gmail Status: **{gmail.get('status')}** (Client secrets configured: `{gmail.get('client_secrets_configured')}`)")
        if g2.button("Connect Gmail", disabled=gmail.get("connected", False)):
            try:
                client.connect_gmail()
                st.rerun()
            except APIError as exc:
                st.error(str(exc))
        if g3.button("Disconnect Gmail", disabled=not gmail.get("connected", False)):
            client.disconnect_gmail()
            st.rerun()

    if not campaigns:
        st.info("No campaigns found. Create and run a campaign first to generate drafts for qualified leads.")
        st.button("Go to Campaigns →", on_click=_go_to_page, args=("Campaigns",))
        return

    default_id = st.session_state.get("active_campaign_id")
    ids = [c["id"] for c in campaigns]
    idx = ids.index(default_id) if default_id in ids else 0
    cid = st.selectbox(
        "Campaign",
        options=ids,
        index=idx,
        format_func=lambda x: next((f"#{c['id']} — {c['name']} ({c['status']})" for c in campaigns if c["id"] == x), str(x)),
    )

    if st.button("Generate Personalized Drafts for Qualified Leads"):
        try:
            gen_res = client.generate_emails(int(cid))
            st.success(f"Processed {gen_res['processed']} qualified leads.")
            st.rerun()
        except APIError as exc:
            st.error(str(exc))

    try:
        drafts = client.list_campaign_drafts(int(cid))
    except APIError as exc:
        st.error(str(exc))
        return

    if not drafts:
        st.info(
            "No drafts generated for this campaign yet. "
            "Drafts are generated only for qualified leads with an eligible public email contact."
        )
        return

    st.markdown("### Campaign Drafts (Grouped by Company)")
    st.dataframe(
        [
            {
                "Draft ID": d["id"],
                "Company": d["company_name"],
                "Recipient": d["recipient_email"],
                "Service": d.get("recommended_service") or "",
                "Subject": d["subject"],
                "Status": d["status"],
                "Evidence IDs": d["supporting_evidence_ids"],
            }
            for d in drafts
        ],
        use_container_width=True,
        hide_index=True,
    )

    st.markdown("### Review, Edit & Approve Draft")
    draft_id = st.selectbox(
        "Select Draft",
        options=[d["id"] for d in drafts],
        format_func=lambda did: next((f"#{d['id']} — {d['company_name']} ({d['recipient_email']}) [{d['status']}]" for d in drafts if d["id"] == did), str(did)),
    )
    chosen = next(d for d in drafts if d["id"] == draft_id)
    st.caption(f"Personalization reason: {chosen.get('personalization_reason')} | Evidence IDs: {chosen.get('supporting_evidence_ids')}")

    new_subj = st.text_input("Subject", value=chosen["subject"], key=f"subj_{draft_id}")
    new_body = st.text_area("Email Body", value=chosen["body"], height=200, key=f"body_{draft_id}")

    a1, a2, a3 = st.columns(3)
    if a1.button("Save Changes", disabled=chosen["status"] == "SENT"):
        client.update_draft(int(draft_id), subject=new_subj, body=new_body)
        st.success("Draft updated.")
        st.rerun()
    if a2.button("Approve Draft", disabled=chosen["status"] in ("APPROVED", "SENT")):
        client.approve_draft(int(draft_id))
        st.success("Draft approved (not sent).")
        st.rerun()
    if a3.button("Reject Draft", disabled=chosen["status"] in ("CANCELLED", "SENT")):
        client.reject_draft(int(draft_id))
        st.warning("Draft rejected.")
        st.rerun()

    pending_ids = [d["id"] for d in drafts if d["status"] in ("GENERATED", "PENDING_APPROVAL")]
    if pending_ids:
        with st.expander("Batch Approve Drafts"):
            selected_batch = st.multiselect("Select Draft IDs to Approve", options=pending_ids, default=pending_ids)
            confirm_batch = st.checkbox("I confirm I want to approve the selected drafts (approval does not send emails).")
            if st.button("Approve Selected Drafts", disabled=not (selected_batch and confirm_batch)):
                res = client.approve_emails_batch(int(cid), selected_batch)
                st.success(f"Approved {res['approved_count']} drafts.")
                st.rerun()

    approved_drafts = [d for d in drafts if d["status"] == "APPROVED"]
    st.markdown("### Send Approved Emails via Gmail")
    if not approved_drafts:
        st.info("No APPROVED drafts ready to send.")
    else:
        st.write(f"**{len(approved_drafts)} APPROVED draft(s) ready:**")
        for ad in approved_drafts:
            st.write(f"- **#{ad['id']}** -> `{ad['recipient_email']}` | Subject: *{ad['subject']}* | Status: `{ad['status']}`")
        confirm_send = st.checkbox("I explicitly confirm sending these APPROVED drafts through my connected Gmail account.")
        if st.button("Send Approved Emails", type="primary", disabled=not confirm_send):
            try:
                send_res = client.send_approved_emails(int(cid))
                st.json(send_res)
            except APIError as exc:
                st.error(str(exc))


def render_outreach_tracking_page() -> None:
    st.subheader("Outreach Tracking & Replies")
    st.caption("Tracks sent status, Gmail message IDs, replies, bounces, and suppression list. Does not fabricate email-open tracking.")
    client = get_api_client()

    if st.button("Sync Replies from Gmail"):
        try:
            sync_res = client.sync_gmail_replies()
            st.success(f"Checked {sync_res['checked']} threads: {sync_res['replied']} replied, {sync_res['bounced']} bounced.")
        except APIError as exc:
            st.error(str(exc))

    try:
        messages = client.list_outreach_messages()
        suppressed = client.list_suppression()
    except APIError as exc:
        st.error(str(exc))
        return

    st.markdown(f"### Outreach Messages ({len(messages)})")
    if messages:
        st.dataframe(
            [
                {
                    "ID": m["id"],
                    "Company": m["company_name"],
                    "Recipient": m["recipient_email"],
                    "Subject": m["subject"],
                    "Status": m["status"],
                    "Reply Status": m["reply_status"],
                    "Sent At": m.get("sent_at") or "",
                    "Gmail Message ID": m.get("gmail_message_id") or "",
                    "Last Error": m.get("last_error") or "",
                }
                for m in messages
            ],
            use_container_width=True,
            hide_index=True,
        )
    else:
        st.info("No emails have been sent yet.")

    st.markdown(f"### Suppression & Opt-Out List ({len(suppressed)})")
    if suppressed:
        st.dataframe(suppressed, use_container_width=True, hide_index=True)


def render_exports_page() -> None:
    st.subheader("Exports — CSV & Excel Lead Intelligence")
    st.info(
        f"Qualification threshold for `qualified_leads.csv`: "
        f"`total_score >= {QUALIFICATION_THRESHOLD_SCORE}` AND `classification IN ('HIGH PRIORITY', 'POTENTIAL')`."
    )
    if st.button("Generate All 8 Export Files"):
        res = export_complete_intelligence()
        st.session_state["last_exports"] = res
        st.success("Generated all 7 CSV files and the 8-sheet Excel workbook.")

    res = st.session_state.get("last_exports")
    if res:
        st.dataframe(
            [{"File": k, "Rows": v, "Path": res["files"][k]} for k, v in res["counts"].items()],
            use_container_width=True,
            hide_index=True,
        )
        for fname, fpath in res["files"].items():
            p = Path(fpath)
            if p.exists():
                st.download_button(label=f"Download {fname}", data=p.read_bytes(), file_name=fname, key=f"dl_{fname}")


def render_settings_page() -> None:
    st.subheader("Settings & System Health")
    client = get_api_client()
    try:
        sys_stat = client.get_system_status()
    except APIError as exc:
        st.error(str(exc))
        return

    db = sys_stat["database"]
    ol = sys_stat["ollama"]
    gm = sys_stat["gmail"]

    c1, c2, c3 = st.columns(3)
    c1.metric("SQLite Database", "Ready" if db["ok"] else "Error", f"{db['table_count']} tables")
    c2.metric("Ollama Runtime", "Running" if ol["running"] else "Offline", ol["model"])
    c3.metric("Gmail OAuth", gm["status"], gm.get("email_address") or "Not connected")

    if st.button("Test Local Llama 3"):
        try:
            res = client.test_ollama()
            st.success(f"Connected in {res['total_duration_ms']} ms")
            st.json(res["parsed"])
        except APIError as exc:
            st.error(str(exc))

    st.markdown("### Database Table Row Counts")
    st.dataframe(
        [{"Table": k, "Rows": v} for k, v in db["row_counts"].items()],
        use_container_width=True,
        hide_index=True,
    )
