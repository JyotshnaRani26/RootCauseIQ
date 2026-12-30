"""Benchmark page: method selector highlighting chart and table, honest conclusions."""

import json
from typing import Any
import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from app.ui import LINE, MUTED, NAVY, PROJECT_ROOT, RED, TEAL, readable_method_name

LOCKED_RESULTS_PATH = PROJECT_ROOT / "docs" / "final" / "locked_results.json"

METHOD_ORDER = (
    "always_pick",
    "gated",
    "detector",
    "plain_llm",
    "agent_cautious",
    "agent_sensitive",
)


def _pct(val: float | None) -> str:
    return "N/A" if val is None else f"{val * 100.0:.1f}%"


def _plotly_benchmark(rows: list[dict[str, Any]], selected_label: str) -> go.Figure:
    methods = [r["Method"] for r in rows]
    top1 = [r["_top1_pct"] for r in rows]
    fa = [r["_fa_pct"] for r in rows]

    top1_colors = [TEAL if m == selected_label else "#94A3B8" for m in methods]
    fa_colors = [RED if m == selected_label else "#CBD5E1" for m in methods]

    fig = go.Figure()
    fig.add_trace(
        go.Bar(
            name="Top-1 Correct (%)",
            x=methods,
            y=top1,
            marker_color=top1_colors,
            text=[f"{v:.1f}%" for v in top1],
            textposition="outside",
            hovertemplate="%{x}<br>Top-1 Correct: %{y:.1f}%<extra></extra>",
        )
    )
    fig.add_trace(
        go.Bar(
            name="False Alarms (%)",
            x=methods,
            y=fa,
            marker_color=fa_colors,
            text=[f"{v:.1f}%" for v in fa],
            textposition="outside",
            hovertemplate="%{x}<br>False Alarms: %{y:.1f}%<extra></extra>",
        )
    )
    fig.update_layout(
        barmode="group",
        title="Locked Split (20 Cases): Top-1 Accuracy vs False Alarm Rate",
        plot_bgcolor="#FFFFFF",
        paper_bgcolor="#FFFFFF",
        font=dict(family="IBM Plex Sans, sans-serif", color=NAVY),
        margin=dict(l=16, r=16, t=48, b=82),
        height=390,
        yaxis=dict(gridcolor=LINE, range=[0, 118], ticksuffix="%"),
        xaxis=dict(showgrid=False),
        legend=dict(orientation="h", yanchor="top", y=-0.20, xanchor="center", x=0.5),
    )
    return fig


def render_benchmark() -> None:
    st.title("Locked Benchmark Results")
    st.markdown(
        "Evaluation on 20 unseen test cases (16 with planted problems, 4 normal control weeks)."
    )

    if not LOCKED_RESULTS_PATH.exists():
        st.error(f"Missing locked results file: `{LOCKED_RESULTS_PATH}`")
        return

    data = json.loads(LOCKED_RESULTS_PATH.read_text(encoding="utf-8"))
    scores = data.get("scores", {})
    api_calls = data.get("api_calls_by_method", {})

    st.markdown(
        """
        <div class="rcq-callout rcq-callout-rise">
            <div class="rcq-label">Honest Conclusion</div>
            <p style="margin:0;">
                The <strong>Deterministic Detector</strong> matches or beats every LLM method.
                It achieves <strong>4/16 (25.0%) Top-1</strong> accuracy with <strong>0/4 (0.0%) false alarms</strong>
                and <strong>0 API calls</strong>—matching the <strong>Sensitive Agent</strong> on Top-1 accuracy
                (4/16, 25.0%) while avoiding its 1/4 (25.0%) false alarm rate and 40 API calls, and beating the
                <strong>Cautious Agent</strong> (2/16, 12.5%, 55 API calls) and <strong>Plain LLM</strong> (0/16, 0.0%, 28 API calls).
            </p>
        </div>
        """,
        unsafe_allow_html=True,
    )

    overall_rows: list[dict[str, Any]] = []
    for m in METHOD_ORDER:
        if m not in scores:
            continue
        s = scores[m]
        n_prob = int(s["problem_cases"])
        n_norm = int(s["nothing_wrong_cases"])
        overall_rows.append(
            {
                "Method": readable_method_name(m),
                "Top-1 Correct": f"{s['top_1_full']}/{n_prob} ({_pct(s['top_1_rate'])})",
                "Top-3 Correct": f"{s['top_3_full']}/{n_prob} ({_pct(s['top_3_rate'])})",
                "Missed": f"{s['missed_problems']}/{n_prob} ({_pct(s['missed_problem_rate'])})",
                "False Alarms": f"{s['false_alarms']}/{n_norm} ({_pct(s['false_alarm_rate'])})",
                "API Calls": int(api_calls.get(m, 0)),
                "_top1_pct": (s["top_1_rate"] or 0.0) * 100.0,
                "_fa_pct": (s["false_alarm_rate"] or 0.0) * 100.0,
            }
        )

    method_labels = [r["Method"] for r in overall_rows]
    default_method = readable_method_name("detector")
    selected_label = st.selectbox(
        "Highlight method",
        options=method_labels,
        index=method_labels.index(default_method) if default_method in method_labels else 0,
    )

    st.plotly_chart(_plotly_benchmark(overall_rows, selected_label), use_container_width=True)

    st.subheader("Overall Scoreboard")
    display_df = pd.DataFrame(overall_rows).drop(columns=["_top1_pct", "_fa_pct"])

    def _highlight_row(row: pd.Series) -> list[str]:
        if row["Method"] == selected_label:
            return ["background-color: #E6F4F1; font-weight: 600;"] * len(row)
        return [""] * len(row)

    st.dataframe(
        display_df.style.apply(_highlight_row, axis=1),
        use_container_width=True,
        hide_index=True,
    )

    st.subheader("Limits & What the Benchmark Shows")
    st.markdown(
        f"- **Strict thresholds trade recall for zero false alarms:** The Deterministic Detector missed 12/16 (75.0%) "
        "planted problems because thresholds were tuned to avoid false alarms on normal weeks.\n"
        "- **Data faults are caught reliably:** Both the Deterministic Detector and the Sensitive Agent "
        "caught 3/3 (100.0%) data-fault cases.\n"
        "- **Subtle category price drops, seller stops, and two-cause cases remain hard:** "
        "None of the methods reliably isolated multi-cause or smaller segment drops.\n"
        "- **Role of the LLM:** The agent's value is summarizing tool outputs in plain English and "
        "choosing follow-up drill-downs, not outperforming the underlying DuckDB detectors."
    )

    with st.expander("Breakdown by problem type", expanded=False):
        scenarios = sorted(
            {sc for s in scores.values() for sc in s.get("by_scenario", {}).keys()}
        )
        scenario_rows: list[dict[str, Any]] = []
        for sc in scenarios:
            for m in METHOD_ORDER:
                if m not in scores:
                    continue
                grp = scores[m].get("by_scenario", {}).get(sc)
                if not grp:
                    continue
                cnt = int(grp["count"])
                if sc == "nothing_wrong":
                    scenario_rows.append(
                        {
                            "Problem Type": sc,
                            "Method": readable_method_name(m),
                            "Cases": cnt,
                            "Top-1 Correct": "N/A",
                            "Top-3 Correct": "N/A",
                            "Missed / False Alarms": f"{grp['false_alarms']}/{cnt} ({_pct(grp['false_alarm_rate'])})",
                        }
                    )
                else:
                    scenario_rows.append(
                        {
                            "Problem Type": sc,
                            "Method": readable_method_name(m),
                            "Cases": cnt,
                            "Top-1 Correct": f"{grp['top_1_full']}/{cnt} ({_pct(grp['top_1_rate'])})",
                            "Top-3 Correct": f"{grp['top_3_full']}/{cnt} ({_pct(grp['top_3_rate'])})",
                            "Missed / False Alarms": f"{grp['missed']}/{cnt} ({_pct(grp['missed_rate'])})",
                        }
                    )
        if scenario_rows:
            st.dataframe(pd.DataFrame(scenario_rows), use_container_width=True, hide_index=True)
