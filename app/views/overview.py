"""Overview page: navy hero, large weekly chart, count-up headline, and quick action."""

from typing import Any
import pandas as pd
import plotly.graph_objects as go
import streamlit as st
import streamlit.components.v1 as components

from app.ui import (
    AMBER,
    LINE,
    MUTED,
    NAVY,
    RED,
    TEAL,
    load_all_weeks_summary,
    resolve_db_path,
    run_detector_investigation,
)


def _plotly_overview_weekly(all_weeks: list[dict[str, Any]], featured_week: str) -> go.Figure:
    df = pd.DataFrame(
        [
            {
                "week": w["target_week"],
                "revenue": w["target_revenue"],
                "median": w["prior_8w_median"],
                "is_unusual": w["is_unusual"],
                "pct": w["pct_diff_vs_median"],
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
            line=dict(color=MUTED, width=1.6, dash="dash"),
            hovertemplate="%{x}<br>Prior 8-week median: R$ %{y:,.2f}<extra></extra>",
        )
    )
    fig.add_trace(
        go.Scatter(
            x=df["week"],
            y=df["revenue"],
            mode="lines",
            name="Weekly revenue",
            line=dict(color=NAVY, width=2.4),
            hovertemplate="%{x}<br>Revenue: R$ %{y:,.2f}<extra></extra>",
        )
    )
    unusual = df[df["is_unusual"]]
    if not unusual.empty:
        fig.add_trace(
            go.Scatter(
                x=unusual["week"],
                y=unusual["revenue"],
                mode="markers",
                name="Unusual week (flagged)",
                marker=dict(color=AMBER, size=10, line=dict(color="#FFFFFF", width=1.5)),
                customdata=unusual["pct"],
                hovertemplate="%{x}<br>Revenue: R$ %{y:,.2f}<br>vs median: %{customdata:+.2f}%<extra></extra>",
            )
        )
    feat = df[df["week"] == featured_week]
    if not feat.empty:
        fig.add_trace(
            go.Scatter(
                x=feat["week"],
                y=feat["revenue"],
                mode="markers",
                name=f"Featured ({featured_week})",
                marker=dict(color=RED, size=12, symbol="diamond", line=dict(color="#FFFFFF", width=1.5)),
                hovertemplate="%{x}<br>Featured revenue: R$ %{y:,.2f}<extra></extra>",
            )
        )

    fig.update_layout(
        title="Olist Weekly Revenue (2017–2018)",
        plot_bgcolor="#FFFFFF",
        paper_bgcolor="#FFFFFF",
        font=dict(family="IBM Plex Sans, sans-serif", color=NAVY),
        margin=dict(l=16, r=16, t=48, b=72),
        height=420,
        legend=dict(orientation="h", yanchor="top", y=-0.18, xanchor="center", x=0.5),
        yaxis=dict(gridcolor=LINE, tickprefix="R$ ", tickformat=",.0f"),
        xaxis=dict(showgrid=False),
    )
    return fig


def _render_countup_metric(label: str, target_value: float, subtext: str) -> None:
    """Render one subtle count-up headline number that respects prefers-reduced-motion."""
    formatted_final = f"R$ {target_value:,.2f}"
    components.html(
        f"""
        <div style="background:#FFFFFF;border:1px solid {LINE};border-radius:10px;padding:1rem 1.25rem;
                    font-family:'IBM Plex Sans',-apple-system,sans-serif;color:{NAVY};">
            <div style="font-size:0.75rem;font-weight:600;text-transform:uppercase;
                        letter-spacing:0.06em;color:{MUTED};margin-bottom:0.25rem;">{label}</div>
            <div id="rcq-num" style="font-family:'Source Serif 4',Georgia,serif;font-size:1.95rem;
                        font-weight:700;font-variant-numeric:tabular-nums;color:{NAVY};">{formatted_final}</div>
            <div style="font-size:0.86rem;color:{RED};font-weight:500;margin-top:0.2rem;">{subtext}</div>
        </div>
        <script>
        (function() {{
            const el = document.getElementById('rcq-num');
            const reduced = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
            const endVal = {target_value:.2f};
            if (reduced || !el) return;
            const start = performance.now();
            const duration = 650;
            function step(now) {{
                const t = Math.min(1, (now - start) / duration);
                const eased = 1 - Math.pow(1 - t, 3);
                const cur = endVal * eased;
                el.textContent = 'R$ ' + cur.toLocaleString('en-US', {{minimumFractionDigits: 2, maximumFractionDigits: 2}});
                if (t < 1) requestAnimationFrame(step);
                else el.textContent = '{formatted_final}';
            }}
            requestAnimationFrame(step);
        }})();
        </script>
        """,
        height=118,
    )


def render_overview() -> None:
    st.markdown(
        """
        <div class="rcq-hero">
            <h1>Find out why revenue changed</h1>
            <p>
                RootCauseIQ checks weekly e-commerce revenue with DuckDB SQL and robust statistics,
                separates order-volume shifts from price or data faults, and says plainly when the data cannot tell.
            </p>
        </div>
        """,
        unsafe_allow_html=True,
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
    featured_week = "2018-05-21"
    report = run_detector_investigation(db_path, featured_week)
    cmp_res = report["compare_periods"]

    col_left, col_right = st.columns([1.25, 1])
    with col_left:
        _render_countup_metric(
            f"Featured Example · Week of {featured_week}",
            cmp_res["target_revenue"],
            f"{cmp_res['pct_diff_vs_median']:+.1f}% ({cmp_res['diff_vs_median']:+,.2f} BRL) vs prior 8-week median",
        )
        st.markdown(
            f"""
            <div class="rcq-panel">
                <div class="rcq-label">Headline Finding</div>
                <p style="margin:0 0 0.5rem 0;font-weight:600;">{report['headline']}</p>
                <p style="margin:0;color:{MUTED};font-size:0.92rem;">{report['finding']}</p>
            </div>
            """,
            unsafe_allow_html=True,
        )
        if st.button("Investigate this week", type="primary"):
            st.session_state["investigate_week"] = featured_week
            st.session_state["active_page"] = "Investigate"
            st.rerun()

    with col_right:
        st.markdown(
            f"""
            <div class="rcq-panel">
                <div class="rcq-label">What RootCauseIQ Checks</div>
                <ul style="margin:0.35rem 0 0.75rem 1.1rem;padding:0;line-height:1.55;">
                    <li><strong>Period comparison:</strong> target week vs prior 8-week median and MAD.</li>
                    <li><strong>Data quality:</strong> missing calendar days and duplicate rows.</li>
                    <li><strong>Order vs AOV split:</strong> exact Shapley decomposition of total change.</li>
                    <li><strong>Segments &amp; prices:</strong> categories, states, sellers, and basket size.</li>
                </ul>
                <div class="rcq-label">Who It Is For</div>
                <p style="margin:0;color:{MUTED};font-size:0.92rem;">
                    Revenue analysts, marketplace ops teams, and data engineers who want auditable SQL evidence with zero guesswork.
                </p>
            </div>
            """,
            unsafe_allow_html=True,
        )

    st.plotly_chart(_plotly_overview_weekly(scored_weeks, featured_week), use_container_width=True)
