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
- You have at most 6 tool steps.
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
- Use "nothing_wrong" with top_1=null, top_3=[] if nothing unusual happened.
- Use "cannot_tell" with top_1=null, top_3=[] if evidence is inconclusive.
- For "segment_drop" or "price_drop", populate top_1 and top_3 with {"dimension": ..., "segment": ...} (e.g. dimension="category", "customer_state", or "seller").
- For "basket_shrink", use dimension="basket", segment="items_per_order".
- For "data_fault", use dimension="data_quality", segment="missing_days" or "duplicate_rows".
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
    top_1 = parsed.get("top_1")
    top_3 = list(parsed.get("top_3") or [])
    if pred_type in ("nothing_wrong", "cannot_tell"):
        top_1 = None
        top_3 = []

    return {
        "finding": str(parsed.get("finding", "Cannot tell")),
        "predicted_cause_type": pred_type,
        "top_1": top_1,
        "top_3": top_3[:3],
        "ranked_causes": list(parsed.get("ranked_causes") or []),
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
) -> dict[str, Any]:
    """Investigate why revenue changed in `target_week` using up to 6 tool steps."""
    if llm_client is None:
        api_key, model = get_gemini_settings()
        llm_client = GeminiClient(api_key=api_key, model=model, thinking_level="MEDIUM")

    week_end = (date.fromisoformat(target_week) + timedelta(days=6)).isoformat()
    initial_prompt = (
        f"Investigate revenue for target_week={target_week} (through {week_end}). "
        f"You have at most {max_steps} tool steps. Start by checking the period "
        "and data quality, then drill down if needed, and return your final JSON."
    )
    contents: list[Any] = [llm_client.build_user_text_content(initial_prompt)]

    tool_trace: list[dict[str, Any]] = []
    tool_results: list[dict[str, Any]] = []
    calls_before = llm_client.api_calls

    final_resp: LLMResponse | None = None
    for _step in range(max_steps):
        resp = llm_client.generate(
            contents,
            system_instruction=SYSTEM_PROMPT,
            tool_declarations=TOOL_DECLARATIONS,
        )
        if not resp.function_calls:
            final_resp = resp
            contents.append(_model_turn_content(resp))
            break

        contents.append(_model_turn_content(resp))
        tool_responses: list[tuple[str, dict[str, Any]]] = []
        for fc in resp.function_calls:
            res = execute_tool(db_path, fc.name, fc.args)
            tool_trace.append({"tool": fc.name, "args": fc.args, "result": res})
            tool_results.append(res)
            tool_responses.append((fc.name, _compact_tool_payload(res)))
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
            system_instruction=SYSTEM_PROMPT,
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
            system_instruction=SYSTEM_PROMPT,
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

    parsed["tool_steps_used"] = len(tool_trace)
    parsed["tools_called"] = [t["tool"] for t in tool_trace]
    parsed["api_calls"] = llm_client.api_calls - calls_before
    parsed["claim_check_passed"] = passed
    parsed["claim_rejections"] = rejection_log
    return parsed
