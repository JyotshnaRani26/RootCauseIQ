"""Run both Stage 4 script baselines on the 40 building cases ONLY.

Never reads, runs, or tunes anything on the 20 locked cases.
"""

import json
from pathlib import Path
import tempfile

from eval.baseline import (
    run_always_pick_baseline,
    run_detector_baseline,
    run_gated_baseline,
)
from eval.config import (
    BUILD_ANSWERS_PATH,
    BUILD_RECIPES_PATH,
    BUILD_RESULTS_JSON,
    BUILD_SUMMARY_MD,
    RESULTS_DIR,
)
from eval.materialize import materialize_case_db
from eval.scorer import score_predictions
from src.load_data import DB_PATH


def _fmt_pct(val: float | None) -> str:
    return f"{val * 100:.1f}%" if val is not None else "n/a"


def _write_summary_md(
    always_score: dict,
    gated_score: dict,
    detector_score: dict,
    out_path: Path,
) -> None:
    lines = [
        "# Stage 4 Script Baselines — Building Split (40 Cases)",
        "",
        "Run strictly on the **40 building cases**. The 20 locked cases were never read, run, or tuned on.",
        "",
        "Thresholds unchanged from `src/config.py` (`ROBUST_SCORE_THRESHOLD = 3.5`, `PCT_CHANGE_THRESHOLD = 15.0`, `ROLLING_WINDOW = 8`; detector thresholds tuned on building split only).",
        "",
        "## 1. Overall Metrics",
        "",
        "| Metric | Always-Pick Baseline | Gated Baseline (`compare_periods`) | Detector Baseline |",
        "| --- | ---: | ---: | ---: |",
        f"| Top-1 Full Hit Rate (all {always_score['problem_cases']} problems) | {_fmt_pct(always_score['top_1_rate'])} ({always_score['top_1_full']}/{always_score['problem_cases']}) | {_fmt_pct(gated_score['top_1_rate'])} ({gated_score['top_1_full']}/{gated_score['problem_cases']}) | {_fmt_pct(detector_score['top_1_rate'])} ({detector_score['top_1_full']}/{detector_score['problem_cases']}) |",
        f"| Top-3 Full Hit Rate (all {always_score['problem_cases']} problems) | {_fmt_pct(always_score['top_3_rate'])} ({always_score['top_3_full']}/{always_score['problem_cases']}) | {_fmt_pct(gated_score['top_3_rate'])} ({gated_score['top_3_full']}/{gated_score['problem_cases']}) | {_fmt_pct(detector_score['top_3_rate'])} ({detector_score['top_3_full']}/{detector_score['problem_cases']}) |",
        f"| False Alarm Rate ({always_score['nothing_wrong_cases']} `nothing_wrong`) | {_fmt_pct(always_score['false_alarm_rate'])} ({always_score['false_alarms']}/{always_score['nothing_wrong_cases']}) | {_fmt_pct(gated_score['false_alarm_rate'])} ({gated_score['false_alarms']}/{gated_score['nothing_wrong_cases']}) | {_fmt_pct(detector_score['false_alarm_rate'])} ({detector_score['false_alarms']}/{detector_score['nothing_wrong_cases']}) |",
        f"| Missed Problem Rate ({always_score['problem_cases']} problems) | {_fmt_pct(always_score['missed_problem_rate'])} ({always_score['missed_problems']}/{always_score['problem_cases']}) | {_fmt_pct(gated_score['missed_problem_rate'])} ({gated_score['missed_problems']}/{gated_score['problem_cases']}) | {_fmt_pct(detector_score['missed_problem_rate'])} ({detector_score['missed_problems']}/{detector_score['problem_cases']}) |",
        "",
        "## 2. Category-in-State Collapse (Full vs Partial Hits)",
        "",
        "| Metric | Always-Pick | Gated | Detector |",
        "| --- | ---: | ---: | ---: |",
        f"| Top-1 Full Hit (both cat & state) | {always_score['category_state_collapse']['top_1_full_hits']}/{always_score['category_state_collapse']['count']} | {gated_score['category_state_collapse']['top_1_full_hits']}/{gated_score['category_state_collapse']['count']} | {detector_score['category_state_collapse']['top_1_full_hits']}/{detector_score['category_state_collapse']['count']} |",
        f"| Top-1 Partial Hit (1 of 2) | {always_score['category_state_collapse']['top_1_partial_hits']}/{always_score['category_state_collapse']['count']} | {gated_score['category_state_collapse']['top_1_partial_hits']}/{gated_score['category_state_collapse']['count']} | {detector_score['category_state_collapse']['top_1_partial_hits']}/{detector_score['category_state_collapse']['count']} |",
        f"| Top-3 Full Hit (both cat & state) | {always_score['category_state_collapse']['top_3_full_hits']}/{always_score['category_state_collapse']['count']} | {gated_score['category_state_collapse']['top_3_full_hits']}/{gated_score['category_state_collapse']['count']} | {detector_score['category_state_collapse']['top_3_full_hits']}/{detector_score['category_state_collapse']['count']} |",
        f"| Top-3 Partial Hit (1 of 2) | {always_score['category_state_collapse']['top_3_partial_hits']}/{always_score['category_state_collapse']['count']} | {gated_score['category_state_collapse']['top_3_partial_hits']}/{gated_score['category_state_collapse']['count']} | {detector_score['category_state_collapse']['top_3_partial_hits']}/{detector_score['category_state_collapse']['count']} |",
        "",
        "## 3. Two Causes at Once (Found One vs Found Both)",
        "",
        "| Metric | Always-Pick | Gated | Detector |",
        "| --- | ---: | ---: | ---: |",
        f"| Top-3 Found Both (full) | {always_score['two_causes']['top_3_found_both']}/{always_score['two_causes']['count']} | {gated_score['two_causes']['top_3_found_both']}/{gated_score['two_causes']['count']} | {detector_score['two_causes']['top_3_found_both']}/{detector_score['two_causes']['count']} |",
        f"| Top-3 Found One (full) | {always_score['two_causes']['top_3_found_one']}/{always_score['two_causes']['count']} | {gated_score['two_causes']['top_3_found_one']}/{gated_score['two_causes']['count']} | {detector_score['two_causes']['top_3_found_one']}/{detector_score['two_causes']['count']} |",
        f"| Top-3 Found None (full) | {always_score['two_causes']['top_3_found_none']}/{always_score['two_causes']['count']} | {gated_score['two_causes']['top_3_found_none']}/{gated_score['two_causes']['count']} | {detector_score['two_causes']['top_3_found_none']}/{detector_score['two_causes']['count']} |",
        "",
        "## 4. Results by Scenario",
        "",
        "| Scenario | n | Always Top-1 | Always Top-3 | Gated Top-1 | Gated Top-3 | Gated Missed / FA | Detector Top-1 | Detector Top-3 | Detector Missed / FA |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for sc in sorted(always_score["by_scenario"]):
        a = always_score["by_scenario"][sc]
        g = gated_score["by_scenario"][sc]
        d = detector_score["by_scenario"][sc]
        if sc == "nothing_wrong":
            lines.append(
                f"| `{sc}` | {a['count']} | — | — | — | — | FA: {g['false_alarms']}/{g['count']} ({_fmt_pct(g['false_alarm_rate'])}) | "
                f"— | — | FA: {d['false_alarms']}/{d['count']} ({_fmt_pct(d['false_alarm_rate'])}) |"
            )
        else:
            lines.append(
                f"| `{sc}` | {a['count']} | "
                f"{a['top_1_full']}/{a['count']} (p={a['top_1_partial']}) | "
                f"{a['top_3_full']}/{a['count']} (p={a['top_3_partial']}) | "
                f"{g['top_1_full']}/{g['count']} (p={g['top_1_partial']}) | "
                f"{g['top_3_full']}/{g['count']} (p={g['top_3_partial']}) | "
                f"Missed: {g['missed']}/{g['count']} | "
                f"{d['top_1_full']}/{d['count']} (p={d['top_1_partial']}) | "
                f"{d['top_3_full']}/{d['count']} (p={d['top_3_partial']}) | "
                f"Missed: {d['missed']}/{d['count']} |"
            )

    lines.extend(
        [
            "",
            "## 5. Results by Actual Revenue Impact (`|revenue_delta_pct|`)",
            "",
            "| Impact Bucket | n | Always Top-1 | Always Top-3 | Gated Top-1 | Gated Top-3 | Gated Missed | Detector Top-1 | Detector Top-3 | Detector Missed |",
            "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
        ]
    )
    for bucket, a in always_score["by_impact_bucket"].items():
        g = gated_score["by_impact_bucket"][bucket]
        d = detector_score["by_impact_bucket"][bucket]
        lines.append(
            f"| `{bucket}` | {a['count']} | "
            f"{a['top_1_full']}/{a['count']} ({_fmt_pct(a['top_1_rate'])}) | "
            f"{a['top_3_full']}/{a['count']} ({_fmt_pct(a['top_3_rate'])}) | "
            f"{g['top_1_full']}/{g['count']} ({_fmt_pct(g['top_1_rate'])}) | "
            f"{g['top_3_full']}/{g['count']} ({_fmt_pct(g['top_3_rate'])}) | "
            f"{g['missed']}/{g['count']} ({_fmt_pct(g['missed_rate'])}) | "
            f"{d['top_1_full']}/{d['count']} ({_fmt_pct(d['top_1_rate'])}) | "
            f"{d['top_3_full']}/{d['count']} ({_fmt_pct(d['top_3_rate'])}) | "
            f"{d['missed']}/{d['count']} ({_fmt_pct(d['missed_rate'])}) |"
        )

    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def run_build_baselines() -> dict:
    """Run all three baselines on the 40 building cases only."""
    recipes = json.loads(BUILD_RECIPES_PATH.read_text(encoding="utf-8"))
    answers = json.loads(BUILD_ANSWERS_PATH.read_text(encoding="utf-8"))

    always_preds: dict[str, dict] = {}
    gated_preds: dict[str, dict] = {}
    detector_preds: dict[str, dict] = {}

    with tempfile.TemporaryDirectory(prefix="rootcauseiq_eval_") as tmp_dir_str:
        tmp_dir = Path(tmp_dir_str)
        for recipe in recipes:
            case_id = recipe["case_id"]
            target_week = recipe["target_week"]
            temp_db = materialize_case_db(recipe, DB_PATH, tmp_dir)
            try:
                always_preds[case_id] = run_always_pick_baseline(temp_db, target_week)
                gated_preds[case_id] = run_gated_baseline(temp_db, target_week)
                detector_preds[case_id] = run_detector_baseline(temp_db, target_week)
            finally:
                if temp_db.exists():
                    temp_db.unlink()

    always_score = score_predictions(answers, always_preds)
    gated_score = score_predictions(answers, gated_preds)
    detector_score = score_predictions(answers, detector_preds)

    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    payload = {
        "split": "build",
        "case_count": len(answers),
        "always_pick": always_score,
        "gated": gated_score,
        "detector": detector_score,
    }
    BUILD_RESULTS_JSON.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    _write_summary_md(always_score, gated_score, detector_score, BUILD_SUMMARY_MD)
    return payload


def main() -> None:
    payload = run_build_baselines()
    a = payload["always_pick"]
    g = payload["gated"]
    d = payload["detector"]

    print("=== STAGE 4 BASELINES ON BUILD SPLIT (40 CASES ONLY) ===")
    print(
        f"Always-pick: top1={a['top_1_full']}/{a['problem_cases']} ({_fmt_pct(a['top_1_rate'])}) | "
        f"top3={a['top_3_full']}/{a['problem_cases']} ({_fmt_pct(a['top_3_rate'])}) | "
        f"false_alarm={a['false_alarms']}/{a['nothing_wrong_cases']} ({_fmt_pct(a['false_alarm_rate'])}) | "
        f"missed={a['missed_problems']}/{a['problem_cases']} ({_fmt_pct(a['missed_problem_rate'])})"
    )
    print(
        f"Gated:       top1={g['top_1_full']}/{g['problem_cases']} ({_fmt_pct(g['top_1_rate'])}) | "
        f"top3={g['top_3_full']}/{g['problem_cases']} ({_fmt_pct(g['top_3_rate'])}) | "
        f"false_alarm={g['false_alarms']}/{g['nothing_wrong_cases']} ({_fmt_pct(g['false_alarm_rate'])}) | "
        f"missed={g['missed_problems']}/{g['problem_cases']} ({_fmt_pct(g['missed_problem_rate'])})"
    )
    print(
        f"Detector:    top1={d['top_1_full']}/{d['problem_cases']} ({_fmt_pct(d['top_1_rate'])}) | "
        f"top3={d['top_3_full']}/{d['problem_cases']} ({_fmt_pct(d['top_3_rate'])}) | "
        f"false_alarm={d['false_alarms']}/{d['nothing_wrong_cases']} ({_fmt_pct(d['false_alarm_rate'])}) | "
        f"missed={d['missed_problems']}/{d['problem_cases']} ({_fmt_pct(d['missed_problem_rate'])})"
    )
    print(
        f"\nCategory-in-state (n={g['category_state_collapse']['count']}): "
        f"always top3 full={a['category_state_collapse']['top_3_full_hits']} partial={a['category_state_collapse']['top_3_partial_hits']} | "
        f"gated top3 full={g['category_state_collapse']['top_3_full_hits']} partial={g['category_state_collapse']['top_3_partial_hits']} | "
        f"detector top3 full={d['category_state_collapse']['top_3_full_hits']} partial={d['category_state_collapse']['top_3_partial_hits']}"
    )
    print(
        f"Two causes (n={g['two_causes']['count']}): "
        f"always top3 both={a['two_causes']['top_3_found_both']} one={a['two_causes']['top_3_found_one']} none={a['two_causes']['top_3_found_none']} | "
        f"gated top3 both={g['two_causes']['top_3_found_both']} one={g['two_causes']['top_3_found_one']} none={g['two_causes']['top_3_found_none']} | "
        f"detector top3 both={d['two_causes']['top_3_found_both']} one={d['two_causes']['top_3_found_one']} none={d['two_causes']['top_3_found_none']}"
    )
    print(f"\nSaved {BUILD_RESULTS_JSON}")
    print(f"Saved {BUILD_SUMMARY_MD}")


if __name__ == "__main__":
    main()
