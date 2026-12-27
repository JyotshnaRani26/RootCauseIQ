"""Resumable runner for the 40 building cases with caching, rate-limit, and scoring."""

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

DEFAULT_CACHE_DIR = Path("docs/stage5/cache")
DEFAULT_OUT_DIR = Path("docs/stage5")


def _load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _save_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")


def _format_comparison_md(
    scores: dict[str, dict[str, Any]],
    *,
    case_count: int,
    total_api_calls: int,
    stopped_early: bool,
) -> str:
    lines = [
        f"# Stage 5 Building-Case Evaluation ({case_count} cases)",
        "",
        f"- Total API calls this run: `{total_api_calls}`",
        f"- Stopped early (daily limit / rate limit): `{stopped_early}`",
        "",
        "| Method | Top-1 Rate | Top-3 Rate | False Alarm Rate | Missed Rate |",
        "| --- | ---: | ---: | ---: | ---: |",
    ]
    for name in ("always_pick", "gated", "detector", "plain_llm", "agent"):
        if name not in scores:
            continue
        s = scores[name]
        lines.append(
            f"| {name} | {s['top_1_rate']} | {s['top_3_rate']} | "
            f"{s['false_alarm_rate']} | {s['missed_problem_rate']} |"
        )
    lines.append("")
    return "\n".join(lines)


def run_building_cases(
    *,
    limit: int | None = None,
    mode: str = "both",
    cache_dir: Path | str = DEFAULT_CACHE_DIR,
    out_dir: Path | str = DEFAULT_OUT_DIR,
    answers_path: Path | str = BUILD_ANSWERS_PATH,
    recipes_path: Path | str = BUILD_RECIPES_PATH,
    src_db_path: Path | str = DB_PATH,
    llm_client: Any = None,
) -> dict[str, Any]:
    """Run agent and/or plain-LLM baseline on building cases, caching each result."""
    cache_root = Path(cache_dir)
    out_root = Path(out_dir)
    agent_cache = cache_root / "agent"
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

    agent_preds: dict[str, dict[str, Any]] = {}
    plain_preds: dict[str, dict[str, Any]] = {}
    det_preds: dict[str, dict[str, Any]] = {}
    gated_preds: dict[str, dict[str, Any]] = {}
    always_preds: dict[str, dict[str, Any]] = {}

    calls_start = llm_client.api_calls
    stopped_early = False
    stop_reason: str | None = None

    tmp_dir = Path(tempfile.mkdtemp(prefix="rcq_stage5_"))
    try:
        for ans in answers:
            cid = ans["case_id"]
            recipe = recipes_by_id[cid]
            target_week = ans["target_week"]

            agent_file = agent_cache / f"{cid}.json"
            plain_file = plain_cache / f"{cid}.json"

            need_agent = mode in ("agent", "both") and not agent_file.exists()
            need_plain = mode in ("plain", "both") and not plain_file.exists()

            case_db = materialize_case_db(recipe, Path(src_db_path), tmp_dir)

            # Deterministic baselines for apples-to-apples comparison on the same cases.
            always_preds[cid] = run_always_pick_baseline(case_db, target_week)
            gated_preds[cid] = run_gated_baseline(case_db, target_week)
            det_preds[cid] = run_detector_baseline(case_db, target_week)

            if mode in ("agent", "both"):
                if agent_file.exists():
                    agent_preds[cid] = _load_json(agent_file)
                elif need_agent:
                    try:
                        res = run_agent(case_db, target_week, llm_client=llm_client)
                        _save_json(agent_file, res)
                        agent_preds[cid] = res
                    except (DailyQuotaExceededError, RateLimitError) as exc:
                        stopped_early = True
                        stop_reason = str(exc)
                        break

            if mode in ("plain", "both"):
                if plain_file.exists():
                    plain_preds[cid] = _load_json(plain_file)
                elif need_plain:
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

    # Score only cases that have predictions for the requested mode(s).
    if mode == "agent":
        scored_ids = set(agent_preds.keys())
    elif mode == "plain":
        scored_ids = set(plain_preds.keys())
    else:
        scored_ids = set(agent_preds.keys()) & set(plain_preds.keys())

    scored_answers = [a for a in answers if a["case_id"] in scored_ids]
    scores: dict[str, dict[str, Any]] = {}
    if scored_answers:
        scores["always_pick"] = score_predictions(scored_answers, always_preds)
        scores["gated"] = score_predictions(scored_answers, gated_preds)
        scores["detector"] = score_predictions(scored_answers, det_preds)
        if mode in ("plain", "both"):
            scores["plain_llm"] = score_predictions(scored_answers, plain_preds)
        if mode in ("agent", "both"):
            scores["agent"] = score_predictions(scored_answers, agent_preds)

    total_api_calls = llm_client.api_calls - calls_start
    summary = {
        "case_count_requested": len(answers),
        "case_count_scored": len(scored_answers),
        "total_api_calls": total_api_calls,
        "stopped_early": stopped_early,
        "stop_reason": stop_reason,
        "scores": scores,
        "stage4_reference_path": str(BUILD_RESULTS_JSON),
    }

    _save_json(out_root / "stage5_results.json", summary)
    md = _format_comparison_md(
        scores,
        case_count=len(scored_answers),
        total_api_calls=total_api_calls,
        stopped_early=stopped_early,
    )
    (out_root / "stage5_summary.md").write_text(md, encoding="utf-8")
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Run RootCauseIQ Stage 5 agent and plain-LLM baseline on building cases."
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Optional max number of building cases to run (e.g. --limit 2).",
    )
    parser.add_argument(
        "--mode",
        choices=("agent", "plain", "both"),
        default="both",
        help="Which LLM method(s) to run (default: both).",
    )
    parser.add_argument(
        "--cache-dir",
        type=Path,
        default=DEFAULT_CACHE_DIR,
        help="Directory for per-case result cache and daily quota state.",
    )
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=DEFAULT_OUT_DIR,
        help="Directory for stage5_results.json and stage5_summary.md.",
    )
    args = parser.parse_args()

    summary = run_building_cases(
        limit=args.limit,
        mode=args.mode,
        cache_dir=args.cache_dir,
        out_dir=args.out_dir,
    )
    print(
        f"Completed {summary['case_count_scored']}/{summary['case_count_requested']} cases "
        f"in {summary['total_api_calls']} API calls. "
        f"stopped_early={summary['stopped_early']}"
    )
    if summary["stop_reason"]:
        print(f"Stop reason: {summary['stop_reason']}")


if __name__ == "__main__":
    main()
