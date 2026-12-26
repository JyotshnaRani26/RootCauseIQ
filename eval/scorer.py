"""Scorer for Stage 4 planted problems and baselines.

Scoring rules:
- Each answer defines a scenario, one or more causes (`cause_type` + `segments`),
  and the actual measured revenue delta.
- Every problem case is scored, including `basket_shrink` and `data_fault`.
- For `nothing_wrong`, a false alarm means naming any cause (`!= "nothing_wrong"`).
- For `category_state_collapse` (a cause with both `category` and `customer_state`),
  a full hit requires BOTH segments; a partial hit (1 of 2) is reported separately.
- For `two_causes`, "found one" and "found both" are reported separately.
- Results are also broken down by actual weekly revenue impact bucket.
"""

from typing import Any

from eval.config import IMPACT_BUCKETS


def _impact_bucket(abs_pct: float) -> str:
    for label, lo, hi in IMPACT_BUCKETS:
        if lo <= abs_pct < hi:
            return label
    return IMPACT_BUCKETS[-1][0]


def _seg_pair(entry: dict[str, Any]) -> tuple[str, str]:
    return (entry["dimension"], entry["segment"])


def _score_single_cause(
    cause: dict[str, Any],
    predicted_cause_type: str,
    candidates: list[dict[str, Any]],
) -> str:
    """Return `'full'`, `'partial'`, or `'miss'` for one expected cause."""
    if predicted_cause_type == "nothing_wrong":
        return "miss"

    expected_segs = {_seg_pair(s) for s in cause.get("segments", [])}
    if not expected_segs:
        # Non-segment causes such as basket_shrink and data_fault require matching cause_type.
        return "full" if predicted_cause_type == cause["cause_type"] else "miss"

    pred_segs = {_seg_pair(c) for c in candidates if c is not None}
    matched = len(expected_segs & pred_segs)
    if matched == len(expected_segs):
        return "full"
    if matched > 0:
        return "partial"
    return "miss"


def score_case(answer: dict[str, Any], prediction: dict[str, Any]) -> dict[str, Any]:
    """Score one prediction against one case answer."""
    scenario = answer["scenario"]
    pred_type = prediction["predicted_cause_type"]
    top_1_list = [prediction["top_1"]] if prediction.get("top_1") else []
    top_3_list = list(prediction.get("top_3") or [])
    abs_delta_pct = abs(float(answer.get("revenue_delta_pct", 0.0)))

    if scenario == "nothing_wrong":
        false_alarm = pred_type != "nothing_wrong"
        return {
            "case_id": answer["case_id"],
            "scenario": scenario,
            "is_problem": False,
            "impact_bucket": _impact_bucket(abs_delta_pct),
            "abs_revenue_delta_pct": round(abs_delta_pct, 2),
            "false_alarm": false_alarm,
            "missed_problem": False,
            "top_1_status": None,
            "top_3_status": None,
            "cause_statuses_top1": [],
            "cause_statuses_top3": [],
        }

    missed_problem = pred_type == "nothing_wrong"
    causes = answer["causes"]
    statuses_top1 = [_score_single_cause(c, pred_type, top_1_list) for c in causes]
    statuses_top3 = [_score_single_cause(c, pred_type, top_3_list) for c in causes]

    def _aggregate_status(statuses: list[str]) -> str:
        full_count = sum(1 for s in statuses if s == "full")
        partial_count = sum(1 for s in statuses if s == "partial")
        if full_count == len(statuses):
            return "full"
        if full_count > 0 or partial_count > 0:
            return "partial"
        return "miss"

    result = {
        "case_id": answer["case_id"],
        "scenario": scenario,
        "is_problem": True,
        "impact_bucket": _impact_bucket(abs_delta_pct),
        "abs_revenue_delta_pct": round(abs_delta_pct, 2),
        "false_alarm": False,
        "missed_problem": missed_problem,
        "top_1_status": _aggregate_status(statuses_top1),
        "top_3_status": _aggregate_status(statuses_top3),
        "cause_statuses_top1": statuses_top1,
        "cause_statuses_top3": statuses_top3,
    }

    if scenario == "two_causes":
        result["two_causes_top1_full_count"] = sum(1 for s in statuses_top1 if s == "full")
        result["two_causes_top3_full_count"] = sum(1 for s in statuses_top3 if s == "full")
        result["two_causes_top1_any_count"] = sum(1 for s in statuses_top1 if s in ("full", "partial"))
        result["two_causes_top3_any_count"] = sum(1 for s in statuses_top3 if s in ("full", "partial"))

    return result


def _rate(num: int, den: int) -> float | None:
    return round(num / den, 4) if den > 0 else None


def score_predictions(
    answers: list[dict[str, Any]],
    predictions_by_id: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """Aggregate metrics across a set of cases."""
    case_scores = [score_case(ans, predictions_by_id[ans["case_id"]]) for ans in answers]
    problems = [r for r in case_scores if r["is_problem"]]
    normals = [r for r in case_scores if not r["is_problem"]]

    n_prob = len(problems)
    n_norm = len(normals)

    top1_full = sum(1 for r in problems if r["top_1_status"] == "full")
    top3_full = sum(1 for r in problems if r["top_3_status"] == "full")
    top1_partial = sum(1 for r in problems if r["top_1_status"] == "partial")
    top3_partial = sum(1 for r in problems if r["top_3_status"] == "partial")
    missed = sum(1 for r in problems if r["missed_problem"])
    false_alarms = sum(1 for r in normals if r["false_alarm"])

    # Dedicated category-in-state collapse breakdown (full = both cat & state, partial = 1 of 2).
    cat_state = [r for r in problems if r["scenario"] == "category_state_collapse"]
    cat_state_summary = {
        "count": len(cat_state),
        "top_1_full_hits": sum(1 for r in cat_state if r["top_1_status"] == "full"),
        "top_1_partial_hits": sum(1 for r in cat_state if r["top_1_status"] == "partial"),
        "top_3_full_hits": sum(1 for r in cat_state if r["top_3_status"] == "full"),
        "top_3_partial_hits": sum(1 for r in cat_state if r["top_3_status"] == "partial"),
    }

    # Dedicated two-causes breakdown ("found one" and "found both").
    two_causes = [r for r in problems if r["scenario"] == "two_causes"]
    two_causes_summary = {
        "count": len(two_causes),
        "top_1_found_both": sum(1 for r in two_causes if r["two_causes_top1_full_count"] == 2),
        "top_1_found_one": sum(1 for r in two_causes if r["two_causes_top1_full_count"] == 1),
        "top_1_found_none": sum(1 for r in two_causes if r["two_causes_top1_full_count"] == 0),
        "top_3_found_both": sum(1 for r in two_causes if r["two_causes_top3_full_count"] == 2),
        "top_3_found_one": sum(1 for r in two_causes if r["two_causes_top3_full_count"] == 1),
        "top_3_found_none": sum(1 for r in two_causes if r["two_causes_top3_full_count"] == 0),
        "top_3_found_one_including_partial": sum(
            1 for r in two_causes if r["two_causes_top3_any_count"] == 1
        ),
        "top_3_found_both_including_partial": sum(
            1 for r in two_causes if r["two_causes_top3_any_count"] == 2
        ),
    }

    # Breakdown by scenario.
    by_scenario: dict[str, dict[str, Any]] = {}
    for scenario in sorted({r["scenario"] for r in case_scores}):
        grp = [r for r in case_scores if r["scenario"] == scenario]
        if scenario == "nothing_wrong":
            fa = sum(1 for r in grp if r["false_alarm"])
            by_scenario[scenario] = {
                "count": len(grp),
                "false_alarms": fa,
                "false_alarm_rate": _rate(fa, len(grp)),
            }
        else:
            t1 = sum(1 for r in grp if r["top_1_status"] == "full")
            t3 = sum(1 for r in grp if r["top_3_status"] == "full")
            p1 = sum(1 for r in grp if r["top_1_status"] == "partial")
            p3 = sum(1 for r in grp if r["top_3_status"] == "partial")
            m = sum(1 for r in grp if r["missed_problem"])
            by_scenario[scenario] = {
                "count": len(grp),
                "top_1_full": t1,
                "top_1_partial": p1,
                "top_1_rate": _rate(t1, len(grp)),
                "top_3_full": t3,
                "top_3_partial": p3,
                "top_3_rate": _rate(t3, len(grp)),
                "missed": m,
                "missed_rate": _rate(m, len(grp)),
            }

    # Breakdown by actual revenue impact bucket (problem cases only).
    by_impact: dict[str, dict[str, Any]] = {}
    for label, _, _ in IMPACT_BUCKETS:
        grp = [r for r in problems if r["impact_bucket"] == label]
        t1 = sum(1 for r in grp if r["top_1_status"] == "full")
        t3 = sum(1 for r in grp if r["top_3_status"] == "full")
        p3 = sum(1 for r in grp if r["top_3_status"] == "partial")
        m = sum(1 for r in grp if r["missed_problem"])
        by_impact[label] = {
            "count": len(grp),
            "top_1_full": t1,
            "top_1_rate": _rate(t1, len(grp)),
            "top_3_full": t3,
            "top_3_partial": p3,
            "top_3_rate": _rate(t3, len(grp)),
            "missed": m,
            "missed_rate": _rate(m, len(grp)),
        }

    return {
        "total_cases": len(case_scores),
        "problem_cases": n_prob,
        "nothing_wrong_cases": n_norm,
        "top_1_full": top1_full,
        "top_1_partial": top1_partial,
        "top_1_rate": _rate(top1_full, n_prob),
        "top_3_full": top3_full,
        "top_3_partial": top3_partial,
        "top_3_rate": _rate(top3_full, n_prob),
        "false_alarms": false_alarms,
        "false_alarm_rate": _rate(false_alarms, n_norm),
        "missed_problems": missed,
        "missed_problem_rate": _rate(missed, n_prob),
        "category_state_collapse": cat_state_summary,
        "two_causes": two_causes_summary,
        "by_scenario": by_scenario,
        "by_impact_bucket": by_impact,
        "per_case": case_scores,
    }
