"""Investigate page: unusual-week navigation, headline, waterfall, category & state tabs."""

from pathlib import Path
from typing import Any
import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from app.ui import (
    AMBER,
    LINE,
    MUTED,
    NAVY,
    RED,
    TEAL,
    get_streamlit_gemini_settings,
    list_saved_agent_runs,
    load_all_weeks_summary,
    render_drill_down_table,
    render_kpi_cards,
    render_ranked_causes_table,
    resolve_db_path,
    run_detector_investigation,
)
from src.agent.agent import run_agent
from src.agent.llm_client import GeminiClient
from src.tools.drill_down import VALID_DIMENSIONS

DIMENSION_LABELS = {
    "category": "Categories",
    "customer_state": "States (Brazil)",
    "seller": "Sellers",
    "payment_type": "Payment Types",
}


def _plotly_waterfall(split_res: dict[str, Any]) -> go.Figure:
    base_rev = float(split_res["baseline"]["revenue"])
    order_eff = float(split_res["order_effect"])
    aov_eff = float(split_res["aov_effect"])
    target_rev = float(split_res["target"]["revenue"])

    fig = go.Figure(
        go.Waterfall(
            name="Revenue bridge",
            orientation="v",
            measure=["absolute", "relative", "relative", "total"],
            x=["Prior 8-Week Mean", "Order Volume Effect", "Order Value (AOV) Effect", "Target Week"],
            y=[base_rev, order_eff, aov_eff, target_rev],
            text=[
                f"R$ {base_rev:,.2f}",
                f"R$ {order_eff:+,.2f}",
                f"R$ {aov_eff:+,.2f}",
                f"R$ {target_rev:,.2f}",
            ],
            textposition="outside",
            connector=dict(line=dict(color=LINE, width=1.5)),
            increasing=dict(marker=dict(color=TEAL)),
            decreasing=dict(marker=dict(color=RED)),
            totals=dict(marker=dict(color=NAVY)),
            hovertemplate="%{x}: R$ %{y:,.2f}<extra></extra>",
        )
    )
    fig.update_layout(
        title="Revenue Bridge: Expected (8-Week Mean) to Actual",
        plot_bgcolor="#FFFFFF",
        paper_bgcolor="#FFFFFF",
        font=dict(family="IBM Plex Sans, sans-serif", color=NAVY),
        margin=dict(l=16, r=16, t=48, b=56),
        height=370,
        showlegend=False,
        yaxis=dict(gridcolor=LINE, tickprefix="R$ ", tickformat=",.0f"),
        xaxis=dict(showgrid=False),
    )
    return fig


def _plotly_weekly_context(all_weeks: list[dict[str, Any]], selected_week: str) -> go.Figure:
    df = pd.DataFrame(
        [
            {
                "week": w["target_week"],
                "revenue": w["target_revenue"],
                "median": w["prior_8w_median"],
            }
            for w in all_weeks
        ]
    )
    fig = go.Figure()
    fig.add_trace(
        go.Scatter(
            x=df["week"],
            y=df["median"],
            mode="lines",
            name="Prior 8-week median",
            line=dict(color=MUTED, width=1.5, dash="dash"),
            hovertemplate="%{x}<br>Median: R$ %{y:,.2f}<extra></extra>",
        )
    )
    fig.add_trace(
        go.Scatter(
            x=df["week"],
            y=df["revenue"],
            mode="lines",
            name="Weekly revenue",
            line=dict(color=NAVY, width=2.2),
            hovertemplate="%{x}<br>Revenue: R$ %{y:,.2f}<extra></extra>",
        )
    )
    sel = df[df["week"] == selected_week]
    if not sel.empty:
        row = sel.iloc[0]
        sel_color = RED if row["revenue"] < row["median"] else TEAL
        fig.add_trace(
            go.Scatter(
                x=sel["week"],
                y=sel["revenue"],
                mode="markers",
                name=f"Selected ({selected_week})",
                marker=dict(color=sel_color, size=11, line=dict(color="#FFFFFF", width=2)),
                hovertemplate="%{x}<br>Selected: R$ %{y:,.2f}<extra></extra>",
            )
        )
    fig.update_layout(
        title="Weekly Revenue Context",
        plot_bgcolor="#FFFFFF",
        paper_bgcolor="#FFFFFF",
        font=dict(family="IBM Plex Sans, sans-serif", color=NAVY),
        margin=dict(l=16, r=16, t=48, b=72),
        height=350,
        legend=dict(orientation="h", yanchor="top", y=-0.20, xanchor="center", x=0.5),
        yaxis=dict(gridcolor=LINE, tickprefix="R$ ", tickformat=",.0f"),
        xaxis=dict(showgrid=False),
    )
    return fig


def _plotly_ranked_bars(drill_res: dict[str, Any], metric: str, title: str) -> go.Figure:
    rows = drill_res["by_actual_change"] if metric == "change" else drill_res["by_excess_change"]
    rows_rev = list(reversed(rows))
    segs = [r["segment"] for r in rows_rev]
    vals = [r[metric] for r in rows_rev]
    colors = [TEAL if v >= 0 else RED for v in vals]

    fig = go.Figure(
        go.Bar(
            x=vals,
            y=segs,
            orientation="h",
            marker_color=colors,
            name="Revenue change (BRL)",
            hovertemplate="%{y}: R$ %{x:+,.2f}<extra></extra>",
        )
    )
    fig.add_vline(x=0, line_color=NAVY, line_width=1)
    fig.update_layout(
        title=title,
        plot_bgcolor="#FFFFFF",
        paper_bgcolor="#FFFFFF",
        font=dict(family="IBM Plex Sans, sans-serif", color=NAVY),
        margin=dict(l=16, r=16, t=44, b=60),
        height=360,
        showlegend=False,
        xaxis=dict(gridcolor=LINE, tickprefix="R$ ", tickformat="+,.0f"),
        yaxis=dict(showgrid=False),
    )
    return fig


def render_investigate() -> None:
    st.title("Investigate a Week")
    st.markdown(
        "Step through unusual weeks or pick any Monday–Sunday week to inspect the revenue bridge, "
        "category and state breakdowns, and underlying SQL."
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
    unusual_weeks = [w["target_week"] for w in all_weeks_res["flagged_weeks"]]

    week_labels = {}
    for w in scored_weeks:
        tag = f" — {w['direction'].upper()} {w['pct_diff_vs_median']:+.1f}%" if w["is_unusual"] else ""
        week_labels[w["target_week"]] = f"{w['target_week']} (R$ {w['target_revenue']:,.2f}){tag}"

    preselected = st.session_state.get("investigate_week", "2018-05-21")
    if preselected not in week_options:
        preselected = week_options[0]

    # Previous / Next unusual week buttons
    nav_a, nav_b, nav_c = st.columns([1.2, 1.2, 2.6])
    with nav_a:
        if st.button("Previous unusual week", use_container_width=True, disabled=not unusual_weeks):
            prev_candidates = [u for u in unusual_weeks if u < preselected]
            st.session_state["investigate_week"] = prev_candidates[-1] if prev_candidates else unusual_weeks[-1]
            st.rerun()
    with nav_b:
        if st.button("Next unusual week", use_container_width=True, disabled=not unusual_weeks):
            next_candidates = [u for u in unusual_weeks if u > preselected]
            st.session_state["investigate_week"] = next_candidates[0] if next_candidates else unusual_weeks[0]
            st.rerun()

    col_sel, col_mode = st.columns([2, 2])
    with col_sel:
        selected_week = st.selectbox(
            "Target week (Monday start)",
            options=week_options,
            index=week_options.index(preselected),
            format_func=lambda wk: week_labels[wk],
        )
        st.session_state["investigate_week"] = selected_week

    api_key, gemini_model = get_streamlit_gemini_settings()
    saved_runs = list_saved_agent_runs()
    mode_choices = ["Deterministic Detector (0 API calls)"]
    if saved_runs:
        mode_choices.append("Saved Agent Run (0 API calls)")
    if api_key:
        mode_choices.append(f"Live Gemini Agent ({gemini_model})")

    with col_mode:
        selected_mode = st.radio("Method", options=mode_choices, horizontal=True)
        if not api_key:
            st.caption("Live agent is disabled unless `GEMINI_API_KEY` is set in Streamlit secrets.")

    report = run_detector_investigation(db_path, selected_week)
    agent_override: dict[str, Any] | None = None

    if selected_mode.startswith("Saved Agent Run") and saved_runs:
        chosen_run = st.selectbox(
            "Saved agent run",
            options=saved_runs,
            format_func=lambda r: r["label"],
        )
        agent_override = chosen_run["data"]
    elif selected_mode.startswith("Live Gemini Agent") and api_key:
        if st.button("Run Live Gemini Agent", type="primary"):
            with st.spinner("Running Live Gemini Agent..."):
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
    split_res = report["split_metric"]
    active_result = agent_override if agent_override is not None else report

    # KPI row (full non-truncated BRL values, wraps cleanly on mobile)
    diff_val = cmp_res["diff_vs_median"]
    pct_val = cmp_res["pct_diff_vs_median"]
    render_kpi_cards(
        [
            {
                "label": "Target Revenue",
                "value": f"R$ {cmp_res['target_revenue']:,.2f}",
            },
            {
                "label": "vs Prior 8w Median",
                "value": f"R$ {diff_val:+,.2f}",
                "delta": f"{pct_val:+.1f}%",
                "delta_tone": "neg" if diff_val < 0 else ("pos" if diff_val > 0 else "neutral"),
            },
            {
                "label": "Orders",
                "value": f"{cmp_res['target_orders']:,}",
            },
            {
                "label": "Average Order Value",
                "value": f"R$ {cmp_res['target_aov']:,.2f}" if cmp_res["target_aov"] is not None else "N/A",
            },
            {
                "label": "Robust Score",
                "value": f"{cmp_res['robust_score']:+.2f}" if cmp_res["robust_score"] is not None else "N/A",
            },
        ]
    )

    # Headline leading with total change
    callout_cls = "rcq-callout"
    if cmp_res["diff_vs_median"] < 0 and cmp_res["is_unusual"]:
        callout_cls += " rcq-callout-drop"
    elif cmp_res["diff_vs_median"] > 0 and cmp_res["is_unusual"]:
        callout_cls += " rcq-callout-rise"

    headline_text = active_result.get("headline") or report["headline"]
    st.markdown(
        f"""
        <div class="{callout_cls}">
            <div class="rcq-label">Summary · Confidence: {active_result.get('confidence', 'medium')}</div>
            <p style="margin:0 0 0.45rem 0;font-size:1.05rem;font-weight:600;">{headline_text}</p>
            <p style="margin:0 0 0.45rem 0;">{active_result.get('finding', '')}</p>
            <p style="margin:0;color:{MUTED};"><strong>What cannot be told:</strong> {active_result.get('what_cannot_be_told', '')}</p>
        </div>
        """,
        unsafe_allow_html=True,
    )

    other_notes = report.get("other_things_noticed") or []
    if other_notes:
        notes_html = "".join(f"<li>{n}</li>" for n in other_notes)
        st.markdown(
            f"""
            <div class="rcq-callout rcq-callout-flag">
                <div class="rcq-label">Other things noticed</div>
                <ul style="margin:0.25rem 0 0 1.1rem;padding:0;">{notes_html}</ul>
            </div>
            """,
            unsafe_allow_html=True,
        )

    ranked = active_result.get("ranked_causes") or []
    if ranked:
        st.subheader("Ranked Causes")
        render_ranked_causes_table(ranked)

    # Waterfall & weekly context
    w_col, c_col = st.columns(2)
    with w_col:
        st.plotly_chart(_plotly_waterfall(split_res), use_container_width=True)
    with c_col:
        st.plotly_chart(_plotly_weekly_context(scored_weeks, selected_week), use_container_width=True)

    # Category, State, Seller, Payment Tabs
    st.subheader("Dimension Breakdowns")
    metric_choice = st.radio(
        "Rank segments by",
        options=["change", "excess_change"],
        format_func=lambda m: "Actual Change (BRL)" if m == "change" else "Excess Change vs Share (BRL)",
        horizontal=True,
    )

    dim_tabs = st.tabs([DIMENSION_LABELS[d] for d in VALID_DIMENSIONS])
    for tab, dim in zip(dim_tabs, VALID_DIMENSIONS):
        drill_res = report["drill_downs"][dim]
        with tab:
            if dim == "customer_state":
                st.caption("Ranked by Brazilian customer state (computed offline with no external map tiles).")
            chart_title = (
                f"{DIMENSION_LABELS[dim]} — Actual Change (BRL)"
                if metric_choice == "change"
                else f"{DIMENSION_LABELS[dim]} — Excess Change (BRL)"
            )
            st.plotly_chart(
                _plotly_ranked_bars(drill_res, metric_choice, chart_title),
                use_container_width=True,
            )
            rows = (
                drill_res["by_actual_change"]
                if metric_choice == "change"
                else drill_res["by_excess_change"]
            )
            render_drill_down_table(rows)
            all_seg_df = pd.DataFrame(drill_res["all_segments"])
            st.download_button(
                label=f"Download {DIMENSION_LABELS[dim]} CSV",
                data=all_seg_df.to_csv(index=False).encode("utf-8"),
                file_name=f"rootcauseiq_{selected_week}_{dim}.csv",
                mime="text/csv",
                key=f"dl_{dim}",
            )

    with st.expander("Technical details", expanded=False):
        if agent_override and agent_override.get("evidence"):
            st.markdown("**Agent Evidence**")
            st.json(agent_override["evidence"])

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
                sql_map = res.get("sql", {})
                if sql_map:
                    st.markdown("**DuckDB SQL**")
                    for sql_name, sql_text in sql_map.items():
                        st.caption(sql_name)
                        st.code(sql_text, language="sql")
                st.markdown("**Raw Tool Output**")
                st.json({k: v for k, v in res.items() if k != "sql"})
