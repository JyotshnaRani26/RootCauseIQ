"""Page 1: Explore a week — revenue, finding, charts, evidence & SQL, and limits."""

from pathlib import Path
from typing import Any
import matplotlib.pyplot as plt
import pandas as pd
import streamlit as st

from app.ui import (
    get_streamlit_gemini_settings,
    list_saved_agent_runs,
    load_all_weeks_summary,
    resolve_db_path,
    run_detector_investigation,
)
from src.agent.agent import run_agent
from src.agent.llm_client import GeminiClient
from src.tools.drill_down import VALID_DIMENSIONS


def _plot_weekly_trend(all_weeks: list[dict[str, Any]], selected_week: str) -> plt.Figure:
    df = pd.DataFrame(
        [
            {
                "week": pd.to_datetime(w["target_week"]),
                "week_str": w["target_week"],
                "revenue": w["target_revenue"],
                "median": w["prior_8w_median"],
                "is_unusual": w["is_unusual"],
            }
            for w in all_weeks
        ]
    )
    fig, ax = plt.subplots(figsize=(10.5, 3.8))
    ax.plot(df["week"], df["revenue"], color="#0F766E", linewidth=2.0, label="Weekly revenue (BRL)")
    ax.plot(
        df["week"],
        df["median"],
        color="#64748B",
        linewidth=1.4,
        linestyle="--",
        label="Prior 8-week median",
    )

    unusual = df[df["is_unusual"]]
    if not unusual.empty:
        ax.scatter(
            unusual["week"],
            unusual["revenue"],
            color="#D97706",
            s=45,
            zorder=4,
            label="Flagged unusual week",
        )

    sel = df[df["week_str"] == selected_week]
    if not sel.empty:
        ax.scatter(
            sel["week"],
            sel["revenue"],
            color="#B91C1C",
            s=110,
            zorder=5,
            edgecolor="#FFFFFF",
            linewidth=1.5,
            label=f"Selected ({selected_week})",
        )

    ax.set_title("Weekly Revenue vs Prior 8-Week Median", fontsize=11, fontweight="bold", pad=10)
    ax.set_ylabel("Revenue (BRL)")
    ax.yaxis.set_major_formatter(plt.FuncFormatter(lambda x, _: f"{x:,.0f}"))
    ax.grid(axis="y", linestyle="--", alpha=0.35)
    ax.legend(loc="upper left", frameon=True, fontsize=8.5)
    fig.tight_layout()
    return fig


def _plot_split_metric(split_res: dict[str, Any]) -> plt.Figure:
    labels = ["Total Change", "Order Effect", "AOV Effect"]
    values = [
        split_res["total_change"],
        split_res["order_effect"],
        split_res["aov_effect"],
    ]
    colors = [
        "#334155" if values[0] >= 0 else "#64748B",
        "#0F766E" if values[1] >= 0 else "#B91C1C",
        "#0F766E" if values[2] >= 0 else "#B91C1C",
    ]
    fig, ax = plt.subplots(figsize=(5.5, 3.6))
    bars = ax.bar(labels, values, color=colors, width=0.52)
    ax.axhline(0, color="#0F172A", linewidth=0.9)
    ax.set_title("Exact Order vs AOV Decomposition", fontsize=11, fontweight="bold", pad=10)
    ax.set_ylabel("Change vs 8w Mean (BRL)")
    ax.yaxis.set_major_formatter(plt.FuncFormatter(lambda x, _: f"{x:+,.0f}"))
    ax.grid(axis="y", linestyle="--", alpha=0.35)
    for bar, val in zip(bars, values):
        va = "bottom" if val >= 0 else "top"
        ax.text(
            bar.get_x() + bar.get_width() / 2,
            val,
            f"{val:+,.0f}",
            ha="center",
            va=va,
            fontsize=8.5,
            fontweight="bold",
        )
    fig.tight_layout()
    return fig


def _plot_drill_down(drill_res: dict[str, Any], metric: str) -> plt.Figure:
    rows = drill_res["by_actual_change"] if metric == "change" else drill_res["by_excess_change"]
    rows_rev = list(reversed(rows))
    segs = [r["segment"][:26] + "..." if len(r["segment"]) > 28 else r["segment"] for r in rows_rev]
    vals = [r[metric] for r in rows_rev]
    colors = ["#0F766E" if v >= 0 else "#B91C1C" for v in vals]

    fig, ax = plt.subplots(figsize=(6.5, 3.8))
    ax.barh(segs, vals, color=colors)
    ax.axvline(0, color="#0F172A", linewidth=0.9)
    title_metric = "Actual Change (BRL)" if metric == "change" else "Excess Change (BRL)"
    ax.set_title(
        f"Top Segments by {title_metric} ({drill_res['dimension']})",
        fontsize=11,
        fontweight="bold",
        pad=10,
    )
    ax.xaxis.set_major_formatter(plt.FuncFormatter(lambda x, _: f"{x:+,.0f}"))
    ax.grid(axis="x", linestyle="--", alpha=0.35)
    fig.tight_layout()
    return fig


def _render_evidence_and_sql(report: dict[str, Any], agent_override: dict[str, Any] | None) -> None:
    st.subheader("Evidence & DuckDB SQL")
    if agent_override and agent_override.get("evidence"):
        for idx, ev in enumerate(agent_override["evidence"], start=1):
            with st.expander(f"Evidence {idx}: {ev.get('tool', 'tool')} — {ev.get('claim', '')}"):
                sql_obj = ev.get("sql", "")
                if isinstance(sql_obj, dict):
                    for sql_name, sql_text in sql_obj.items():
                        st.caption(sql_name)
                        st.code(sql_text, language="sql")
                elif sql_obj:
                    st.code(str(sql_obj), language="sql")

    tool_tabs = st.tabs(
        ["compare_periods", "check_data", "split_metric", "scan_segments", "check_basket_and_price"]
    )
    tool_keys = [
        "compare_periods",
        "check_data",
        "split_metric",
        "scan_segments",
        "check_basket_and_price",
    ]
    for tab, key in zip(tool_tabs, tool_keys):
        res = report[key]
        with tab:
            if key == "compare_periods":
                st.json(
                    {
                        "target_week": res["target_week"],
                        "target_revenue": res["target_revenue"],
                        "prior_8w_median": res["prior_8w_median"],
                        "prior_8w_mean": res["prior_8w_mean"],
                        "diff_vs_median": res["diff_vs_median"],
                        "pct_diff_vs_median": res["pct_diff_vs_median"],
                        "robust_score": res["robust_score"],
                        "is_unusual": res["is_unusual"],
                    }
                )
            elif key == "check_data":
                tw = res.get("target_window_issues", {})
                st.json(
                    {
                        "target_window_issues": tw,
                        "tables_with_key_duplicates": res.get("tables_with_key_duplicates", []),
                        "tables_with_exact_duplicates": res.get("tables_with_exact_duplicates", []),
                    }
                )
            elif key == "split_metric":
                st.json(
                    {
                        "baseline": res["baseline"],
                        "target": res["target"],
                        "total_change": res["total_change"],
                        "order_effect": res["order_effect"],
                        "aov_effect": res["aov_effect"],
                        "reconciliation_diff": res["reconciliation_diff"],
                    }
                )
            elif key == "scan_segments":
                st.write(
                    f"Checked **{res['checked_segments_count']}** segments "
                    f"(filtered out {res['filtered_out_count']}), "
                    f"flagged **{res['flagged_count']}**."
                )
                if res["flagged_segments"]:
                    st.dataframe(pd.DataFrame(res["flagged_segments"]), use_container_width=True)
            elif key == "check_basket_and_price":
                st.json(
                    {
                        "basket": res["basket"],
                        "flagged_categories_count": res["flagged_categories_count"],
                        "flagged_category_prices": res["flagged_category_prices"],
                    }
                )

            sql_map = res.get("sql", {})
            if sql_map:
                with st.expander("View DuckDB SQL"):
                    for sql_name, sql_text in sql_map.items():
                        st.caption(sql_name)
                        st.code(sql_text, language="sql")


def render_page1() -> None:
    st.markdown(
        """
        <div class="rcq-hero">
            <h1>Explore a Week</h1>
            <p>Pick any scored week in the Olist dataset to inspect revenue, root-cause findings, charts, DuckDB SQL evidence, and what cannot be told.</p>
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
    week_labels = {}
    for w in scored_weeks:
        tag = ""
        if w["is_unusual"]:
            tag = f"  [{w['direction'].upper()} {w['pct_diff_vs_median']:+.1f}%]"
        week_labels[w["target_week"]] = f"{w['target_week']}  (R$ {w['target_revenue']:,.0f}){tag}"

    default_idx = week_options.index("2018-05-21") if "2018-05-21" in week_options else 0

    col_sel, col_mode = st.columns([2, 2])
    with col_sel:
        selected_week = st.selectbox(
            "Target Week (Monday start)",
            options=week_options,
            index=default_idx,
            format_func=lambda wk: week_labels[wk],
        )

    api_key, gemini_model = get_streamlit_gemini_settings()
    saved_runs = list_saved_agent_runs()

    mode_choices = ["Detector Script (0 API calls)"]
    if saved_runs:
        mode_choices.append("Saved Agent Run (0 API calls)")
    if api_key:
        mode_choices.append(f"Live Gemini Agent ({gemini_model})")

    with col_mode:
        selected_mode = st.radio(
            "Investigation Mode",
            options=mode_choices,
            horizontal=True,
        )
        if not api_key:
            st.caption("Live agent is disabled (no `GEMINI_API_KEY` in Streamlit secrets).")

    report = run_detector_investigation(db_path, selected_week)
    agent_override: dict[str, Any] | None = None

    if selected_mode.startswith("Saved Agent Run") and saved_runs:
        chosen_run = st.selectbox(
            "Choose a saved agent run",
            options=saved_runs,
            format_func=lambda r: r["label"],
        )
        agent_override = chosen_run["data"]
        st.info(
            f"Showing saved agent run `{Path(chosen_run['path']).name}` "
            f"(mode={agent_override.get('agent_mode', 'sensitive')}, "
            f"api_calls={agent_override.get('api_calls', 0)})."
        )
    elif selected_mode.startswith("Live Gemini Agent") and api_key:
        if st.button("Run Live Gemini Agent on Selected Week", type="primary"):
            with st.spinner("Running live Gemini agent..."):
                client = GeminiClient(
                    api_key=api_key,
                    model=gemini_model,
                    thinking_level="MEDIUM",
                )
                agent_override = run_agent(
                    db_path,
                    selected_week,
                    llm_client=client,
                    agent_mode="sensitive",
                )
                st.session_state[f"live_p1_{selected_week}"] = agent_override
        agent_override = st.session_state.get(f"live_p1_{selected_week}")

    cmp_res = report["compare_periods"]
    active_result = agent_override if agent_override is not None else report

    # KPI row
    k1, k2, k3, k4, k5 = st.columns(5)
    k1.metric("Target Revenue", f"R$ {cmp_res['target_revenue']:,.2f}")
    k2.metric(
        "vs Prior 8w Median",
        f"R$ {cmp_res['diff_vs_median']:+,.2f}",
        delta=f"{cmp_res['pct_diff_vs_median']:+.2f}%",
    )
    k3.metric("Orders", f"{cmp_res['target_orders']:,}")
    aov_val = f"R$ {cmp_res['target_aov']:,.2f}" if cmp_res["target_aov"] is not None else "N/A"
    k4.metric("AOV", aov_val)
    score_val = f"{cmp_res['robust_score']:+.2f}" if cmp_res["robust_score"] is not None else "N/A"
    k5.metric("Robust Score", score_val)

    # Finding banner
    pred_type = active_result.get("predicted_cause_type", "cannot_tell")
    if pred_type == "nothing_wrong":
        banner_cls = "rcq-banner-normal"
    elif cmp_res.get("direction") == "spike":
        banner_cls = "rcq-banner-spike"
    else:
        banner_cls = "rcq-banner-drop"

    st.markdown(
        f"""
        <div class="{banner_cls}">
            <div>
                <span class="rcq-badge">Cause: {pred_type}</span>
                <span class="rcq-badge">Confidence: {active_result.get('confidence', 'medium')}</span>
                <span class="rcq-badge">API calls: {active_result.get('api_calls', 0)}</span>
            </div>
            <p style="margin:0.55rem 0 0 0; font-size:1.02rem; font-weight:600;">
                {active_result.get('finding', '')}
            </p>
        </div>
        """,
        unsafe_allow_html=True,
    )

    ranked = active_result.get("ranked_causes") or []
    if ranked:
        st.subheader("Ranked Causes")
        st.dataframe(pd.DataFrame(ranked), use_container_width=True)

    # Charts
    st.subheader("Charts")
    st.pyplot(_plot_weekly_trend(scored_weeks, selected_week), use_container_width=True)

    c_left, c_right = st.columns([1, 1.25])
    with c_left:
        st.pyplot(_plot_split_metric(report["split_metric"]), use_container_width=True)
    with c_right:
        dim_choice = st.selectbox("Drill-down dimension", options=list(VALID_DIMENSIONS))
        metric_choice = st.radio(
            "Ranking metric",
            options=["change", "excess_change"],
            format_func=lambda m: "Actual Change (BRL)" if m == "change" else "Excess Change (BRL)",
            horizontal=True,
        )
        st.pyplot(
            _plot_drill_down(report["drill_downs"][dim_choice], metric_choice),
            use_container_width=True,
        )

    _render_evidence_and_sql(report, agent_override)

    # What cannot be told
    st.markdown(
        f"""
        <div class="rcq-cannot-tell">
            <strong>What Cannot Be Told</strong>
            <p style="margin:0.4rem 0 0 0;">{active_result.get('what_cannot_be_told', '')}</p>
        </div>
        """,
        unsafe_allow_html=True,
    )
