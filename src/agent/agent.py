"""Plain Python tool-calling root-cause analysis agent using the Gemini API."""

from datetime import date, timedelta
import json
from pathlib import Path
from typing import Any

from src.agent.claim_checker import check_claims
from src.agent.env import get_gemini_settings
from src.agent.llm_client import GeminiClient, LLMResponse
from src.agent.tools import TOOL_DECLARATIONS, execute_tool

MAX_TOOL_STEPS = 6

SYSTEM_PROMPT = """You are RootCauseIQ, a revenue root-cause analysis agent.
You investigate why weekly revenue changed in an Olist DuckDB database using ONLY the provided tools.
Never invent any number. Every number you mention in your final answer must come directly from a tool output.

Available tools:
- compare_periods(target_week, window=8): check if target_week is unusual vs prior 8 weeks.
- check_data(start_date, end_date): check missing days and duplicate rows.
- split_metric(target_week, window=8): decompose revenue change into order_effect and aov_effect.
- scan_segments(target_week, window=8): scan category, customer_state, and seller shares vs prior 8 weeks.
- check_basket_and_price(target_week, window=8): check items per order (basket) and category unit prices.
- drill_down(target_week, dimension, top_n=10, window=8, filters=None): drill down by category, customer_state, seller, or payment_type.

Rules:
- You have at most 6 tool steps total (including the 4 baseline checks already run for you: `compare_periods`, `check_data`, `scan_segments`, and `check_basket_and_price`).
- Even if `compare_periods.is_unusual` is `false` (total revenue looks normal), a flagged detector result (`check_data.target_window_issues.has_issues == true`, `scan_segments.flagged_count > 0`, `check_basket_and_price.basket.flagged == true`, or `check_basket_and_price.flagged_categories_count > 0`) IS a real finding—do NOT dismiss it as `nothing_wrong`.
- Never attribute the whole revenue change to a single cause unless a tool result directly supports that exact full amount.
- For duplicate rows, report `target_window_issues.duplicate_revenue_brl` as the BRL added by duplicates, and report the remaining change using `target_window_issues.remaining_change_vs_median_brl` and `target_window_issues.remaining_change_vs_mean_brl` directly from the tool output (never calculate it yourself).
- Apply the same rule to all other causes (`segment_drop`, `basket_shrink`, `price_drop`, `missing_days`): report each cause's own tool-computed `estimated_impact_brl` separately from any remaining unexplained or organic change.
- "Nothing unusual" and "Cannot tell" are valid answers when evidence does not support a specific cause.
- Return ONLY a single valid JSON object with these exact keys:
  {
    "finding": "concise summary, or 'Nothing unusual', or 'Cannot tell'",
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
    "evidence": [
      {
        "claim": "...",
        "tool": "tool_name",
        "sql": "SQL query or key from tool output"
      }
    ],
    "confidence": "high | medium | low",
    "what_cannot_be_told": "..."
  }

For predicted_cause_type and top_1/top_3:
- Use "nothing_wrong" ONLY when there is no unusual change and no data fault (finding must be "Nothing unusual", ranked_causes=[], top_1=null, top_3=[]). Never use "nothing_wrong" if finding reports a spike, drop, or data fault, and never put "nothing_wrong" inside ranked_causes.
- Use "cannot_tell" with top_1=null, top_3=[] when an unusual change or anomaly exists but its cause cannot be determined or does not fit the other cause types.
- For "segment_drop" or "price_drop", populate top_1 and top_3 with {"dimension": ..., "segment": ...} (e.g. dimension="category", "customer_state", or "seller").
- For "basket_shrink", use dimension="basket", segment="items_per_order".
- For "data_fault", check check_data's target_window_issues (missing_days_count, orders_key_duplicates, order_items_key_duplicates, order_items_exact_duplicates) and use dimension="data_quality", segment="missing_days" or "duplicate_rows".
"""

CAUTIOUS_SYSTEM_PROMPT = """You are RootCauseIQ, a revenue root-cause analysis agent.
You investigate why weekly revenue changed in an Olist DuckDB database using ONLY the provided tools.
Never invent any number. Every number you mention in your final answer must come directly from a tool output.

Available tools:
- compare_periods(target_week, window=8): check if target_week is unusual vs prior 8 weeks.
- check_data(start_date, end_date): check missing days and duplicate rows.
- split_metric(target_week, window=8): decompose revenue change into order_effect and aov_effect.
- scan_segments(target_week, window=8): scan category, customer_state, and seller shares vs prior 8 weeks.
- check_basket_and_price(target_week, window=8): check items per order (basket) and category unit prices.
- drill_down(target_week, dimension, top_n=10, window=8, filters=None): drill down by category, customer_state, seller, or payment_type.

Rules:
- You have at most 6 tool steps.
- Never attribute the whole revenue change to a single cause unless a tool result directly supports that exact full amount.
- For duplicate rows, report `target_window_issues.duplicate_revenue_brl` as the BRL added by duplicates, and report the remaining change using `target_window_issues.remaining_change_vs_median_brl` and `target_window_issues.remaining_change_vs_mean_brl` directly from the tool output (never calculate it yourself).
- Apply the same rule to all other causes (`segment_drop`, `basket_shrink`, `price_drop`, `missing_days`): report each cause's own tool-computed `estimated_impact_brl` separately from any remaining unexplained or organic change.
- "Nothing unusual" and "Cannot tell" are valid answers when evidence does not support a specific cause.
- Return ONLY a single valid JSON object with these exact keys:
  {
    "finding": "concise summary, or 'Nothing unusual', or 'Cannot tell'",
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
    "evidence": [
      {
        "claim": "...",
        "tool": "tool_name",
        "sql": "SQL query or key from tool output"
      }
    ],
    "confidence": "high | medium | low",
    "what_cannot_be_told": "..."
  }

For predicted_cause_type and top_1/top_3:
- Use "nothing_wrong" ONLY when there is no unusual change and no data fault (finding must be "Nothing unusual", ranked_causes=[], top_1=null, top_3=[]). Never use "nothing_wrong" if finding reports a spike, drop, or data fault, and never put "nothing_wrong" inside ranked_causes.
- Use "cannot_tell" with top_1=null, top_3=[] when an unusual change or anomaly exists but its cause cannot be determined or does not fit the other cause types.
- For "segment_drop" or "price_drop", populate top_1 and top_3 with {"dimension": ..., "segment": ...} (e.g. dimension="category", "customer_state", or "seller").
- For "basket_shrink", use dimension="basket", segment="items_per_order".
- For "data_fault", check check_data's target_window_issues (missing_days_count, orders_key_duplicates, order_items_key_duplicates, order_items_exact_duplicates) and use dimension="data_quality", segment="missing_days" or "duplicate_rows".
"""


def _extract_json(text: str) -> dict[str, Any]:
    """Parse JSON from model text, stripping optional markdown fences."""
    cleaned = text.strip()
    if cleaned.startswith("```"):
        lines = cleaned.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip().startswith("```"):
            lines = lines[:-1]
        cleaned = "\n".join(lines).strip()
    try:
        parsed = json.loads(cleaned)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start != -1 and end > start:
            try:
                parsed = json.loads(cleaned[start : end + 1])
                if isinstance(parsed, dict):
                    return parsed
            except json.JSONDecodeError:
                pass
    return {
        "finding": cleaned or "Cannot tell",
        "predicted_cause_type": "cannot_tell",
        "top_1": None,
        "top_3": [],
        "ranked_causes": [],
        "evidence": [],
        "confidence": "low",
        "what_cannot_be_told": "Model output was not valid JSON.",
    }


def _normalize_output(
    parsed: dict[str, Any],
    tool_trace: list[dict[str, Any]],
) -> dict[str, Any]:
    """Normalize schema fields and attach exact SQL from executed tools."""
    sql_by_tool: dict[str, Any] = {}
    for entry in tool_trace:
        t_name = entry["tool"]
        t_res = entry["result"]
        if isinstance(t_res, dict) and "sql" in t_res:
            sql_by_tool[t_name] = t_res["sql"]

    evidence_out: list[dict[str, Any]] = []
    for ev in parsed.get("evidence") or []:
        if not isinstance(ev, dict):
            continue
        t_name = str(ev.get("tool", ""))
        sql_val = ev.get("sql") or sql_by_tool.get(t_name, "")
        if t_name in sql_by_tool and (not sql_val or isinstance(sql_by_tool[t_name], dict)):
            sql_val = sql_by_tool[t_name]
        evidence_out.append(
            {
                "claim": str(ev.get("claim", "")),
                "tool": t_name,
                "sql": sql_val,
            }
        )

    pred_type = str(parsed.get("predicted_cause_type", "cannot_tell"))
    finding = str(parsed.get("finding", "Cannot tell"))
    ranked_causes = [
        c for c in (parsed.get("ranked_causes") or [])
        if not (isinstance(c, dict) and c.get("cause_type") == "nothing_wrong")
    ]
    top_1 = parsed.get("top_1")
    top_3 = list(parsed.get("top_3") or [])

    if pred_type == "nothing_wrong":
        finding_lower = finding.lower()
        reports_anomaly = any(
            kw in finding_lower
            for kw in ("spike", "drop", "surge", "fault", "duplicate", "missing", "anomal")
        )
        if ranked_causes or reports_anomaly:
            pred_type = "cannot_tell"

    if pred_type in ("nothing_wrong", "cannot_tell"):
        top_1 = None
        top_3 = []

    total_change_brl: float | None = None
    for entry in tool_trace:
        if entry["tool"] == "compare_periods" and isinstance(entry["result"], dict):
            val = entry["result"].get("diff_vs_median")
            if isinstance(val, (int, float)):
                total_change_brl = round(float(val), 2)
                break
        if entry["tool"] == "split_metric" and isinstance(entry["result"], dict):
            val = entry["result"].get("total_change")
            if isinstance(val, (int, float)):
                total_change_brl = round(float(val), 2)

    attributed_brl = round(
        sum(
            float(c.get("estimated_impact_brl", 0.0))
            for c in ranked_causes
            if isinstance(c, dict) and isinstance(c.get("estimated_impact_brl"), (int, float))
        ),
        2,
    )
    remaining_brl = (
        round(total_change_brl - attributed_brl, 2)
        if total_change_brl is not None
        else None
    )

    return {
        "finding": finding,
        "predicted_cause_type": pred_type,
        "top_1": top_1,
        "top_3": top_3[:3],
        "ranked_causes": ranked_causes,
        "attribution_summary": {
            "total_change_vs_baseline_brl": total_change_brl,
            "attributed_impact_brl": attributed_brl,
            "remaining_change_brl": remaining_brl,
        },
        "evidence": evidence_out,
        "confidence": str(parsed.get("confidence", "low")),
        "what_cannot_be_told": str(parsed.get("what_cannot_be_told", "")),
    }


def _model_turn_content(resp: LLMResponse) -> Any:
    """Return raw model Content (preserving thought_signature) or a fallback dict."""
    if resp.raw_content is not None:
        return resp.raw_content
    parts: list[dict[str, Any]] = []
    for fc in resp.function_calls:
        part: dict[str, Any] = {"function_call": {"name": fc.name, "args": fc.args}}
        if fc.thought_signature is not None:
            part["thought_signature"] = fc.thought_signature
        parts.append(part)
    if resp.text:
        parts.append({"text": resp.text})
    return {"role": "model", "parts": parts}


def _compact_tool_payload(result: dict[str, Any]) -> dict[str, Any]:
    """Trim bulky `all_segments` list if present while preserving numbers and SQL."""
    compact = dict(result)
    if "all_segments" in compact and isinstance(compact["all_segments"], list):
        compact["all_segments_count"] = len(compact["all_segments"])
        if len(compact["all_segments"]) > 20:
            compact["all_segments"] = compact["all_segments"][:20]
    return compact


def run_agent(
    db_path: Path | str,
    target_week: str,
    *,
    llm_client: Any = None,
    max_steps: int = MAX_TOOL_STEPS,
    agent_mode: str = "sensitive",
) -> dict[str, Any]:
    """Investigate why revenue changed in `target_week` using up to 6 tool steps.

    `agent_mode` may be `"sensitive"` (pre-runs all 4 baseline detectors and treats
    flagged detector results as findings even when total revenue is normal) or
    `"cautious"` (lets the LLM choose all tool calls from scratch).
    """
    if agent_mode not in ("sensitive", "cautious"):
        raise ValueError(f"Unsupported agent_mode: {agent_mode!r}")

    if llm_client is None:
        api_key, model = get_gemini_settings()
        llm_client = GeminiClient(api_key=api_key, model=model, thinking_level="MEDIUM")

    week_end = (date.fromisoformat(target_week) + timedelta(days=6)).isoformat()

    tool_trace: list[dict[str, Any]] = []
    tool_results: list[dict[str, Any]] = []
    if agent_mode == "sensitive":
        system_prompt = SYSTEM_PROMPT
        baseline_checks = [
            ("compare_periods", {"target_week": target_week}),
            ("check_data", {"start_date": target_week, "end_date": week_end}),
            ("scan_segments", {"target_week": target_week}),
            ("check_basket_and_price", {"target_week": target_week}),
        ]
        for t_name, t_args in baseline_checks:
            res = execute_tool(db_path, t_name, t_args)
            compact_res = _compact_tool_payload(res)
            tool_trace.append({"tool": t_name, "args": t_args, "result": compact_res})
            tool_results.append(res)

        remaining_steps = max(0, max_steps - len(tool_trace))
        initial_prompt = (
            f"Investigate revenue for target_week={target_week} (through {week_end}).\n"
            "The 4 baseline checks have already been executed for you:\n"
            + json.dumps(tool_trace, indent=2)
            + f"\n\nYou have at most {remaining_steps} additional tool steps (e.g. split_metric or drill_down) "
            "if needed, or return your final JSON answer directly."
        )
    else:
        system_prompt = CAUTIOUS_SYSTEM_PROMPT
        initial_prompt = (
            f"Investigate revenue for target_week={target_week} (through {week_end}). "
            f"You have at most {max_steps} tool steps. Start by checking the period "
            "and data quality, then drill down if needed, and return your final JSON."
        )
    contents: list[Any] = [llm_client.build_user_text_content(initial_prompt)]

    calls_before = llm_client.api_calls

    final_resp: LLMResponse | None = None
    while len(tool_trace) < max_steps:
        resp = llm_client.generate(
            contents,
            system_instruction=system_prompt,
            tool_declarations=TOOL_DECLARATIONS,
        )
        if not resp.function_calls:
            final_resp = resp
            contents.append(_model_turn_content(resp))
            break

        contents.append(_model_turn_content(resp))
        tool_responses: list[tuple[str, dict[str, Any]]] = []
        for fc in resp.function_calls:
            if len(tool_trace) >= max_steps:
                tool_responses.append(
                    (fc.name, {"error": f"Tool call limit ({max_steps}) reached; skipped."})
                )
                continue
            res = execute_tool(db_path, fc.name, fc.args)
            compact_res = _compact_tool_payload(res)
            tool_trace.append({"tool": fc.name, "args": fc.args, "result": compact_res})
            tool_results.append(res)
            tool_responses.append((fc.name, compact_res))
        contents.append(llm_client.build_tool_response_content(tool_responses))

    if final_resp is None:
        contents.append(
            llm_client.build_user_text_content(
                "You have reached the 6-step tool limit. Return your final JSON answer now "
                "using only numbers from the tool outputs above."
            )
        )
        final_resp = llm_client.generate(
            contents,
            system_instruction=system_prompt,
            tool_declarations=None,
            response_mime_type="application/json",
        )
        contents.append(_model_turn_content(final_resp))

    parsed = _normalize_output(_extract_json(final_resp.text), tool_trace)

    rejection_log: list[dict[str, Any]] = []
    passed, ungrounded = check_claims(
        parsed, tool_results, rejection_log=rejection_log
    )

    if not passed:
        retry_prompt = (
            "Your previous answer contained numbers not found in any tool output: "
            f"{ungrounded}. Rewrite the JSON answer using ONLY exact (or normally "
            "rounded) numbers from the tool outputs, or state 'Cannot tell'."
        )
        contents.append(llm_client.build_user_text_content(retry_prompt))
        retry_resp = llm_client.generate(
            contents,
            system_instruction=system_prompt,
            tool_declarations=None,
            response_mime_type="application/json",
        )
        parsed = _normalize_output(_extract_json(retry_resp.text), tool_trace)
        passed, ungrounded = check_claims(
            parsed, tool_results, rejection_log=rejection_log
        )

    if not passed:
        parsed["finding"] = "Cannot tell (claim verification failed)"
        parsed["predicted_cause_type"] = "cannot_tell"
        parsed["top_1"] = None
        parsed["top_3"] = []
        parsed["ranked_causes"] = []
        parsed["confidence"] = "low"
        parsed["what_cannot_be_told"] = (
            f"Claim checker rejected ungrounded numbers after retry: {ungrounded}."
        )

    parsed["agent_mode"] = agent_mode
    parsed["tool_steps_used"] = len(tool_trace)
    parsed["tools_called"] = [t["tool"] for t in tool_trace]
    parsed["tool_results"] = tool_trace
    parsed["api_calls"] = llm_client.api_calls - calls_before
    parsed["claim_check_passed"] = passed
    parsed["claim_rejections"] = rejection_log
    return parsed
