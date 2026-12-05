from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pandas as pd

from app.config import get_settings
from app.database import get_connection
from app.signals.schema import ensure_phase4_schema


def _fetch_export_dataframes(db_path: Path | None = None) -> dict[str, pd.DataFrame]:
    settings = get_settings()
    resolved_db = db_path or settings.database_path
    with get_connection(resolved_db) as conn:
        ensure_phase4_schema(conn)

        jobs_rows = [
            dict(r)
            for r in conn.execute(
                """
                SELECT c.company_name, c.official_domain, c.country, jp.ats_provider,
                       jp.job_title, jp.department, jp.location, jp.employment_type,
                       jp.seniority, jp.skills_json, jp.posted_at, jp.job_url,
                       jp.source_board_url, jp.retrieved_at
                FROM job_postings jp
                JOIN companies c ON c.id = jp.company_id
                ORDER BY c.id, jp.id
                """
            ).fetchall()
        ]

        signal_rows = [
            dict(r)
            for r in conn.execute(
                """
                SELECT c.company_name, c.official_domain, c.country, c.industry,
                       bs.signal_category, bs.classification, bs.confidence,
                       bs.summary, bs.evidence_excerpt, bs.related_services,
                       bs.publication_date, bs.source_url, bs.source_title,
                       bs.evidence_id, bs.detected_at
                FROM business_signals bs
                JOIN companies c ON c.id = bs.company_id
                ORDER BY c.id, bs.id
                """
            ).fetchall()
        ]

        summary_rows: list[dict[str, Any]] = []
        companies = conn.execute("SELECT * FROM companies ORDER BY id ASC").fetchall()
        for comp in companies:
            cid = int(comp["id"])
            post_cnt = conn.execute("SELECT COUNT(*) FROM job_postings WHERE company_id = ?", (cid,)).fetchone()[0]
            sig_cnt = conn.execute("SELECT COUNT(*) FROM business_signals WHERE company_id = ?", (cid,)).fetchone()[0]
            fact_cnt = conn.execute(
                "SELECT COUNT(*) FROM business_signals WHERE company_id = ? AND classification = 'FACT'", (cid,)
            ).fetchone()[0]
            inf_cnt = conn.execute(
                "SELECT COUNT(*) FROM business_signals WHERE company_id = ? AND classification = 'INFERENCE'", (cid,)
            ).fetchone()[0]
            assess = conn.execute(
                "SELECT relevant_services_json, limitations, assessed_at FROM signal_assessments WHERE company_id = ? ORDER BY id DESC LIMIT 1",
                (cid,),
            ).fetchone()
            rel_svcs = ""
            limitations = ""
            assessed_at = ""
            if assess:
                try:
                    parsed_svcs = json.loads(assess["relevant_services_json"] or "[]")
                    rel_svcs = ", ".join(s.get("service_name", "") for s in parsed_svcs if isinstance(s, dict))
                except Exception:
                    rel_svcs = ""
                limitations = assess["limitations"] or ""
                assessed_at = assess["assessed_at"] or ""

            summary_rows.append(
                {
                    "company_name": comp["company_name"],
                    "official_domain": comp["official_domain"],
                    "country": comp["country"],
                    "industry": comp["industry"],
                    "research_status": comp["research_status"],
                    "job_postings_count": post_cnt,
                    "business_signals_count": sig_cnt,
                    "fact_signals_count": fact_cnt,
                    "inference_signals_count": inf_cnt,
                    "ai_relevant_services": rel_svcs,
                    "ai_limitations": limitations,
                    "assessed_at": assessed_at,
                }
            )

    jobs_cols = [
        "company_name", "official_domain", "country", "ats_provider", "job_title",
        "department", "location", "employment_type", "seniority", "skills_json",
        "posted_at", "job_url", "source_board_url", "retrieved_at",
    ]
    sig_cols = [
        "company_name", "official_domain", "country", "industry", "signal_category",
        "classification", "confidence", "summary", "evidence_excerpt", "related_services",
        "publication_date", "source_url", "source_title", "evidence_id", "detected_at",
    ]
    sum_cols = [
        "company_name", "official_domain", "country", "industry", "research_status",
        "job_postings_count", "business_signals_count", "fact_signals_count",
        "inference_signals_count", "ai_relevant_services", "ai_limitations", "assessed_at",
    ]

    return {
        "job_postings": pd.DataFrame(jobs_rows, columns=jobs_cols),
        "business_signals": pd.DataFrame(signal_rows, columns=sig_cols),
        "company_signal_summaries": pd.DataFrame(summary_rows, columns=sum_cols),
    }


def export_signals_reports(
    *,
    db_path: Path | None = None,
    output_dir: Path | None = None,
) -> dict[str, str]:
    settings = get_settings()
    out_dir = output_dir or (settings.base_dir / "exports")
    out_dir.mkdir(parents=True, exist_ok=True)
    dfs = _fetch_export_dataframes(db_path)

    paths: dict[str, str] = {}
    for name, df in dfs.items():
        csv_path = out_dir / f"{name}.csv"
        df.to_csv(csv_path, index=False, encoding="utf-8-sig")
        paths[f"{name}_csv"] = str(csv_path)

    xlsx_path = out_dir / "nexus_business_signals.xlsx"
    with pd.ExcelWriter(xlsx_path, engine="openpyxl") as writer:
        dfs["company_signal_summaries"].to_excel(writer, sheet_name="Company Summaries", index=False)
        dfs["business_signals"].to_excel(writer, sheet_name="Business Signals", index=False)
        dfs["job_postings"].to_excel(writer, sheet_name="Job Postings", index=False)
    paths["excel_workbook"] = str(xlsx_path)

    return paths
