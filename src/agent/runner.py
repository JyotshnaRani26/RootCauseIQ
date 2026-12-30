"""Resumable runner for building and locked evaluation cases with caching, rate-limit, and scoring."""

import argparse
import json
from pathlib import Path
import shutil
import tempfile
from typing import Any

from eval.baseline import (
    run_always_pick_baseline,
    run_detector_baseline,
    run_gated_baseline,
)
from eval.config import (
    BUILD_ANSWERS_PATH,
    BUILD_RECIPES_PATH,
    BUILD_RESULTS_JSON,
    LOCKED_ANSWERS_PATH,
    LOCKED_RECIPES_PATH,
)
from eval.materialize import materialize_case_db
from eval.scorer import score_predictions
from src.agent.agent import run_agent
from src.agent.env import get_gemini_settings
from src.agent.llm_client import (
    DailyQuotaExceededError,
    GeminiClient,
    RateLimitError,
)
from src.agent.plain_baseline import run_plain_llm_baseline
from src.load_data import DB_PATH

DEFAULT_BUILD_CACHE_DIR = Path("docs/stage5/cache")
DEFAULT_BUILD_OUT_DIR = Path("docs/stage5")
DEFAULT_LOCKED_CACHE_DIR = Path("docs/final/cache")
DEFAULT_LOCKED_OUT_DIR = Path("docs/final")


def _load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _save_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")


def _fmt_count_pct(count: int, total: int, rate: float | None) -> str:
    if total <= 0 or rate is None:
        return "0/0 (N/A)"
    return f"{count}/{total} ({rate * 100.0:.1f}%)"


def _format_comparison_md(
    scores: dict[str, dict[str, Any]],
    *,
    split: str,
    case_count: int,
    total_api_calls: int,
    api_calls_by_method: dict[str, int],
    stopped_early: bool,
) -> str:
    method_order = (
        "always_pick",
        "gated",
        "detector",
        "plain_llm",
        "agent_cautious",
        "agent_sensitive",
    )
    lines = [
        f"# Evaluation Summary ({split} split, {case_count} cases)",
        "",
        f"- Total API calls this run: `{total_api_calls}`",
        f"- API calls by method (cached + run): `{json.dumps(api_calls_by_method)}`",
        f"- Stopped early (daily limit / rate limit): `{stopped_early}`",
        "",
        "## Overall",
        "",
        "| Method | Top-1 Correct | Top-3 Correct | Missed | False Alarms | API Calls |",
        "| --- | ---: | ---: | ---: | ---: | ---: |",
    ]
    for name in method_order:
        if name not in scores:
            continue
        s = scores[name]
        n_prob = int(s["problem_cases"])
        n_norm = int(s["nothing_wrong_cases"])
        lines.append(
            f"| {name} | "
            f"{_fmt_count_pct(s['top_1_full'], n_prob, s['top_1_rate'])} | "
            f"{_fmt_count_pct(s['top_3_full'], n_prob, s['top_3_rate'])} | "
            f"{_fmt_count_pct(s['missed_problems'], n_prob, s['missed_problem_rate'])} | "
            f"{_fmt_count_pct(s['false_alarms'], n_norm, s['false_alarm_rate'])} | "
            f"{api_calls_by_method.get(name, 0)} |"
        )

    scenarios: list[str] = sorted(
        {sc for s in scores.values() for sc in s.get("by_scenario", {}).keys()}
    )
    if scenarios:
        lines.extend(
            [
                "",
                "## By Problem Type",
                "",
                "| Problem Type | Method | Cases | Top-1 Correct | Top-3 Correct | Missed / False Alarms |",
                "| --- | --- | ---: | ---: | ---: | ---: |",
            ]
        )
        for sc in scenarios:
            for name in method_order:
                if name not in scores:
                    continue
                grp = scores[name].get("by_scenario", {}).get(sc)
                if not grp:
                    continue
                cnt = int(grp["count"])
                if sc == "nothing_wrong":
                    fa_str = _fmt_count_pct(
                        grp["false_alarms"], cnt, grp["false_alarm_rate"]
                    )
                    lines.append(
                        f"| {sc} | {name} | {cnt} | N/A | N/A | {fa_str} |"
                    )
                else:
                    t1_str = _fmt_count_pct(grp["top_1_full"], cnt, grp["top_1_rate"])
                    t3_str = _fmt_count_pct(grp["top_3_full"], cnt, grp["top_3_rate"])
                    m_str = _fmt_count_pct(grp["missed"], cnt, grp["missed_rate"])
                    lines.append(
                        f"| {sc} | {name} | {cnt} | {t1_str} | {t3_str} | {m_str} |"
                    )

    lines.append("")
    return "\n".join(lines)


def _requested_methods(mode: str) -> tuple[bool, bool, bool]:
    """Return (run_plain, run_cautious, run_sensitive) for a CLI mode."""
    if mode == "all":
        return True, True, True
    if mode == "both":
        return True, False, True
    if mode == "plain":
        return True, False, False
    if mode == "cautious":
        return False, True, False
    if mode == "sensitive":
        return False, False, True
    raise ValueError(f"Unsupported mode: {mode!r}")


def run_building_cases(
    *,
    split: str = "build",
    limit: int | None = None,
    mode: str = "all",
    cache_dir: Path | str | None = None,
    out_dir: Path | str | None = None,
    answers_path: Path | str | None = None,
    recipes_path: Path | str | None = None,
    src_db_path: Path | str = DB_PATH,
    llm_client: Any = None,
) -> dict[str, Any]:
    """Run baselines and agent modes on build or locked cases, caching each result."""
    if split not in ("build", "locked"):
        raise ValueError(f"split must be 'build' or 'locked', got {split!r}")

    if answers_path is None:
        answers_path = BUILD_ANSWERS_PATH if split == "build" else LOCKED_ANSWERS_PATH
    if recipes_path is None:
        recipes_path = BUILD_RECIPES_PATH if split == "build" else LOCKED_RECIPES_PATH
    if cache_dir is None:
        cache_dir = DEFAULT_BUILD_CACHE_DIR if split == "build" else DEFAULT_LOCKED_CACHE_DIR
    if out_dir is None:
        out_dir = DEFAULT_BUILD_OUT_DIR if split == "build" else DEFAULT_LOCKED_OUT_DIR

    run_plain, run_cautious, run_sensitive = _requested_methods(mode)

    cache_root = Path(cache_dir)
    out_root = Path(out_dir)
    cautious_cache = cache_root / "agent_cautious"
    sensitive_cache = cache_root / "agent_sensitive"
    plain_cache = cache_root / "plain"
    quota_state_path = cache_root / "quota_state.json"

    answers: list[dict[str, Any]] = _load_json(Path(answers_path))
    recipes_list: list[dict[str, Any]] = _load_json(Path(recipes_path))
    recipes_by_id = {r["case_id"]: r for r in recipes_list}

    if limit is not None:
        answers = answers[:limit]

    if llm_client is None:
        api_key, model = get_gemini_settings()
        llm_client = GeminiClient(
            api_key=api_key,
            model=model,
            thinking_level="MEDIUM",
            max_rpm=14,
            daily_limit=500,
            quota_state_path=quota_state_path,
        )

    cautious_preds: dict[str, dict[str, Any]] = {}
    sensitive_preds: dict[str, dict[str, Any]] = {}
    plain_preds: dict[str, dict[str, Any]] = {}
    det_preds: dict[str, dict[str, Any]] = {}
    gated_preds: dict[str, dict[str, Any]] = {}
    always_preds: dict[str, dict[str, Any]] = {}

    calls_start = llm_client.api_calls
    stopped_early = False
    stop_reason: str | None = None

    tmp_dir = Path(tempfile.mkdtemp(prefix=f"rcq_{split}_"))
    try:
        for ans in answers:
            cid = ans["case_id"]
            recipe = recipes_by_id[cid]
            target_week = ans["target_week"]

            cautious_file = cautious_cache / f"{cid}.json"
            sensitive_file = sensitive_cache / f"{cid}.json"
            plain_file = plain_cache / f"{cid}.json"

            case_db = materialize_case_db(recipe, Path(src_db_path), tmp_dir)

            always_preds[cid] = run_always_pick_baseline(case_db, target_week)
            gated_preds[cid] = run_gated_baseline(case_db, target_week)
            det_preds[cid] = run_detector_baseline(case_db, target_week)

            if run_cautious:
                if cautious_file.exists():
                    cautious_preds[cid] = _load_json(cautious_file)
                else:
                    try:
                        res = run_agent(
                            case_db,
                            target_week,
                            llm_client=llm_client,
                            agent_mode="cautious",
                        )
                        _save_json(cautious_file, res)
                        cautious_preds[cid] = res
                    except (DailyQuotaExceededError, RateLimitError) as exc:
                        stopped_early = True
                        stop_reason = str(exc)
                        break

            if run_sensitive:
                if sensitive_file.exists():
                    sensitive_preds[cid] = _load_json(sensitive_file)
                else:
                    try:
                        res = run_agent(
                            case_db,
                            target_week,
                            llm_client=llm_client,
                            agent_mode="sensitive",
                        )
                        _save_json(sensitive_file, res)
                        sensitive_preds[cid] = res
                    except (DailyQuotaExceededError, RateLimitError) as exc:
                        stopped_early = True
                        stop_reason = str(exc)
                        break

            if run_plain:
                if plain_file.exists():
                    plain_preds[cid] = _load_json(plain_file)
                else:
                    try:
                        res = run_plain_llm_baseline(
                            case_db, target_week, llm_client=llm_client
                        )
                        _save_json(plain_file, res)
                        plain_preds[cid] = res
                    except (DailyQuotaExceededError, RateLimitError) as exc:
                        stopped_early = True
                        stop_reason = str(exc)
                        break
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)

    active_sets: list[set[str]] = []
    if run_cautious:
        active_sets.append(set(cautious_preds.keys()))
    if run_sensitive:
        active_sets.append(set(sensitive_preds.keys()))
    if run_plain:
        active_sets.append(set(plain_preds.keys()))

    scored_ids = set.intersection(*active_sets) if active_sets else set()
    scored_answers = [a for a in answers if a["case_id"] in scored_ids]

    scores: dict[str, dict[str, Any]] = {}
    if scored_answers:
        scores["always_pick"] = score_predictions(scored_answers, always_preds)
        scores["gated"] = score_predictions(scored_answers, gated_preds)
        scores["detector"] = score_predictions(scored_answers, det_preds)
        if run_plain:
            scores["plain_llm"] = score_predictions(scored_answers, plain_preds)
        if run_cautious:
            scores["agent_cautious"] = score_predictions(scored_answers, cautious_preds)
        if run_sensitive:
            scores["agent_sensitive"] = score_predictions(scored_answers, sensitive_preds)

    api_calls_by_method = {
        "always_pick": 0,
        "gated": 0,
        "detector": 0,
        "plain_llm": sum(int(plain_preds[cid].get("api_calls", 0)) for cid in scored_ids)
        if run_plain
        else 0,
        "agent_cautious": sum(int(cautious_preds[cid].get("api_calls", 0)) for cid in scored_ids)
        if run_cautious
        else 0,
        "agent_sensitive": sum(int(sensitive_preds[cid].get("api_calls", 0)) for cid in scored_ids)
        if run_sensitive
        else 0,
    }

    total_api_calls = llm_client.api_calls - calls_start
    summary = {
        "split": split,
        "case_count_requested": len(answers),
        "case_count_scored": len(scored_answers),
        "total_api_calls": total_api_calls,
        "api_calls_by_method": api_calls_by_method,
        "stopped_early": stopped_early,
        "stop_reason": stop_reason,
        "scores": scores,
        "stage4_reference_path": str(BUILD_RESULTS_JSON),
    }

    prefix = "stage5" if split == "build" else "locked"
    _save_json(out_root / f"{prefix}_results.json", summary)
    md = _format_comparison_md(
        scores,
        split=split,
        case_count=len(scored_answers),
        total_api_calls=total_api_calls,
        api_calls_by_method=api_calls_by_method,
        stopped_early=stopped_early,
    )
    (out_root / f"{prefix}_summary.md").write_text(md, encoding="utf-8")
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Run RootCauseIQ Stage 5/6 agent modes and baselines on build or locked cases."
    )
    parser.add_argument(
        "--split",
        choices=("build", "locked"),
        default="build",
        help="Which case split to run: 'build' (40) or 'locked' (20).",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Optional max number of cases to run (e.g. --limit 2).",
    )
    parser.add_argument(
        "--mode",
        choices=("all", "both", "cautious", "sensitive", "plain"),
        default="all",
        help="Which LLM method(s) to run (default: all).",
    )
    parser.add_argument(
        "--cache-dir",
        type=Path,
        default=None,
        help="Directory for per-case result cache and daily quota state.",
    )
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=None,
        help="Directory for results JSON and summary Markdown.",
    )
    args = parser.parse_args()

    summary = run_building_cases(
        split=args.split,
        limit=args.limit,
        mode=args.mode,
        cache_dir=args.cache_dir,
        out_dir=args.out_dir,
    )
    print(
        f"[{summary['split']}] Completed {summary['case_count_scored']}/{summary['case_count_requested']} cases "
        f"in {summary['total_api_calls']} API calls. "
        f"stopped_early={summary['stopped_early']}"
    )
    if summary["stop_reason"]:
        print(f"Stop reason: {summary['stop_reason']}")


if __name__ == "__main__":
    main()
