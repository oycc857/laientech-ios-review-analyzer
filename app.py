from __future__ import annotations

import json
import os
from pathlib import Path

import pandas as pd
import streamlit as st
from dotenv import load_dotenv

from core.ai_analysis import run_model_analysis
from core.reviews import (
    clean_reviews,
    collect_us_reviews,
    dataframe_records,
    extract_app_id,
    normalize_import,
)
from core.validation import trace_rows, validate_traceability

ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / ".env")

st.set_page_config(page_title="iOS Review → Product Plan", page_icon="📱", layout="wide")
st.title("📱 iOS App Review Analysis & Version Planner")
st.caption("US App Store reviews → cleaning → dynamic AI analysis → PRD/version plan → traceable test cases")

with st.sidebar:
    st.header("Input")
    app_url = st.text_input(
        "U.S. App Store URL",
        value="https://apps.apple.com/us/app/workout-for-women-home-gym/id839285684",
    )
    goal = st.text_area(
        "Analysis goal / constraint",
        value="Focus on actionable usability and subscription-friction problems. Keep the update plan small.",
        height=100,
    )
    pages = st.slider("Live review pages", min_value=1, max_value=10, value=3, help="The app uses up to 10 logical review batches; when RSS is unavailable the public review-page fallback may return fewer rows.")
    uploaded = st.file_uploader("Optional review dataset (.csv / .json)", type=["csv", "json"])
    use_cached_demo = st.checkbox("Use bundled cached demo", value=False, help="Useful when external network/API access is unavailable. The cache is clearly labeled and does not replace live processing.")
    model = st.text_input("OpenAI model", value=os.getenv("OPENAI_MODEL", "gpt-5-mini"))
    start = st.button("Start", type="primary", use_container_width=True)

st.info(
    "The live collector always requests the **US storefront**. Upload mode accepts a compatible CSV/JSON schema and is intended for evaluator-provided unseen datasets."
)

if use_cached_demo:
    st.success("Offline cached demo is ON: this run will not call Apple or OpenAI. It uses bundled reviews and bundled analysis output only.")

if start:
    logs: list[dict[str, str]] = []
    progress = st.progress(0)
    stage = st.empty()

    try:
        stage.write("1/7 Determining analysis scope")
        progress.progress(8)
        if uploaded is not None:
            raw_reviews = normalize_import(uploaded.name, uploaded.getvalue())
            source_mode = f"uploaded:{uploaded.name}"
            logs.append({"level": "info", "message": f"Loaded {len(raw_reviews)} rows from uploaded dataset."})
        elif use_cached_demo:
            cache_path = ROOT / "sample_data" / "cached_us_reviews.csv"
            raw_reviews = pd.read_csv(cache_path).fillna("").to_dict(orient="records")
            source_mode = "bundled cached US App Store page sample"
            logs.append({"level": "info", "message": "Loaded bundled cached sample; live collection was intentionally skipped."})
        else:
            app_id = extract_app_id(app_url)
            stage.write("2/7 Collecting U.S. App Store reviews")
            progress.progress(18)
            collected = collect_us_reviews(app_id, pages=pages)
            raw_reviews = collected.reviews
            source_mode = "Apple US live reviews (RSS with documented App Store review-page fallback)"
            logs.extend({"level": "warning", "message": w} for w in collected.warnings)
            if raw_reviews:
                cache_file = ROOT / "sample_output" / f"last_live_reviews_{app_id}.csv"
                pd.DataFrame(raw_reviews).to_csv(cache_file, index=False)
                logs.append({"level": "info", "message": f"Saved local run cache: {cache_file.name}"})

        if not raw_reviews:
            raise RuntimeError("No review rows are available. Try upload mode, cached demo mode, or fewer live pages later.")

        stage.write("3/7 Cleaning, normalizing, and deduplicating")
        progress.progress(34)
        clean_df, cleaning_stats = clean_reviews(raw_reviews)
        clean_records = dataframe_records(clean_df)
        if not clean_records:
            raise RuntimeError("All rows were removed during cleaning; check the imported schema and review content.")
        logs.append({"level": "info", "message": f"Cleaning kept {len(clean_records)} of {len(raw_reviews)} rows."})

        stage.write("4/7 Running semantic analysis")
        progress.progress(52)
        if use_cached_demo:
            # Offline demo mode must be deterministic and network-independent.
            # Always bypass the model API even if .env contains a real key or a placeholder such as "replace_me".
            cached_path = ROOT / "sample_output" / "cached_analysis.json"
            analysis = json.loads(cached_path.read_text(encoding="utf-8"))
            model_meta = analysis.pop("_model_metadata", {
                "provider": "cached demo",
                "model": "not executed in this run",
                "api": "offline cache",
            })
            logs.append({
                "level": "info",
                "message": "Offline cached demo enabled: live collection and OpenAI API calls were intentionally skipped.",
            })
        else:
            analysis, model_meta = run_model_analysis(clean_records, goal, cleaning_stats, model=model)

        stage.write("5/7 Validating evidence and traceability")
        progress.progress(70)
        validated, validation_logs = validate_traceability(analysis, clean_records)
        logs.extend(validation_logs)

        stage.write("6/7 Building deliverables")
        progress.progress(86)
        result = {
            "run_metadata": {
                "source_mode": source_mode,
                "analysis_goal": goal,
                "cleaning_stats": cleaning_stats,
                "model": model_meta,
            },
            **validated,
        }
        trace = trace_rows(result)

        stage.write("7/7 Complete")
        progress.progress(100)

        k1, k2, k3, k4 = st.columns(4)
        k1.metric("Raw reviews", len(raw_reviews))
        k2.metric("Clean reviews", len(clean_records))
        k3.metric("Average rating", cleaning_stats.get("average_rating") or "N/A")
        k4.metric("Findings", len(result.get("findings", [])))

        tabs = st.tabs([
            "Raw Reviews", "Cleaned Data", "Topics & Findings", "PRD / Version Plan",
            "Test Cases", "Traceability", "Validation & Logs", "JSON Export",
        ])

        with tabs[0]:
            st.dataframe(pd.DataFrame(raw_reviews), use_container_width=True, hide_index=True)
        with tabs[1]:
            st.json(cleaning_stats)
            st.dataframe(clean_df, use_container_width=True, hide_index=True)
        with tabs[2]:
            st.subheader("Dynamic topics")
            for topic in result.get("topics", []):
                with st.expander(f"{topic.get('topic_id')} · {topic.get('name')} · {topic.get('confidence')}"):
                    st.write(topic.get("summary", ""))
                    st.write("Evidence:", topic.get("source_review_ids", []))
                    if topic.get("conflicting_review_ids"):
                        st.write("Conflicting evidence:", topic.get("conflicting_review_ids"))
                        st.caption(topic.get("conflict_summary", ""))
            st.subheader("Major findings")
            st.dataframe(pd.DataFrame(result.get("findings", [])), use_container_width=True, hide_index=True)
            if result.get("limitations"):
                st.warning("\n".join(f"• {x}" for x in result["limitations"]))
        with tabs[3]:
            st.subheader("Requirements")
            st.dataframe(pd.DataFrame(result.get("requirements", [])), use_container_width=True, hide_index=True)
            st.subheader("Version plan")
            st.dataframe(pd.DataFrame(result.get("version_plan", [])), use_container_width=True, hide_index=True)
        with tabs[4]:
            st.dataframe(pd.DataFrame(result.get("test_cases", [])), use_container_width=True, hide_index=True)
        with tabs[5]:
            trace_df = pd.DataFrame(trace)
            st.dataframe(trace_df, use_container_width=True, hide_index=True)
            missing_tests = trace_df[trace_df["test_case_ids"].eq("")] if not trace_df.empty else trace_df
            if not missing_tests.empty:
                st.warning(f"{len(missing_tests)} requirement(s) have no linked test case.")
            else:
                st.success("All retained requirements have linked test cases.")
        with tabs[6]:
            st.json(model_meta)
            st.dataframe(pd.DataFrame(logs), use_container_width=True, hide_index=True)
        with tabs[7]:
            output_text = json.dumps(result, ensure_ascii=False, indent=2)
            st.code(output_text, language="json")
            st.download_button("Download analysis.json", output_text, file_name="analysis.json", mime="application/json")

    except Exception as exc:
        progress.progress(100)
        stage.write("Run stopped with an error")
        st.error(f"{type(exc).__name__}: {exc}")
        if logs:
            st.dataframe(pd.DataFrame(logs), use_container_width=True, hide_index=True)
        st.caption("No conclusions were fabricated after the failure. Use upload mode or the clearly labeled cached demo if network/model access is unavailable.")
else:
    st.subheader("What this demo covers")
    st.markdown(
        """
- US App Store review collection without scraping visible review-page HTML
- CSV/JSON import for unseen evaluator datasets
- deterministic cleaning, normalization and deduplication
- model-driven dynamic topic discovery and evidence-grounded product analysis
- confidence, conflicting feedback and limitations
- PRD-style requirements with version planning
- requirement-linked test cases
- deterministic traceability validation and revision logs
- intermediate/final outputs in a runnable UI
        """
    )
