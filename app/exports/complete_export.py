from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pandas as pd
from openpyxl.utils import get_column_letter

from app.config import get_settings
from app.dashboard.queries import get_overview_metrics, get_review_queue, prepare_all_schemas
from app.database import get_connection

QUALIFICATION_THRESHOLD_SCORE = 60
QUALIFICATION_ALLOWED_CLASSES = ("HIGH PRIORITY", "POTENTIAL")


def build_complete_export_dataframes(db_path: Path | None = None) -> dict[str, Any]:
    settings = get_settings()
    resolved_db = db_path or settings.database_path
    with get_connection(resolved_db) as conn:
        prepare_all_schemas(conn)
        metrics = get_overview_metrics(conn)

        overview_rows = [
            {"Metric": "Total Discovered Companies", "Value": metrics["total_companies"]},
            {"Metric": "Companies with Verified Identity", "Value": metrics["verified_identity"]},
            {"Metric": "Companies Researched", "Value": metrics["researched"]},
            {"Metric": "Companies Awaiting Review", "Value": metrics["awaiting_review"]},
            {"Metric": "HIGH PRIORITY", "Value": metrics["qualification_counts"]["HIGH PRIORITY"]},
            {"Metric": "POTENTIAL", "Value": metrics["qualification_counts"]["POTENTIAL"]},
            {"Metric": "REVIEW", "Value": metrics["qualification_counts"]["REVIEW"]},
            {"Metric": "LOW PRIORITY", "Value": metrics["qualification_counts"]["LOW PRIORITY"]},
            {"Metric": "Total Contacts", "Value": metrics["total_contacts"]},
            {"Metric": "Total Business Signals", "Value": metrics["total_signals"]},
            {"Metric": "Total Evidence Records", "Value": metrics["total_evidence"]},
            {"Metric": "Qualification Threshold", "Value": f"score >= {QUALIFICATION_THRESHOLD_SCORE} AND classification IN {QUALIFICATION_ALLOWED_CLASSES}"},
        ]

        companies = conn.execute(
            """
            SELECT c.*, ls.icp_fit_score, ls.industry_fit_score, ls.service_fit_score,
                   ls.business_intent_score, ls.evidence_strength_score, ls.total_score,
                   ls.classification, ls.explanation AS score_explanation, ls.scored_at,
                   mr.review_status AS manual_review_status, mr.reviewer_notes
            FROM companies c
            LEFT JOIN lead_scores ls ON ls.company_id = c.id
            LEFT JOIN manual_reviews mr ON mr.company_id = c.id
            ORDER BY c.id ASC
            """
        ).fetchall()

        all_companies_rows: list[dict[str, Any]] = []
        qualification_rows: list[dict[str, Any]] = []
        qualified_rows: list[dict[str, Any]] = []

        for c in companies:
            cid = int(c["id"])
            matched_services = [
                r["service_name"]
                for r in conn.execute("SELECT service_name FROM service_matches WHERE company_id = ?", (cid,)).fetchall()
            ]
            sig_list = [
                r["signal_category"]
                for r in conn.execute("SELECT signal_category FROM business_signals WHERE company_id = ?", (cid,)).fetchall()
            ]
            ev_rows = conn.execute("SELECT id, source_url FROM evidence WHERE company_id = ?", (cid,)).fetchall()
            ev_ids = [str(r["id"]) for r in ev_rows]
            ev_urls = list(dict.fromkeys(r["source_url"] for r in ev_rows if r["source_url"]))

            ct_row = conn.execute(
                """
                SELECT person_name, job_title, email, phone, source_url
                FROM contacts WHERE company_id = ?
                ORDER BY (email IS NOT NULL) DESC, (person_name IS NOT NULL) DESC, id ASC LIMIT 1
                """,
                (cid,),
            ).fetchone()

            emp_display = c["employee_count"] if c["employee_count"] is not None else "UNKNOWN"
            score_val = c["total_score"]
            breakdown = (
                f"ICP:{c['icp_fit_score']}/20 | Ind:{c['industry_fit_score']}/15 | "
                f"Svc:{c['service_fit_score']}/25 | Int:{c['business_intent_score']}/20 | "
                f"Ev:{c['evidence_strength_score']}/20"
                if score_val is not None
                else "UNSCORED"
            )

            base_record = {
                "Company ID": cid,
                "Company Name": c["company_name"],
                "Domain": c["official_domain"] or "UNRESOLVED",
                "Country": c["country"],
                "Industry": c["industry"] or "UNKNOWN",
                "Employee Count": emp_display,
                "Employee Count Status": c["employee_count_status"],
                "Identity Status": c["identity_status"],
                "Research Status": c["research_status"],
                "Qualification Score": score_val if score_val is not None else "",
                "Score Breakdown": breakdown,
                "Classification": c["classification"] or "UNSCORED",
                "Manual Review Status": c["manual_review_status"] or "PENDING",
                "Matched Services": ", ".join(matched_services),
                "Business Signals": ", ".join(sig_list),
                "Primary Contact Name": ct_row["person_name"] if ct_row and ct_row["person_name"] else "",
                "Primary Contact Title": ct_row["job_title"] if ct_row and ct_row["job_title"] else "",
                "Primary Email": ct_row["email"] if ct_row and ct_row["email"] else "",
                "Primary Phone": ct_row["phone"] if ct_row and ct_row["phone"] else "",
                "Evidence IDs": ", ".join(ev_ids[:20]),
                "Evidence URLs": " | ".join(ev_urls[:10]),
                "Score Explanation": c["score_explanation"] or "",
                "Last Checked": c["scored_at"] or c["updated_at"],
            }
            all_companies_rows.append(base_record)
            qualification_rows.append(base_record)

            if (
                score_val is not None
                and int(score_val) >= QUALIFICATION_THRESHOLD_SCORE
                and c["classification"] in QUALIFICATION_ALLOWED_CLASSES
            ):
                qualified_rows.append(base_record)

        review_items = get_review_queue(conn)
        review_rows = [
            {
                "Company ID": item["id"],
                "Company Name": item["company_name"],
                "Domain": item["official_domain"] or "UNRESOLVED",
                "Country": item["country"],
                "Industry": item["industry"] or "UNKNOWN",
                "Employee Count": item["employee_count"] if item["employee_count"] is not None else "UNKNOWN",
                "Identity Status": item["identity_status"],
                "Qualification Score": item["total_score"] if item["total_score"] is not None else "",
                "AI Classification": item["classification"] or "UNSCORED",
                "Review Reasons": "; ".join(item["review_reasons"]),
                "Manual Review Status": item["effective_review_status"],
                "Reviewer Notes": item["reviewer_notes"] or "",
                "Reviewed At": item["reviewed_at"] or "",
            }
            for item in review_items
        ]

        contact_rows = [
            {
                "Company ID": r["company_id"],
                "Company Name": r["company_name"],
                "Domain": r["official_domain"],
                "Country": r["country"],
                "Contact Name": r["person_name"] or "",
                "Role/Title": r["job_title"] or "",
                "Department": r["department"] or "",
                "Public Email": r["email"] or "",
                "Email Status": r["email_status"],
                "Phone": r["phone"] or "",
                "Source URL": r["source_url"],
                "Date Found": r["date_found"],
            }
            for r in conn.execute(
                """
                SELECT ct.*, c.company_name, c.official_domain, c.country
                FROM contacts ct JOIN companies c ON c.id = ct.company_id
                ORDER BY c.id ASC, ct.id ASC
                """
            ).fetchall()
        ]

        signal_rows = [
            {
                "Company ID": r["company_id"],
                "Company Name": r["company_name"],
                "Domain": r["official_domain"],
                "Country": r["country"],
                "Signal Category": r["signal_category"],
                "Classification": r["classification"],
                "Strength": r["confidence"],
                "Summary": r["summary"],
                "Related Services": ", ".join(json.loads(r["related_services"] or "[]")),
                "Evidence ID": r["evidence_id"] or "",
                "Evidence Excerpt": r["evidence_excerpt"] or "",
                "Publication Date": r["publication_date"] or "",
                "Source URL": r["source_url"],
                "Detected At": r["detected_at"],
            }
            for r in conn.execute(
                """
                SELECT bs.*, c.company_name, c.official_domain, c.country
                FROM business_signals bs JOIN companies c ON c.id = bs.company_id
                ORDER BY c.id ASC, bs.id ASC
                """
            ).fetchall()
        ]

        evidence_rows = [
            {
                "Evidence ID": r["id"],
                "Company ID": r["company_id"],
                "Company Name": r["company_name"],
                "Source Type": r["source_type"],
                "Category": r["evidence_category"],
                "Fact Type": r["fact_type"],
                "Source URL": r["source_url"],
                "Extracted Text": r["extracted_text"],
                "Extracted At": r["extracted_at"],
            }
            for r in conn.execute(
                """
                SELECT e.*, c.company_name
                FROM evidence e JOIN companies c ON c.id = e.company_id
                ORDER BY e.company_id ASC, e.id ASC
                """
            ).fetchall()
        ]

        agent_rows = [
            {
                "Company ID": r["company_id"],
                "Company Name": r["company_name"],
                "Iteration": r["iteration"],
                "Missing Fields": ", ".join(json.loads(r["missing_fields"] or "[]")),
                "Pages Inspected": ", ".join(json.loads(r["pages_to_inspect"] or "[]")),
                "Rationale": r["rationale"],
                "Created At": r["created_at"],
            }
            for r in conn.execute(
                """
                SELECT p.*, c.company_name
                FROM ai_research_plans p JOIN companies c ON c.id = p.company_id
                ORDER BY p.company_id ASC, p.iteration ASC
                """
            ).fetchall()
        ]

    return {
        "overview": pd.DataFrame(overview_rows, columns=["Metric", "Value"]),
        "all_companies": pd.DataFrame(
            all_companies_rows,
            columns=[
                "Company ID", "Company Name", "Domain", "Country", "Industry",
                "Employee Count", "Employee Count Status", "Identity Status", "Research Status",
                "Qualification Score", "Score Breakdown", "Classification", "Manual Review Status",
                "Matched Services", "Business Signals", "Primary Contact Name", "Primary Contact Title",
                "Primary Email", "Primary Phone", "Evidence IDs", "Evidence URLs",
                "Score Explanation", "Last Checked",
            ],
        ),
        "qualified_leads": pd.DataFrame(
            qualified_rows,
            columns=[
                "Company ID", "Company Name", "Domain", "Country", "Industry",
                "Employee Count", "Employee Count Status", "Identity Status", "Research Status",
                "Qualification Score", "Score Breakdown", "Classification", "Manual Review Status",
                "Matched Services", "Business Signals", "Primary Contact Name", "Primary Contact Title",
                "Primary Email", "Primary Phone", "Evidence IDs", "Evidence URLs",
                "Score Explanation", "Last Checked",
            ],
        ),
        "qualification": pd.DataFrame(
            qualification_rows,
            columns=[
                "Company ID", "Company Name", "Domain", "Country", "Industry",
                "Employee Count", "Qualification Score", "Score Breakdown",
                "Classification", "Matched Services", "Score Explanation", "Last Checked",
            ],
        ),
        "review_queue": pd.DataFrame(
            review_rows,
            columns=[
                "Company ID", "Company Name", "Domain", "Country", "Industry",
                "Employee Count", "Identity Status", "Qualification Score", "AI Classification",
                "Review Reasons", "Manual Review Status", "Reviewer Notes", "Reviewed At",
            ],
        ),
        "company_contacts": pd.DataFrame(
            contact_rows,
            columns=[
                "Company ID", "Company Name", "Domain", "Country", "Contact Name",
                "Role/Title", "Department", "Public Email", "Email Status",
                "Phone", "Source URL", "Date Found",
            ],
        ),
        "business_signals": pd.DataFrame(
            signal_rows,
            columns=[
                "Company ID", "Company Name", "Domain", "Country", "Signal Category",
                "Classification", "Strength", "Summary", "Related Services",
                "Evidence ID", "Evidence Excerpt", "Publication Date", "Source URL", "Detected At",
            ],
        ),
        "company_evidence": pd.DataFrame(
            evidence_rows,
            columns=[
                "Evidence ID", "Company ID", "Company Name", "Source Type",
                "Category", "Fact Type", "Source URL", "Extracted Text", "Extracted At",
            ],
        ),
        "agent_research_history": pd.DataFrame(
            agent_rows,
            columns=[
                "Company ID", "Company Name", "Iteration", "Missing Fields",
                "Pages Inspected", "Rationale", "Created At",
            ],
        ),
    }


def _format_excel_sheet(ws: Any, df: pd.DataFrame) -> None:
    ws.freeze_panes = "A2"
    if ws.max_row >= 1 and ws.max_column >= 1:
        ws.auto_filter.ref = ws.dimensions
    for idx, col_name in enumerate(df.columns, start=1):
        max_len = len(str(col_name))
        if not df.empty:
            col_max = df[col_name].astype(str).map(len).max()
            max_len = max(max_len, int(col_max))
        ws.column_dimensions[get_column_letter(idx)].width = min(max(max_len + 4, 14), 52)


def export_complete_intelligence(
    *,
    db_path: Path | None = None,
    output_dir: Path | None = None,
) -> dict[str, Any]:
    settings = get_settings()
    out_dir = output_dir or (settings.base_dir / "exports")
    out_dir.mkdir(parents=True, exist_ok=True)
    dfs = build_complete_export_dataframes(db_path)

    csv_targets = [
        "all_companies",
        "qualified_leads",
        "review_queue",
        "company_contacts",
        "business_signals",
        "company_evidence",
        "agent_research_history",
    ]
    files: dict[str, str] = {}
    counts: dict[str, int] = {}

    for key in csv_targets:
        df = dfs[key]
        path = out_dir / f"{key}.csv"
        df.to_csv(path, index=False, encoding="utf-8-sig")
        files[f"{key}.csv"] = str(path)
        counts[f"{key}.csv"] = len(df)

    xlsx_path = out_dir / "nexus_complete_lead_intelligence.xlsx"
    sheet_map = [
        ("Overview", dfs["overview"]),
        ("Companies", dfs["all_companies"]),
        ("Qualification", dfs["qualification"]),
        ("Contacts", dfs["company_contacts"]),
        ("Business Signals", dfs["business_signals"]),
        ("Evidence", dfs["company_evidence"]),
        ("Agent History", dfs["agent_research_history"]),
        ("Review Queue", dfs["review_queue"]),
    ]
    with pd.ExcelWriter(xlsx_path, engine="openpyxl") as writer:
        for sheet_name, df in sheet_map:
            df.to_excel(writer, sheet_name=sheet_name, index=False)
            _format_excel_sheet(writer.sheets[sheet_name], df)

    files["nexus_complete_lead_intelligence.xlsx"] = str(xlsx_path)
    counts["nexus_complete_lead_intelligence.xlsx"] = len(dfs["all_companies"])

    return {"files": files, "counts": counts}
