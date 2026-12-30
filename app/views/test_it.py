"""Test it page: plant a problem, watch step-by-step progress, and check Caught vs Missed."""

from datetime import date, timedelta
from pathlib import Path
import tempfile
from typing import Any
import duckdb
import pandas as pd
import streamlit as st

from app.ui import (
    get_streamlit_gemini_settings,
    load_all_weeks_summary,
    render_kpi_cards,
    render_ranked_causes_table,
    resolve_db_path,
    run_detector_investigation,
)
from eval.baseline import run_detector_baseline
from eval.materialize import materialize_case_db
from src.agent.agent import run_agent
from src.agent.env import DEFAULT_GEMINI_MODEL
from src.agent.llm_client import GeminiClient
from src.agent.tools import execute_tool
from src.config import (
    BASKET_PCT_CHANGE_THRESHOLD,
    BASKET_SCORE_THRESHOLD,
    PRICE_MIN_CATEGORY_ITEMS,
    PRICE_PCT_CHANGE_THRESHOLD,
    PRICE_SCORE_THRESHOLD,
    SEGMENT_MIN_ACTIVE_WEEKS,
    SEGMENT_MIN_MEDIAN_REVENUE,
    SEGMENT_PCT_CHANGE_THRESHOLD,
    SEGMENT_SCORE_THRESHOLD,
)

PROBLEM_CHOICES: list[tuple[str, str]] = [
    ("category_state_collapse", "Sales collapse in one state"),
    ("seller_stop", "Top seller stops selling"),
    ("category_price_drop", "Unit price drop in one category"),
    ("basket_shrink", "Smaller baskets (fewer items per order)"),
    ("data_fault_missing_day", "Missing day in order logs"),
    ("data_fault_duplicate_rows", "Duplicate order-item rows"),
    ("nothing_wrong", "Control (no problem planted)"),
]
LABEL_BY_KIND = dict(PROBLEM_CHOICES)

EXPECTED_CAUSE_TYPE = {
    "category_state_collapse": "segment_drop",
    "seller_stop": "segment_drop",
    "category_price_drop": "price_drop",
    "basket_shrink": "basket_shrink",
    "data_fault_missing_day": "data_fault",
    "data_fault_duplicate_rows": "data_fault",
    "nothing_wrong": "nothing_wrong",
}


@st.cache_data(show_spinner=False)
def _load_week_entities(db_path_str: str, target_week: str) -> dict[str, list[str]]:
    week_end = (date.fromisoformat(target_week) + timedelta(days=6)).isoformat()
    with duckdb.connect(db_path_str, read_only=True) as con:
        cats = [
            r[0]
            for r in con.execute(
                f"""
                SELECT COALESCE(t.product_category_name_english, p.product_category_name, 'unknown') AS cat
                FROM order_items i
                INNER JOIN order_revenue r ON i.order_id = r.order_id
                LEFT JOIN products p ON i.product_id = p.product_id
                LEFT JOIN product_category_name_translation t
                    ON p.product_category_name = t.product_category_name
                WHERE r.is_valid_revenue_order
                  AND r.order_purchase_date BETWEEN DATE '{target_week}' AND DATE '{week_end}'
                GROUP BY cat
                ORDER BY SUM(i.price) DESC
                LIMIT 20
                """
            ).fetchall()
        ]
        states = [
            r[0]
            for r in con.execute(
                f"""
                SELECT COALESCE(customer_state, 'unknown') AS st
                FROM order_revenue
                WHERE is_valid_revenue_order
                  AND order_purchase_date BETWEEN DATE '{target_week}' AND DATE '{week_end}'
                GROUP BY st
                ORDER BY SUM(item_revenue) DESC
                LIMIT 15
                """
            ).fetchall()
        ]
        sellers = [
            r[0]
            for r in con.execute(
                f"""
                SELECT i.seller_id
                FROM order_items i
                INNER JOIN order_revenue r ON i.order_id = r.order_id
                WHERE r.is_valid_revenue_order
                  AND r.order_purchase_date BETWEEN DATE '{target_week}' AND DATE '{week_end}'
                GROUP BY i.seller_id
                ORDER BY SUM(i.price) DESC
                LIMIT 15
                """
            ).fetchall()
        ]
    return {"categories": cats, "states": states, "sellers": sellers}


def _too_small_explanation(kind: str) -> str:
    if kind in ("category_state_collapse", "seller_stop"):
        return (
            f"The planted problem was too small to trigger the segment detector. "
            f"To avoid false alarms on normal weekly noise, scan_segments only flags segments "
            f"with at least R$ {SEGMENT_MIN_MEDIAN_REVENUE:,.0f} median weekly revenue, "
            f"{SEGMENT_MIN_ACTIVE_WEEKS} active prior weeks, a share drop of at least "
            f"{SEGMENT_PCT_CHANGE_THRESHOLD:.0f}%, and a robust score of at least {SEGMENT_SCORE_THRESHOLD:.1f}."
        )
    if kind == "category_price_drop":
        return (
            f"The planted price drop was too small or affected too few items to trigger check_basket_and_price. "
            f"A category price drop is only flagged when the category has at least {PRICE_MIN_CATEGORY_ITEMS} "
            f"median weekly items, a unit-price drop of at least {PRICE_PCT_CHANGE_THRESHOLD:.0f}%, "
            f"and a robust score of at least {PRICE_SCORE_THRESHOLD:.1f}."
        )
    if kind == "basket_shrink":
        return (
            f"The planted basket change did not cross the check_basket_and_price threshold "
            f"(items per order must shift by at least {BASKET_PCT_CHANGE_THRESHOLD:.1f}% with a "
            f"robust score of at least {BASKET_SCORE_THRESHOLD:.1f})."
        )
    return "The planted change fell below the strict detector thresholds designed to avoid false alarms."


def _evaluate_caught_or_missed(planted_kind: str, det_report: dict[str, Any]) -> tuple[str, str]:
    """Compare what was detected against what was planted."""
    pred_type = det_report["predicted_cause_type"]
    expected_type = EXPECTED_CAUSE_TYPE[planted_kind]

    if planted_kind == "nothing_wrong":
        if pred_type in ("nothing_wrong", "cannot_tell"):
            return "Caught (Control Passed)", "rcq-callout-rise"
        return "False Alarm", "rcq-callout-drop"

    if pred_type == expected_type:
        return "Caught", "rcq-callout-rise"
    if det_report.get("ranked_causes"):
        return "Partial / Different Cause Flagged", "rcq-callout-flag"
    return "Missed", "rcq-callout-drop"


def render_test_it() -> None:
    st.title("Test It: Plant a Problem")
    st.markdown(
        "Plant a controlled problem in an isolated temporary database copy and watch each "
        "verification step execute."
    )

    db_path = resolve_db_path()
    if db_path is None:
        st.error(
            "No database found. Build the compact app database first with "
            "`python -m src.build_app_db`."
        )
        return

    all_weeks_res = load_all_weeks_summary(str(db_path))
    scored_weeks = all_weeks_res["all_scored_weeks"]
    week_options = [w["target_week"] for w in scored_weeks]
    default_week = "2018-06-11" if "2018-06-11" in week_options else week_options[len(week_options) // 2]

    c1, c2 = st.columns(2)
    with c1:
        target_week = st.selectbox(
            "Base week (Monday start)",
            options=week_options,
            index=week_options.index(default_week),
        )
    with c2:
        kind = st.selectbox(
            "Problem to plant",
            options=[k for k, _ in PROBLEM_CHOICES],
            format_func=lambda k: LABEL_BY_KIND[k],
        )

    entities = _load_week_entities(str(db_path), target_week)
    mutation: dict[str, Any] = {"kind": kind}

    if kind == "category_state_collapse":
        p1, p2, p3 = st.columns(3)
        mutation["category"] = p1.selectbox("Category", options=entities["categories"])
        mutation["customer_state"] = p2.selectbox("Customer state", options=entities["states"])
        mutation["strength_pct"] = p3.slider("Drop strength (%)", 20, 100, 90, step=10)
    elif kind == "seller_stop":
        mutation["seller_id"] = st.selectbox("Seller ID (top sellers in week)", options=entities["sellers"])
    elif kind == "category_price_drop":
        p1, p2 = st.columns(2)
        mutation["category"] = p1.selectbox("Category", options=entities["categories"])
        mutation["strength_pct"] = p2.slider("Price drop (%)", 15, 80, 50, step=5)
    elif kind == "basket_shrink":
        mutation["strength_pct"] = st.slider(
            "Extra-item removal (% of multi-item rows)", 25, 100, 80, step=5
        )
    elif kind == "data_fault_missing_day":
        start_d = date.fromisoformat(target_week)
        day_opts = [(start_d + timedelta(days=i)).isoformat() for i in range(7)]
        mutation["target_day"] = st.selectbox("Day to delete", options=day_opts, index=2)
    elif kind == "data_fault_duplicate_rows":
        mutation["strength_pct"] = st.slider(
            "Duplicate row injection (% of week order_items)", 5, 50, 20, step=5
        )

    api_key, gemini_model = get_streamlit_gemini_settings()
    use_live = False
    if api_key:
        use_live = st.checkbox(
            f"Also run Live Gemini Agent ({gemini_model}) — uses API quota",
            value=False,
        )
    else:
        st.caption("Uses the Deterministic Detector (0 API calls).")

    if st.button("Plant problem and investigate", type="primary"):
        recipe = {
            "case_id": "interactive_case",
            "target_week": target_week,
            "mutations": [mutation],
        }
        week_end = (date.fromisoformat(target_week) + timedelta(days=6)).isoformat()

        with st.status("Running investigation checks...", expanded=True) as status:
            st.write("1. Reading baseline revenue for the target week...")
            baseline_cmp = execute_tool(db_path, "compare_periods", {"target_week": target_week})

            with tempfile.TemporaryDirectory(prefix="rcq_app_") as tmp_dir:
                st.write(f"2. Copying database and planting '{LABEL_BY_KIND[kind]}'...")
                case_db = materialize_case_db(recipe, db_path, Path(tmp_dir))

                st.write("3. Checking overall period revenue (compare_periods)...")
                _ = execute_tool(case_db, "compare_periods", {"target_week": target_week})

                st.write("4. Checking data quality for missing days and duplicate rows (check_data)...")
                _ = execute_tool(case_db, "check_data", {"start_date": target_week, "end_date": week_end})

                st.write("5. Scanning categories, states, sellers, basket size, and unit prices...")
                det_report = run_detector_investigation(case_db, target_week)
                _ = run_detector_baseline(case_db, target_week)

                agent_report = None
                if use_live and api_key:
                    st.write(f"6. Running Live Gemini Agent ({gemini_model})...")
                    client = GeminiClient(
                        api_key=api_key,
                        model=gemini_model or DEFAULT_GEMINI_MODEL,
                        thinking_level="MEDIUM",
                    )
                    agent_report = run_agent(
                        case_db, target_week, llm_client=client, agent_mode="sensitive"
                    )
            status.update(label="Investigation complete", state="complete", expanded=False)

        st.session_state["page2_last_run"] = {
            "recipe": recipe,
            "baseline_cmp": baseline_cmp,
            "det_report": det_report,
            "agent_report": agent_report,
        }

    last = st.session_state.get("page2_last_run")
    if not last:
        return

    baseline_cmp = last["baseline_cmp"]
    det = last["det_report"]
    mut_cmp = det["compare_periods"]
    planted = last["recipe"]["mutations"][0]
    planted_kind = planted["kind"]

    verdict, verdict_cls = _evaluate_caught_or_missed(planted_kind, det)

    st.subheader("Verdict: Caught vs Missed")
    st.markdown(
        f"""
        <div class="rcq-callout {verdict_cls}">
            <div class="rcq-label">Planted: {LABEL_BY_KIND[planted_kind]} · Result: {verdict}</div>
            <p style="margin:0 0 0.35rem 0;font-weight:600;">{det['headline']}</p>
            <p style="margin:0;">{det['finding']}</p>
        </div>
        """,
        unsafe_allow_html=True,
    )

    if planted_kind != "nothing_wrong" and verdict == "Missed":
        st.info(_too_small_explanation(planted_kind))

    delta_planted = mut_cmp["target_revenue"] - baseline_cmp["target_revenue"]
    score_str = f"{mut_cmp['robust_score']:+.2f}" if mut_cmp["robust_score"] is not None else "N/A"
    render_kpi_cards(
        [
            {
                "label": "Original Week Revenue",
                "value": f"R$ {baseline_cmp['target_revenue']:,.2f}",
            },
            {
                "label": "Mutated Week Revenue",
                "value": f"R$ {mut_cmp['target_revenue']:,.2f}",
                "delta": f"{delta_planted:+,.2f} BRL",
                "delta_tone": "neg" if delta_planted < 0 else ("pos" if delta_planted > 0 else "neutral"),
            },
            {
                "label": "Mutated Robust Score",
                "value": score_str,
            },
        ]
    )

    if det["ranked_causes"]:
        st.subheader("Detected Causes")
        render_ranked_causes_table(det["ranked_causes"])

    with st.expander("Technical details", expanded=False):
        st.markdown(f"**Planted recipe ({LABEL_BY_KIND[planted_kind]})**")
        st.json(planted)
        for key in ("compare_periods", "check_data", "scan_segments", "check_basket_and_price", "split_metric"):
            st.markdown(f"**{key}**")
            st.json({k: v for k, v in det[key].items() if k != "sql"})

    if last.get("agent_report"):
        ar = last["agent_report"]
        st.subheader("Live Gemini Agent Result")
        st.write(f"**Finding:** {ar['finding']} (API calls: {ar['api_calls']})")
        if ar.get("ranked_causes"):
            render_ranked_causes_table(ar["ranked_causes"])
