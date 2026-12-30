"""Page 2: Plant a synthetic problem and watch the step-by-step investigation."""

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
    resolve_db_path,
    run_detector_investigation,
)
from eval.materialize import materialize_case_db
from src.agent.agent import run_agent
from src.agent.llm_client import GeminiClient

MUTATION_KINDS = (
    "category_state_collapse",
    "seller_stop",
    "category_price_drop",
    "basket_shrink",
    "data_fault_missing_day",
    "data_fault_duplicate_rows",
    "nothing_wrong",
)


@st.cache_data(show_spinner=False)
def _load_week_entities(db_path_str: str, target_week: str) -> dict[str, list[str]]:
    """Fetch top categories, states, and sellers active in `target_week`."""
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


def render_page2() -> None:
    st.markdown(
        """
        <div class="rcq-hero">
            <h1>Plant a Problem &amp; Watch the Investigation</h1>
            <p>Inject a controlled fault into a temporary copy of the Olist database, then watch the investigation step by step.</p>
        </div>
        """,
        unsafe_allow_html=True,
    )

    db_path = resolve_db_path()
    if db_path is None:
        st.error(
            "No database found. Build the compact app database first by running:\n\n"
            "`python -m src.build_app_db`"
        )
        return

    all_weeks_res = load_all_weeks_summary(str(db_path))
    scored_weeks = all_weeks_res["all_scored_weeks"]
    week_options = [w["target_week"] for w in scored_weeks]
    default_week = "2018-06-11" if "2018-06-11" in week_options else week_options[len(week_options) // 2]

    c1, c2 = st.columns(2)
    with c1:
        target_week = st.selectbox(
            "Base Week (Monday start)",
            options=week_options,
            index=week_options.index(default_week),
        )
    with c2:
        kind = st.selectbox("Problem Type to Plant", options=list(MUTATION_KINDS))

    entities = _load_week_entities(str(db_path), target_week)
    mutation: dict[str, Any] = {"kind": kind}

    if kind == "category_state_collapse":
        p1, p2, p3 = st.columns(3)
        mutation["category"] = p1.selectbox("Category", options=entities["categories"])
        mutation["customer_state"] = p2.selectbox("Customer State", options=entities["states"])
        mutation["strength_pct"] = p3.slider("Drop Strength (%)", 20, 100, 90, step=10)
    elif kind == "seller_stop":
        mutation["seller_id"] = st.selectbox("Seller ID (top sellers in week)", options=entities["sellers"])
    elif kind == "category_price_drop":
        p1, p2 = st.columns(2)
        mutation["category"] = p1.selectbox("Category", options=entities["categories"])
        mutation["strength_pct"] = p2.slider("Price Drop (%)", 15, 80, 50, step=5)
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
        st.caption("Running with deterministic Detector Script (0 API calls). Add `GEMINI_API_KEY` to Streamlit secrets to enable live agent runs.")

    if st.button("Plant Problem & Investigate", type="primary"):
        recipe = {
            "case_id": "interactive_case",
            "target_week": target_week,
            "mutations": [mutation],
        }
        with st.spinner("Creating temporary database copy, planting problem, and investigating..."):
            baseline_cmp = run_detector_investigation(db_path, target_week)["compare_periods"]
            with tempfile.TemporaryDirectory(prefix="rcq_app_") as tmp_dir:
                case_db = materialize_case_db(recipe, db_path, Path(tmp_dir))
                det_report = run_detector_investigation(case_db, target_week)
                agent_report = None
                if use_live and api_key:
                    client = GeminiClient(
                        api_key=api_key,
                        model=gemini_model,
                        thinking_level="MEDIUM",
                    )
                    agent_report = run_agent(
                        case_db, target_week, llm_client=client, agent_mode="sensitive"
                    )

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

    st.subheader("1. Before vs After Planting")
    b1, b2, b3 = st.columns(3)
    b1.metric("Original Week Revenue", f"R$ {baseline_cmp['target_revenue']:,.2f}")
    delta_planted = mut_cmp["target_revenue"] - baseline_cmp["target_revenue"]
    b2.metric(
        "Mutated Week Revenue",
        f"R$ {mut_cmp['target_revenue']:,.2f}",
        delta=f"R$ {delta_planted:+,.2f} planted",
    )
    score_str = f"{mut_cmp['robust_score']:+.2f}" if mut_cmp["robust_score"] is not None else "N/A"
    b3.metric("Mutated Robust Score", score_str)

    st.subheader("2. Investigation Trace (Step by Step)")
    steps = [
        ("Step 1 · compare_periods", det["compare_periods"], "Check if total revenue is unusual vs prior 8 weeks."),
        ("Step 2 · check_data", det["check_data"], "Check for missing calendar days and duplicate keys/rows."),
        ("Step 3 · scan_segments", det["scan_segments"], "Scan category, customer_state, and seller revenue shares."),
        ("Step 4 · check_basket_and_price", det["check_basket_and_price"], "Check items per order and category unit prices."),
        ("Step 5 · split_metric", det["split_metric"], "Decompose total change into order_effect and aov_effect."),
    ]
    for title, payload, desc in steps:
        flagged_flag = False
        if "is_unusual" in payload:
            flagged_flag = bool(payload["is_unusual"])
        elif "target_window_issues" in payload:
            flagged_flag = bool(payload["target_window_issues"].get("has_issues"))
        elif "has_issues" in payload:
            flagged_flag = bool(payload["has_issues"])

        status_label = "FLAGGED" if flagged_flag else "normal"
        with st.expander(f"{title} — [{status_label}] {desc}", expanded=flagged_flag):
            if title.endswith("compare_periods"):
                st.json(
                    {
                        "target_revenue": payload["target_revenue"],
                        "prior_8w_median": payload["prior_8w_median"],
                        "pct_diff_vs_median": payload["pct_diff_vs_median"],
                        "robust_score": payload["robust_score"],
                        "is_unusual": payload["is_unusual"],
                    }
                )
            elif title.endswith("check_data"):
                st.json(payload.get("target_window_issues", {}))
            elif title.endswith("scan_segments"):
                st.write(f"Flagged segments: **{payload['flagged_count']}**")
                if payload["flagged_segments"]:
                    st.dataframe(pd.DataFrame(payload["flagged_segments"]), use_container_width=True)
            elif title.endswith("check_basket_and_price"):
                st.json(
                    {
                        "basket": payload["basket"],
                        "flagged_category_prices": payload["flagged_category_prices"],
                    }
                )
            elif title.endswith("split_metric"):
                st.json(
                    {
                        "total_change": payload["total_change"],
                        "order_effect": payload["order_effect"],
                        "aov_effect": payload["aov_effect"],
                    }
                )

    st.subheader("3. Planted Ground Truth vs Finding")
    g_col, d_col = st.columns(2)
    with g_col:
        st.markdown('<div class="rcq-card"><strong>Planted Recipe</strong></div>', unsafe_allow_html=True)
        st.json(planted)
    with d_col:
        st.markdown('<div class="rcq-card"><strong>Detector Finding (0 API calls)</strong></div>', unsafe_allow_html=True)
        st.write(det["finding"])
        if det["ranked_causes"]:
            st.dataframe(pd.DataFrame(det["ranked_causes"]), use_container_width=True)

    if last.get("agent_report"):
        ar = last["agent_report"]
        st.subheader("Live Gemini Agent Result")
        st.write(f"**Finding:** {ar['finding']} (API calls: {ar['api_calls']})")
        if ar.get("ranked_causes"):
            st.dataframe(pd.DataFrame(ar["ranked_causes"]), use_container_width=True)
