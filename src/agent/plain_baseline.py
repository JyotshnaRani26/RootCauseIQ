"""Plain-LLM baseline: single LLM call given only a precomputed summary table."""

import json
from pathlib import Path
from typing import Any
import duckdb

from src.agent.agent import _extract_json, _normalize_output
from src.agent.env import get_gemini_settings
from src.agent.llm_client import GeminiClient
from src.tools.compare_periods import compare_periods
from src.tools.drill_down import drill_down

PLAIN_SYSTEM_PROMPT = """You are a revenue analyst. You are given ONLY a single summary table
for a target week vs its prior 8 weeks (no interactive tools).
Identify the most likely cause, or say 'Nothing unusual' or 'Cannot tell'.

Return ONLY a single valid JSON object with these keys:
{
  "finding": "...",
  "predicted_cause_type": "nothing_wrong | cannot_tell | segment_drop | basket_shrink | price_drop | data_fault",
  "top_1": {"dimension": "...", "segment": "..."} or null,
  "top_3": [{"dimension": "...", "segment": "..."}],
  "ranked_causes": [
    {
      "cause_type": "...",
      "dimension": "...",
      "segment": "...",
      "estimated_impact_brl": 0.0,
      "reason": "..."
    }
  ],
  "evidence": [{"claim": "...", "tool": "summary_table", "sql": ""}],
  "confidence": "high | medium | low",
  "what_cannot_be_told": "..."
}
"""


def build_summary_table(db_path: Path | str, target_week: str) -> dict[str, Any]:
    """Compute a compact summary table (overview + top category/state/seller changes)."""
    with duckdb.connect(str(db_path), read_only=True) as con:
        cmp_res = compare_periods(con, target_week)
        cat_res = drill_down(con, target_week, dimension="category", top_n=8)
        state_res = drill_down(con, target_week, dimension="customer_state", top_n=8)
        seller_res = drill_down(con, target_week, dimension="seller", top_n=8)

    return {
        "target_week": target_week,
        "overview": {
            "target_revenue": cmp_res["target_revenue"],
            "target_orders": cmp_res["target_orders"],
            "target_aov": cmp_res["target_aov"],
            "prior_8w_median": cmp_res["prior_8w_median"],
            "prior_8w_mean": cmp_res["prior_8w_mean"],
            "diff_vs_median": cmp_res["diff_vs_median"],
            "pct_diff_vs_median": cmp_res["pct_diff_vs_median"],
            "robust_score": cmp_res["robust_score"],
            "is_unusual": cmp_res["is_unusual"],
        },
        "top_categories_by_change": cat_res["by_actual_change"],
        "top_states_by_change": state_res["by_actual_change"],
        "top_sellers_by_change": seller_res["by_actual_change"],
    }


def run_plain_llm_baseline(
    db_path: Path | str,
    target_week: str,
    *,
    llm_client: Any = None,
) -> dict[str, Any]:
    """Run the plain-LLM baseline using only the summary table in one API call."""
    if llm_client is None:
        api_key, model = get_gemini_settings()
        llm_client = GeminiClient(api_key=api_key, model=model, thinking_level="MEDIUM")

    summary = build_summary_table(db_path, target_week)
    prompt = (
        f"Analyze target_week={target_week} from this summary table only:\n"
        + json.dumps(summary, indent=2)
    )
    calls_before = llm_client.api_calls
    resp = llm_client.generate(
        [llm_client.build_user_text_content(prompt)],
        system_instruction=PLAIN_SYSTEM_PROMPT,
        tool_declarations=None,
        response_mime_type="application/json",
    )
    parsed = _normalize_output(_extract_json(resp.text), [])
    parsed["baseline"] = "plain_llm"
    parsed["api_calls"] = llm_client.api_calls - calls_before
    return parsed
