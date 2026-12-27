"""Claim checker: verify every number in the agent's answer matches a tool result."""

import logging
import re
from typing import Any

logger = logging.getLogger(__name__)

# Dates: YYYY-MM-DD, YYYY/MM/DD, YYYY-MM
_DATE_RE = re.compile(r"\b\d{4}[-/]\d{2}(?:[-/]\d{2})?\b")
# List numbering at start of line or after newline, e.g. "1. ", "2) "
_LIST_NUM_RE = re.compile(r"(?:^|\n)\s*\d{1,2}[.)]\s+")
# Numeric tokens (with optional leading sign, commas, and decimal part)
_NUMBER_RE = re.compile(r"(?<![A-Za-z0-9_])[-+]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?![A-Za-z0-9_])")


def _collect_tool_numbers(obj: Any, *, _skip_key: str | None = None) -> list[float]:
    """Recursively collect all numeric values from tool output dicts/lists, skipping SQL."""
    nums: list[float] = []
    if _skip_key == "sql":
        return nums
    if isinstance(obj, bool):
        return nums
    if isinstance(obj, (int, float)):
        nums.append(float(obj))
    elif isinstance(obj, dict):
        for k, v in obj.items():
            nums.extend(_collect_tool_numbers(v, _skip_key=str(k)))
    elif isinstance(obj, (list, tuple)):
        for item in obj:
            nums.extend(_collect_tool_numbers(item))
    return nums


def _extract_answer_texts(answer: dict[str, Any]) -> list[str]:
    """Gather all prose/numeric fields from the structured answer for checking."""
    texts: list[str] = []
    for key in ("finding", "confidence", "what_cannot_be_told"):
        val = answer.get(key)
        if isinstance(val, str) and val.strip():
            texts.append(val)

    for cause in answer.get("ranked_causes") or []:
        if isinstance(cause, dict):
            for k in ("reason", "estimated_impact_brl", "impact_brl", "score", "pct_change"):
                v = cause.get(k)
                if v is not None:
                    texts.append(str(v))
        elif isinstance(cause, str):
            texts.append(cause)

    for ev in answer.get("evidence") or []:
        if isinstance(ev, dict):
            claim = ev.get("claim")
            if isinstance(claim, str) and claim.strip():
                texts.append(claim)
        elif isinstance(ev, str):
            texts.append(ev)

    return texts


def _strip_dates_and_list_numbers(text: str) -> str:
    cleaned = _DATE_RE.sub(" ", text)
    cleaned = _LIST_NUM_RE.sub("\n", cleaned)
    return cleaned


def _decimal_places(token: str) -> int:
    if "." not in token:
        return 0
    return len(token.split(".", 1)[1])


def _is_number_grounded(
    claimed: float,
    decimals: int,
    truth_numbers: list[float],
) -> bool:
    """Allow normal rounding to the claimed decimal precision and absolute sign."""
    tol = (0.5 * (10.0 ** (-decimals)) + 1e-6) if decimals > 0 else (0.5 + 1e-6)
    abs_claimed = abs(claimed)
    for truth in truth_numbers:
        if abs(claimed - truth) <= tol:
            return True
        if claimed >= 0 and abs(abs_claimed - abs(truth)) <= tol:
            return True
    return False


def check_claims(
    answer: dict[str, Any],
    tool_results: list[dict[str, Any]],
    *,
    rejection_log: list[dict[str, Any]] | None = None,
) -> tuple[bool, list[str]]:
    """Verify every number in `answer` matches a number in `tool_results`.

    Ignores dates and list numbering, and allows normal rounding.
    Logs every rejection to the module logger (and appends to `rejection_log` if given).
    """
    truth_numbers = _collect_tool_numbers(tool_results)
    texts = _extract_answer_texts(answer)

    ungrounded: list[str] = []
    for text in texts:
        cleaned = _strip_dates_and_list_numbers(text)
        for match in _NUMBER_RE.finditer(cleaned):
            raw = match.group(0)
            normalized = raw.replace(",", "")
            try:
                val = float(normalized)
            except ValueError:
                continue
            decimals = _decimal_places(normalized)
            if not _is_number_grounded(val, decimals, truth_numbers):
                if raw not in ungrounded:
                    ungrounded.append(raw)

    if ungrounded:
        logger.warning(
            "Claim checker rejected answer; ungrounded numbers: %s",
            ungrounded,
        )
        if rejection_log is not None:
            rejection_log.append(
                {
                    "ungrounded_numbers": list(ungrounded),
                    "finding": answer.get("finding", ""),
                }
            )
        return False, ungrounded

    return True, []
