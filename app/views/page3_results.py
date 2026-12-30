"""Page 3: Locked evaluation results and honest script-vs-agent comparison."""

import json
from pathlib import Path
from typing import Any
import matplotlib.pyplot as plt
import pandas as pd
import streamlit as st

PROJECT_ROOT = Path(__file__).resolve().parent.parent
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


def _plot_overall_comparison(rows: list[dict[str, Any]]) -> plt.Figure:
    methods = [r["Method"] for r in rows]
    top1 = [r["_top1_pct"] for r in rows]
    false_alarm = [r["_fa_pct"] for r in rows]

    x = range(len(methods))
    width = 0.36
    fig, ax = plt.subplots(figsize=(9.5, 4.0))
    b1 = ax.bar([i - width / 2 for i in x], top1, width=width, label="Top-1 Correct (%)", color="#0F766E")
    b2 = ax.bar([i + width / 2 for i in x], false_alarm, width=width, label="False Alarms (%)", color="#B91C1C")

    ax.set_xticks(list(x))
    ax.set_xticklabels(methods, rotation=15, ha="right")
    ax.set_ylim(0, 112)
    ax.set_ylabel("Percentage (%)")
    ax.set_title("Locked Split (20 Cases): Top-1 Accuracy vs False Alarm Rate", fontsize=11, fontweight="bold", pad=10)
    ax.grid(axis="y", linestyle="--", alpha=0.35)
    ax.legend(loc="upper right")

    for bar in list(b1) + list(b2):
        h = bar.get_height()
        ax.text(
            bar.get_x() + bar.get_width() / 2,
            h + 1.5,
            f"{h:.1f}%",
            ha="center",
            va="bottom",
            fontsize=8,
        )
    fig.tight_layout()
    return fig


def render_page3() -> None:
    st.markdown(
        """
        <div class="rcq-hero">
            <h1>Locked Evaluation Results</h1>
            <p>Unseen 20-case benchmark comparing deterministic scripts against LLM baselines and tool-calling agents.</p>
        </div>
        """,
        unsafe_allow_html=True,
    )

    if not LOCKED_RESULTS_PATH.exists():
        st.error(f"Missing locked results file: `{LOCKED_RESULTS_PATH}`")
        return

    data = json.loads(LOCKED_RESULTS_PATH.read_text(encoding="utf-8"))
    scores = data.get("scores", {})
    api_calls = data.get("api_calls_by_method", {})

    st.markdown(
        """
        <div class="rcq-banner-normal">
            <strong>Honest Takeaway: The Deterministic Script Matches or Beats the Agent</strong>
            <p style="margin:0.45rem 0 0 0;">
                On the 20 locked evaluation cases, the deterministic <strong>detector</strong> script
                achieves <strong>4/16 (25.0%) Top-1</strong> accuracy with <strong>0/4 (0.0%) false alarms</strong>
                and <strong>0 API calls</strong>. It <strong>matches</strong> <code>agent_sensitive</code>
                on Top-1 accuracy (4/16, 25.0%) while avoiding <code>agent_sensitive</code>'s 1/4 (25.0%)
                false alarm rate and 40 API calls, and it <strong>beats</strong> <code>agent_cautious</code>
                (2/16, 12.5%, 55 API calls) and <code>plain_llm</code> (0/16, 0.0%, 28 API calls).
                The LLM's value is in explaining findings and choosing follow-up drill-downs, not in
                outperforming the underlying DuckDB statistical detectors.
            </p>
        </div>
        """,
        unsafe_allow_html=True,
    )

    k1, k2, k3, k4 = st.columns(4)
    k1.metric("Locked Cases Scored", str(data.get("case_count_scored", 0)))
    k2.metric("Detector Top-1", "4/16 (25.0%)", delta="0 API calls")
    k3.metric("Agent Sensitive Top-1", "4/16 (25.0%)", delta="40 API calls", delta_color="off")
    k4.metric("Total API Calls (Run)", str(data.get("total_api_calls", 0)))

    overall_rows: list[dict[str, Any]] = []
    for m in METHOD_ORDER:
        if m not in scores:
            continue
        s = scores[m]
        n_prob = int(s["problem_cases"])
        n_norm = int(s["nothing_wrong_cases"])
        overall_rows.append(
            {
                "Method": m,
                "Top-1 Correct": f"{s['top_1_full']}/{n_prob} ({_pct(s['top_1_rate'])})",
                "Top-3 Correct": f"{s['top_3_full']}/{n_prob} ({_pct(s['top_3_rate'])})",
                "Missed": f"{s['missed_problems']}/{n_prob} ({_pct(s['missed_problem_rate'])})",
                "False Alarms": f"{s['false_alarms']}/{n_norm} ({_pct(s['false_alarm_rate'])})",
                "API Calls": int(api_calls.get(m, 0)),
                "_top1_pct": (s["top_1_rate"] or 0.0) * 100.0,
                "_fa_pct": (s["false_alarm_rate"] or 0.0) * 100.0,
            }
        )

    st.subheader("Overall Scoreboard")
    display_df = pd.DataFrame(overall_rows).drop(columns=["_top1_pct", "_fa_pct"])
    st.dataframe(display_df, use_container_width=True, hide_index=True)

    st.pyplot(_plot_overall_comparison(overall_rows), use_container_width=True)

    # Breakdown by problem type
    st.subheader("Breakdown by Problem Type")
    scenarios = sorted(
        {sc for s in scores.values() for sc in s.get("by_scenario", {}).keys()}
    )
    selected_scenarios = st.multiselect(
        "Filter problem types",
        options=scenarios,
        default=scenarios,
    )

    scenario_rows: list[dict[str, Any]] = []
    for sc in selected_scenarios:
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
                        "Method": m,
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
                        "Method": m,
                        "Cases": cnt,
                        "Top-1 Correct": f"{grp['top_1_full']}/{cnt} ({_pct(grp['top_1_rate'])})",
                        "Top-3 Correct": f"{grp['top_3_full']}/{cnt} ({_pct(grp['top_3_rate'])})",
                        "Missed / False Alarms": f"{grp['missed']}/{cnt} ({_pct(grp['missed_rate'])})",
                    }
                )

    if scenario_rows:
        st.dataframe(pd.DataFrame(scenario_rows), use_container_width=True, hide_index=True)
