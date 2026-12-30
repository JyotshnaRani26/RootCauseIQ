"""Shared UI styling, readable labels, headline formatting, and investigation runner."""

from datetime import date, timedelta
import html
import json
from pathlib import Path
import sys
from typing import Any
import duckdb
import streamlit as st

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from eval.baseline import run_detector_baseline
from src.agent.env import DEFAULT_GEMINI_MODEL
from src.agent.tools import execute_tool
from src.build_app_db import APP_DB_PATH
from src.load_data import DB_PATH
from src.tools.compare_periods import evaluate_all_weeks
from src.tools.drill_down import VALID_DIMENSIONS

SAVED_RUNS_DIRS = (
    PROJECT_ROOT / "app" / "saved_runs",
    PROJECT_ROOT / "docs" / "stage5" / "cache" / "agent_sensitive",
)

NAVY = "#0F2A43"
TEAL = "#0F766E"
AMBER = "#B7791F"
RED = "#B42318"
BG = "#F5F7FA"
LINE = "#D9DEE7"
INK = "#14213D"
MUTED = "#4B5565"

READABLE_METHOD_NAMES: dict[str, str] = {
    "always_pick": "Always Pick Largest Drop",
    "gated": "Gated Baseline",
    "detector": "Deterministic Detector",
    "plain_llm": "Plain LLM",
    "agent_cautious": "Cautious Agent",
    "agent_sensitive": "Sensitive Agent",
}


def readable_method_name(code_name: str) -> str:
    """Convert an internal method identifier into a human-readable label."""
    return READABLE_METHOD_NAMES.get(code_name, code_name)


def resolve_db_path() -> Path | None:
    """Return the committed compact app DB if present, else the full local DB."""
    if APP_DB_PATH.exists():
        return APP_DB_PATH
    if DB_PATH.exists():
        return DB_PATH
    return None


def get_streamlit_gemini_settings() -> tuple[str | None, str]:
    """Read Gemini API key and model from Streamlit secrets only."""
    try:
        api_key = st.secrets.get("GEMINI_API_KEY")
        model = st.secrets.get("GEMINI_MODEL", DEFAULT_GEMINI_MODEL)
        if api_key:
            return str(api_key), str(model)
    except Exception:
        pass
    return None, DEFAULT_GEMINI_MODEL


def inject_custom_css() -> None:
    """Apply Stripe/Linear-inspired light theme, typography, and reduced-motion rules."""
    st.markdown(
        f"""
        <style>
        @import url('https://fonts.googleapis.com/css2?family=IBM+Plex+Sans:wght@400;500;600&family=Source+Serif+4:wght@600;700&display=swap');

        #MainMenu {{visibility: hidden;}}
        footer {{visibility: hidden;}}
        header[data-testid="stHeader"] {{display: none;}}
        [data-testid="stToolbar"] {{display: none;}}
        [data-testid="stDecoration"] {{display: none;}}
        [data-testid="stDeployButton"] {{display: none;}}

        html, body, .stApp, [class*="css"] {{
            background-color: {BG};
            color: {INK};
            font-family: 'IBM Plex Sans', -apple-system, BlinkMacSystemFont, sans-serif;
            font-variant-numeric: tabular-nums;
        }}

        h1, h2, h3, .rcq-serif {{
            font-family: 'Source Serif 4', Georgia, serif;
            color: {NAVY};
            letter-spacing: -0.015em;
        }}

        .block-container {{
            max-width: 1120px;
            padding-top: 1.75rem;
            padding-bottom: 3rem;
        }}

        .rcq-brand {{
            font-family: 'Source Serif 4', Georgia, serif;
            font-size: 1.35rem;
            font-weight: 700;
            color: {NAVY};
            line-height: 1.2;
        }}
        .rcq-tagline {{
            color: {MUTED};
            font-size: 0.88rem;
            margin-bottom: 0.75rem;
        }}

        .rcq-hero {{
            background-color: {NAVY};
            color: #FFFFFF;
            padding: 1.75rem 2rem;
            border-radius: 12px;
            margin-bottom: 1.5rem;
        }}
        .rcq-hero h1 {{
            color: #FFFFFF !important;
            margin: 0 0 0.4rem 0;
            font-size: 2rem;
        }}
        .rcq-hero p {{
            color: #D9E2EC;
            margin: 0;
            font-size: 1rem;
            max-width: 680px;
        }}

        .rcq-panel {{
            background: #FFFFFF;
            border: 1px solid {LINE};
            border-radius: 10px;
            padding: 1.15rem 1.35rem;
            margin-bottom: 1rem;
            transition: border-color 0.18s ease, box-shadow 0.18s ease;
        }}
        .rcq-panel:hover {{
            border-color: #B8C2D1;
            box-shadow: 0 2px 8px rgba(15, 42, 67, 0.05);
        }}

        .rcq-callout {{
            background: #FFFFFF;
            border: 1px solid {LINE};
            border-left: 4px solid {NAVY};
            border-radius: 8px;
            padding: 1rem 1.2rem;
            margin: 0.75rem 0 1.25rem 0;
        }}
        .rcq-callout-drop {{ border-left-color: {RED}; }}
        .rcq-callout-rise {{ border-left-color: {TEAL}; }}
        .rcq-callout-flag {{ border-left-color: {AMBER}; }}

        .rcq-label {{
            font-size: 0.75rem;
            font-weight: 600;
            text-transform: uppercase;
            letter-spacing: 0.06em;
            color: {MUTED};
            margin-bottom: 0.3rem;
        }}

        .rcq-rule {{
            border: 0;
            border-top: 1px solid {LINE};
            margin: 0.85rem 0 1.25rem 0;
        }}

        .rcq-kpi-grid {{
            display: grid;
            grid-template-columns: repeat(auto-fit, minmax(190px, 1fr));
            gap: 0.75rem;
            margin: 0.5rem 0 1.1rem 0;
        }}
        .rcq-kpi-card {{
            background: #FFFFFF;
            border: 1px solid {LINE};
            border-radius: 10px;
            padding: 0.9rem 1.05rem;
            min-width: 0;
        }}
        .rcq-kpi-label {{
            font-size: 0.74rem;
            font-weight: 600;
            text-transform: uppercase;
            letter-spacing: 0.05em;
            color: {MUTED};
            margin-bottom: 0.3rem;
            line-height: 1.3;
        }}
        .rcq-kpi-value {{
            font-family: 'Source Serif 4', Georgia, serif;
            font-size: clamp(1.15rem, 2vw, 1.45rem);
            font-weight: 700;
            font-variant-numeric: tabular-nums;
            color: {NAVY};
            line-height: 1.25;
            white-space: normal;
            overflow-wrap: break-word;
        }}
        .rcq-kpi-delta {{
            font-size: 0.84rem;
            font-weight: 500;
            margin-top: 0.25rem;
            line-height: 1.35;
            white-space: normal;
            overflow-wrap: break-word;
        }}
        .rcq-kpi-delta-pos {{ color: {TEAL}; }}
        .rcq-kpi-delta-neg {{ color: {RED}; }}
        .rcq-kpi-delta-neutral {{ color: {MUTED}; }}

        div[data-testid="stMetric"] {{
            background: #FFFFFF;
            border: 1px solid {LINE};
            border-radius: 10px;
            padding: 0.85rem 1rem;
        }}

        .stButton > button[kind="primary"] {{
            background-color: {TEAL};
            border-color: {TEAL};
            color: #FFFFFF;
            transition: background-color 0.16s ease, transform 0.16s ease;
        }}
        .stButton > button[kind="primary"]:hover {{
            background-color: #0B5D56;
            border-color: #0B5D56;
        }}
        .stButton > button[kind="secondary"] {{
            background-color: #FFFFFF;
            border-color: {LINE};
            color: {NAVY};
            transition: border-color 0.16s ease, background-color 0.16s ease;
        }}
        .stButton > button[kind="secondary"]:hover {{
            border-color: {NAVY};
            background-color: #F8FAFC;
        }}

        .rcq-footer {{
            margin-top: 2.5rem;
            padding-top: 1rem;
            border-top: 1px solid {LINE};
            color: {MUTED};
            font-size: 0.84rem;
        }}

        @media (prefers-reduced-motion: reduce) {{
            *, *::before, *::after {{
                transition: none !important;
                animation: none !important;
            }}
        }}

        @media (max-width: 768px) {{
            .block-container {{
                padding-left: 0.9rem;
                padding-right: 0.9rem;
                padding-top: 1rem;
            }}
            .rcq-hero {{
                padding: 1.25rem 1.2rem;
            }}
            .rcq-hero h1 {{
                font-size: 1.55rem !important;
            }}
            .rcq-kpi-grid {{
                grid-template-columns: repeat(auto-fit, minmax(150px, 1fr));
                gap: 0.6rem;
            }}
        }}
        </style>
        """,
        unsafe_allow_html=True,
    )


def render_footer() -> None:
    """Render minimal data attribution and licence footer."""
    st.markdown(
        """
        <div class="rcq-footer">
            Brazilian E-Commerce Public Dataset by Olist (Kaggle), licensed under
            <a href="https://creativecommons.org/licenses/by-nc-sa/4.0/" target="_blank">CC BY-NC-SA 4.0</a>.
            All figures are computed directly with Python and DuckDB SQL.
        </div>
        """,
        unsafe_allow_html=True,
    )


@st.cache_data(show_spinner=False)
def load_all_weeks_summary(db_path_str: str) -> dict[str, Any]:
    """Load the full weekly series and flagged status for the week selector."""
    with duckdb.connect(db_path_str, read_only=True) as con:
        return evaluate_all_weeks(con)


def _describe_spike_flags(
    seg_res: dict[str, Any], bp_res: dict[str, Any]
) -> list[str]:
    """Collect plain-English descriptions of any non-drop (spike) anomalies."""
    notes: list[str] = []
    for p in bp_res.get("flagged_category_prices", []):
        if p.get("direction") == "spike":
            notes.append(
                f"Unit-price spike in '{p['segment']}' ({p['pct_diff_vs_median']:+.1f}% vs median, "
                f"estimated impact {p['estimated_impact_brl']:+,.2f} BRL)."
            )
    b = bp_res.get("basket", {})
    if b.get("flagged") and b.get("direction") == "spike":
        notes.append(
            f"Basket-size spike ({b['pct_diff_vs_median']:+.1f}% items per order vs median, "
            f"estimated impact {b['estimated_impact_brl']:+,.2f} BRL)."
        )
    for s in seg_res.get("flagged_segments", []):
        if s.get("direction") == "spike":
            notes.append(
                f"Share spike in {s['dimension']} '{s['segment']}' ({s['share_pct_diff']:+.1f}% vs median, "
                f"estimated impact {s['estimated_impact_brl']:+,.2f} BRL)."
            )
    return notes


def format_headline_and_notes(
    cmp_res: dict[str, Any],
    split_res: dict[str, Any],
    seg_res: dict[str, Any],
    bp_res: dict[str, Any],
) -> dict[str, Any]:
    """Build a total-change-first headline and separate 'Other things noticed' for spikes."""
    pct = cmp_res.get("pct_diff_vs_median")
    diff = cmp_res.get("diff_vs_median")
    total_change = float(split_res.get("total_change") or 0.0)
    order_eff = float(split_res.get("order_effect") or 0.0)
    aov_eff = float(split_res.get("aov_effect") or 0.0)

    if pct is None or diff is None:
        headline = "Weekly revenue comparison is unavailable."
    elif abs(float(pct)) < 0.5:
        headline = f"Revenue was flat ({float(pct):+.1f}%, {float(diff):+,.2f} BRL vs prior 8-week median)."
    else:
        verb = "fell" if float(pct) < 0 else "rose"
        abs_pct = abs(float(pct))
        driver = ""
        if abs(total_change) > 0:
            order_share = abs(order_eff) / abs(total_change)
            aov_share = abs(aov_eff) / abs(total_change)
            if (order_eff * total_change > 0) and order_share >= 0.75:
                driver = ", almost entirely because of fewer orders" if order_eff < 0 else ", almost entirely because of more orders"
            elif (aov_eff * total_change > 0) and aov_share >= 0.75:
                driver = ", almost entirely because of lower order values" if aov_eff < 0 else ", almost entirely because of higher order values"
            else:
                driver = ", driven by both order volume and order value"
        headline = f"Revenue {verb} {abs_pct:.1f}% ({float(diff):+,.2f} BRL vs prior 8-week median){driver}."

    other_things = _describe_spike_flags(seg_res, bp_res)
    return {
        "headline": headline,
        "other_things_noticed": other_things,
    }


def run_detector_investigation(db_path: Path | str, target_week: str) -> dict[str, Any]:
    """Run all Stage 3/4 deterministic tools and return a unified investigation report."""
    week_end = (date.fromisoformat(target_week) + timedelta(days=6)).isoformat()

    cmp_res = execute_tool(db_path, "compare_periods", {"target_week": target_week})
    data_res = execute_tool(
        db_path, "check_data", {"start_date": target_week, "end_date": week_end}
    )
    split_res = execute_tool(db_path, "split_metric", {"target_week": target_week})
    seg_res = execute_tool(db_path, "scan_segments", {"target_week": target_week})
    bp_res = execute_tool(
        db_path, "check_basket_and_price", {"target_week": target_week}
    )
    drill_results = {
        dim: execute_tool(
            db_path,
            "drill_down",
            {"target_week": target_week, "dimension": dim, "top_n": 10},
        )
        for dim in VALID_DIMENSIONS
    }
    det_res = run_detector_baseline(db_path, target_week)

    candidates = det_res.get("all_candidates", [])
    total_change = cmp_res.get("diff_vs_median")
    attributed_brl = round(
        sum(float(c.get("estimated_impact_brl", 0.0)) for c in candidates), 2
    )
    remaining_brl = (
        round(float(total_change) - attributed_brl, 2)
        if isinstance(total_change, (int, float))
        else None
    )

    is_unusual = bool(cmp_res.get("is_unusual"))
    summary_parts = format_headline_and_notes(cmp_res, split_res, seg_res, bp_res)
    headline = summary_parts["headline"]
    other_things = summary_parts["other_things_noticed"]

    if det_res["flagged"]:
        top = det_res["top_1"]
        ctype = det_res["predicted_cause_type"]
        if ctype == "data_fault":
            tw = data_res.get("target_window_issues", {})
            if tw.get("missing_days_count", 0) > 0:
                detail = (
                    f"Data fault detected: {tw['missing_days_count']} missing calendar day(s) "
                    f"in {target_week} through {week_end} (estimated impact {top['estimated_impact_brl']:+,.2f} BRL)."
                )
            else:
                detail = (
                    f"Data fault detected: duplicate rows in the target window added "
                    f"{tw.get('duplicate_revenue_brl', 0.0):,.2f} BRL."
                )
        elif ctype == "basket_shrink":
            b = bp_res["basket"]
            detail = (
                f"Basket shrink detected: items per order fell {b['pct_diff_vs_median']:+.2f}% "
                f"vs the prior 8-week median (estimated impact {b['estimated_impact_brl']:+,.2f} BRL)."
            )
        elif ctype == "price_drop":
            detail = (
                f"Unit price drop in category '{top['segment']}': average item price changed "
                f"{top.get('pct_diff_vs_median', 0.0):+.2f}% vs median (estimated impact {top['estimated_impact_brl']:+,.2f} BRL)."
            )
        else:
            detail = (
                f"Segment drop in {top['dimension']} '{top['segment']}': revenue share moved "
                f"{top.get('share_pct_diff', 0.0):+.2f}% vs median (estimated impact {top['estimated_impact_brl']:+,.2f} BRL)."
            )
        confidence = "high" if len(candidates) == 1 else "medium"
        cannot_tell = (
            "Statistical checks identify anomalies in transactions, segments, basket size, "
            "unit prices, and data quality. They cannot observe causes outside the Olist tables, "
            "such as marketing campaigns, competitor pricing, holidays, or site outages."
        )
        if remaining_brl is not None and is_unusual:
            cannot_tell += (
                f" Remaining unexplained revenue change vs prior 8-week median: "
                f"{remaining_brl:+,.2f} BRL."
            )
    elif is_unusual:
        detail = (
            "No single segment drop, basket shrink, unit-price drop, or data fault crossed "
            "detector thresholds."
        )
        det_res["predicted_cause_type"] = "cannot_tell"
        confidence = "low"
        cannot_tell = (
            "Weekly revenue moved broadly across the marketplace rather than in a single "
            "flagged segment, basket shift, price drop, or data fault. The Olist dataset "
            "has no traffic, marketing, inventory, or external calendar tables."
        )
    else:
        detail = "No drops or data-quality faults were flagged."
        confidence = "high"
        cannot_tell = (
            "Small week-to-week movements fall within normal historical variance (MAD). "
            "Sub-threshold shifts cannot be reliably separated from routine noise."
        )

    evidence = [
        {"tool": "compare_periods", "result": cmp_res},
        {"tool": "check_data", "result": data_res},
        {"tool": "split_metric", "result": split_res},
        {"tool": "scan_segments", "result": seg_res},
        {"tool": "check_basket_and_price", "result": bp_res},
    ]

    return {
        "mode": "detector",
        "target_week": target_week,
        "week_end": week_end,
        "headline": headline,
        "finding": detail,
        "other_things_noticed": other_things,
        "predicted_cause_type": det_res["predicted_cause_type"],
        "top_1": det_res["top_1"],
        "top_3": det_res["top_3"],
        "ranked_causes": candidates,
        "confidence": confidence,
        "what_cannot_be_told": cannot_tell,
        "attribution_summary": {
            "total_change_vs_baseline_brl": total_change,
            "attributed_impact_brl": attributed_brl,
            "remaining_change_brl": remaining_brl,
        },
        "compare_periods": cmp_res,
        "check_data": data_res,
        "split_metric": split_res,
        "scan_segments": seg_res,
        "check_basket_and_price": bp_res,
        "drill_downs": drill_results,
        "evidence": evidence,
        "api_calls": 0,
    }


def list_saved_agent_runs() -> list[dict[str, Any]]:
    """Discover any saved agent run JSON files without failing if none exist."""
    runs: list[dict[str, Any]] = []
    for folder in SAVED_RUNS_DIRS:
        if not folder.exists():
            continue
        for path in sorted(folder.glob("*.json")):
            if path.name == "quota_state.json":
                continue
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(data, dict) and "finding" in data:
                    runs.append(
                        {
                            "label": f"{path.stem} ({data.get('predicted_cause_type', 'unknown')})",
                            "path": str(path),
                            "data": data,
                        }
                    )
            except Exception:
                continue
    return runs


READABLE_CAUSE_TYPES: dict[str, str] = {
    "segment_drop": "Segment drop",
    "data_fault": "Data fault",
    "basket_shrink": "Basket shrink",
    "price_drop": "Price drop",
    "cannot_tell": "Cannot tell",
    "nothing_wrong": "Nothing unusual",
}


def render_kpi_cards(cards: list[dict[str, Any]]) -> None:
    """Render responsive wrapping KPI cards so money values never truncate."""
    parts = ['<div class="rcq-kpi-grid">']
    for card in cards:
        label = html.escape(str(card.get("label", "")))
        value = html.escape(str(card.get("value", "")))
        delta = card.get("delta")
        tone = card.get("delta_tone", "neutral")
        tone_cls = {
            "pos": "rcq-kpi-delta-pos",
            "neg": "rcq-kpi-delta-neg",
        }.get(tone, "rcq-kpi-delta-neutral")
        delta_html = (
            f'<div class="rcq-kpi-delta {tone_cls}">{html.escape(str(delta))}</div>'
            if delta
            else ""
        )
        parts.append(
            f'<div class="rcq-kpi-card">'
            f'<div class="rcq-kpi-label">{label}</div>'
            f'<div class="rcq-kpi-value">{value}</div>'
            f"{delta_html}"
            f"</div>"
        )
    parts.append("</div>")
    st.markdown("".join(parts), unsafe_allow_html=True)


def render_ranked_causes_table(ranked_causes: list[dict[str, Any]]) -> None:
    """Render ranked causes with readable headers, formatted numbers, and hidden internals."""
    import pandas as pd

    rows: list[dict[str, Any]] = []
    has_pct = False
    has_reason = False
    for c in ranked_causes:
        pct_val = c.get("pct_diff_vs_median")
        if pct_val is None:
            pct_val = c.get("share_pct_diff")
        if pct_val is not None:
            has_pct = True
        reason = c.get("reason")
        if reason:
            has_reason = True
        cause_raw = str(c.get("cause_type", ""))
        row: dict[str, Any] = {
            "cause_type": READABLE_CAUSE_TYPES.get(cause_raw, cause_raw),
            "dimension": str(c.get("dimension", "")),
            "segment": str(c.get("segment", "")),
            "estimated_impact_brl": (
                float(c["estimated_impact_brl"])
                if c.get("estimated_impact_brl") is not None
                else None
            ),
        }
        if has_pct or pct_val is not None:
            row["pct_change"] = float(pct_val) if pct_val is not None else None
        if has_reason or reason:
            row["reason"] = str(reason or "")
        rows.append(row)

    df = pd.DataFrame(rows)
    col_cfg: dict[str, Any] = {
        "cause_type": st.column_config.TextColumn("Cause Type"),
        "dimension": st.column_config.TextColumn("Dimension"),
        "segment": st.column_config.TextColumn("Segment"),
        "estimated_impact_brl": st.column_config.NumberColumn(
            "Estimated Impact (BRL)", format="R$ %.2f"
        ),
    }
    if "pct_change" in df.columns:
        col_cfg["pct_change"] = st.column_config.NumberColumn(
            "Change (%)", format="%.1f%%"
        )
    if "reason" in df.columns:
        col_cfg["reason"] = st.column_config.TextColumn("Reason")

    st.dataframe(
        df,
        column_config=col_cfg,
        width="stretch",
        hide_index=True,
    )


def render_drill_down_table(rows: list[dict[str, Any]]) -> None:
    """Render a dimension drill-down table with readable names and formatted numbers."""
    import pandas as pd

    clean_rows: list[dict[str, Any]] = []
    for r in rows:
        b_share = r.get("baseline_share")
        clean_rows.append(
            {
                "segment": r.get("segment"),
                "baseline_revenue": r.get("baseline_revenue"),
                "target_revenue": r.get("target_revenue"),
                "change": r.get("change"),
                "pct_change": r.get("pct_change"),
                "baseline_share": (
                    float(b_share) * 100.0 if b_share is not None else None
                ),
                "excess_change": r.get("excess_change"),
                "share_of_total_change_pct": r.get("share_of_total_change_pct"),
            }
        )

    df = pd.DataFrame(clean_rows)
    col_cfg = {
        "segment": st.column_config.TextColumn("Segment"),
        "baseline_revenue": st.column_config.NumberColumn(
            "Prior 8-Week Mean (BRL)", format="R$ %.2f"
        ),
        "target_revenue": st.column_config.NumberColumn(
            "Target Week (BRL)", format="R$ %.2f"
        ),
        "change": st.column_config.NumberColumn("Change (BRL)", format="R$ %.2f"),
        "pct_change": st.column_config.NumberColumn("Change (%)", format="%.1f%%"),
        "baseline_share": st.column_config.NumberColumn(
            "Baseline Share (%)", format="%.1f%%"
        ),
        "excess_change": st.column_config.NumberColumn(
            "Excess Change (BRL)", format="R$ %.2f"
        ),
        "share_of_total_change_pct": st.column_config.NumberColumn(
            "Share of Total Change (%)", format="%.1f%%"
        ),
    }
    st.dataframe(
        df,
        column_config=col_cfg,
        width="stretch",
        hide_index=True,
    )
