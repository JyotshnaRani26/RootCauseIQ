"""Tune below-total-revenue detector thresholds on the 40 building cases ONLY.

Also checks false alarms on original unflagged weeks in `data/olist.duckdb`
that are not used by any building case. Never reads or runs locked cases.
"""

from datetime import date, timedelta
import json
from pathlib import Path
import tempfile
import duckdb

from eval.baseline import REVENUE_CHECK_TABLES, _estimate_duplicate_revenue_brl
from eval.config import BUILD_ANSWERS_PATH, BUILD_RECIPES_PATH, RESULTS_DIR
from eval.materialize import materialize_case_db
from eval.scorer import score_predictions
from src.config import ROLLING_WINDOW
from src.load_data import DB_PATH
from src.tools.check_basket_and_price import check_basket_and_price
from src.tools.check_data import check_data
from src.tools.compare_periods import compare_periods, evaluate_all_weeks
from src.tools.scan_segments import scan_segments

TUNING_LOG_PATH = RESULTS_DIR / "detector_tuning_log.json"

# Loose pre-extraction thresholds (every grid config is at or above these).
LOOSE_KWARGS = {
    "min_median_revenue": 500.0,
    "min_active_weeks": 6,
    "segment_score_threshold": 2.5,
    "segment_pct_threshold": 15.0,
    "basket_score_threshold": 2.5,
    "basket_pct_threshold": 3.0,
    "min_category_items": 15,
    "price_score_threshold": 2.5,
    "price_pct_threshold": 10.0,
}

# Small, structured set of threshold combinations to test.
THRESHOLD_GRID: list[dict[str, float | int | str]] = [
    {
        "name": "T1_loose_drops_only",
        "min_median_revenue": 1000.0,
        "segment_score_threshold": 3.5,
        "segment_pct_threshold": 25.0,
        "basket_score_threshold": 3.0,
        "basket_pct_threshold": 5.0,
        "price_score_threshold": 3.5,
        "price_pct_threshold": 15.0,
    },
    {
        "name": "T2_medium_drops_only",
        "min_median_revenue": 2000.0,
        "segment_score_threshold": 4.0,
        "segment_pct_threshold": 35.0,
        "basket_score_threshold": 3.0,
        "basket_pct_threshold": 5.0,
        "price_score_threshold": 4.0,
        "price_pct_threshold": 20.0,
    },
    {
        "name": "T3_balanced_drops_only",
        "min_median_revenue": 2500.0,
        "segment_score_threshold": 4.5,
        "segment_pct_threshold": 40.0,
        "basket_score_threshold": 3.0,
        "basket_pct_threshold": 5.0,
        "price_score_threshold": 4.5,
        "price_pct_threshold": 25.0,
    },
    {
        "name": "T4_high_vol_strict",
        "min_median_revenue": 3000.0,
        "segment_score_threshold": 5.0,
        "segment_pct_threshold": 45.0,
        "basket_score_threshold": 3.0,
        "basket_pct_threshold": 5.0,
        "price_score_threshold": 5.0,
        "price_pct_threshold": 30.0,
    },
    {
        "name": "T5_strict_score_mid_vol",
        "min_median_revenue": 2000.0,
        "segment_score_threshold": 5.5,
        "segment_pct_threshold": 45.0,
        "basket_score_threshold": 3.0,
        "basket_pct_threshold": 4.0,
        "price_score_threshold": 5.5,
        "price_pct_threshold": 25.0,
    },
    {
        "name": "T6_very_strict",
        "min_median_revenue": 3500.0,
        "segment_score_threshold": 6.0,
        "segment_pct_threshold": 50.0,
        "basket_score_threshold": 3.5,
        "basket_pct_threshold": 5.0,
        "price_score_threshold": 6.0,
        "price_pct_threshold": 30.0,
    },
]


def _extract_raw_signals(db_path: Path, target_week: str) -> dict:
    """Run all 3 detectors once with loose thresholds so grid configs filter in memory."""
    target_end = (date.fromisoformat(target_week) + timedelta(days=6)).isoformat()
    with duckdb.connect(str(db_path), read_only=True) as con:
        cmp_res = compare_periods(con, target_week, window=ROLLING_WINDOW)
        data_res = check_data(
            con,
            start_date=target_week,
            end_date=target_end,
            tables=REVENUE_CHECK_TABLES,
        )
        seg_res = scan_segments(
            con,
            target_week,
            window=ROLLING_WINDOW,
            min_median_revenue=LOOSE_KWARGS["min_median_revenue"],
            min_active_weeks=LOOSE_KWARGS["min_active_weeks"],
            score_threshold=LOOSE_KWARGS["segment_score_threshold"],
            pct_threshold=LOOSE_KWARGS["segment_pct_threshold"],
        )
        bp_res = check_basket_and_price(
            con,
            target_week,
            window=ROLLING_WINDOW,
            basket_score_threshold=LOOSE_KWARGS["basket_score_threshold"],
            basket_pct_threshold=LOOSE_KWARGS["basket_pct_threshold"],
            min_category_items=LOOSE_KWARGS["min_category_items"],
            min_active_weeks=LOOSE_KWARGS["min_active_weeks"],
            price_score_threshold=LOOSE_KWARGS["price_score_threshold"],
            price_pct_threshold=LOOSE_KWARGS["price_pct_threshold"],
        )
        dup_brl = 0.0
        if data_res["tables_with_key_duplicates"] or data_res["tables_with_exact_duplicates"]:
            dup_brl = _estimate_duplicate_revenue_brl(con, target_week, target_end)
            if dup_brl == 0.0:
                dup_brl = 1.0

    return {
        "prior_8w_median": float(cmp_res["prior_8w_median"] or 0.0),
        "missing_days_count": data_res["missing_days_count"],
        "has_dups": bool(
            data_res["tables_with_key_duplicates"] or data_res["tables_with_exact_duplicates"]
        ),
        "dup_brl": dup_brl,
        "segments": seg_res["flagged_segments"],
        "basket": bp_res["basket"],
        "category_prices": bp_res["flagged_category_prices"],
    }


def _score_from_raw(raw: dict, cfg: dict) -> dict:
    """Apply a threshold config to pre-extracted signals and rank by BRL impact."""
    candidates: list[dict] = []

    if raw["missing_days_count"] > 0:
        est_brl = -raw["missing_days_count"] * (raw["prior_8w_median"] / 7.0)
        candidates.append(
            {
                "cause_type": "data_fault",
                "sub_type": "missing_days",
                "dimension": "data_quality",
                "segment": f"missing_{raw['missing_days_count']}_days",
                "estimated_impact_brl": round(est_brl, 2),
                "source_tool": "check_data",
            }
        )

    if raw["has_dups"]:
        candidates.append(
            {
                "cause_type": "data_fault",
                "sub_type": "duplicate_rows",
                "dimension": "data_quality",
                "segment": "duplicate_rows",
                "estimated_impact_brl": round(raw["dup_brl"], 2),
                "source_tool": "check_data",
            }
        )

    for seg in raw["segments"]:
        if seg["direction"] != "drop":
            continue
        if seg["prior_8w_median_revenue"] < cfg["min_median_revenue"]:
            continue
        if abs(seg["share_robust_score"]) < cfg["segment_score_threshold"]:
            continue
        if abs(seg["share_pct_diff"]) < cfg["segment_pct_threshold"]:
            continue
        candidates.append(
            {
                "cause_type": "segment_drop",
                "dimension": seg["dimension"],
                "segment": seg["segment"],
                "estimated_impact_brl": seg["estimated_impact_brl"],
                "share_robust_score": seg["share_robust_score"],
                "share_pct_diff": seg["share_pct_diff"],
                "source_tool": "scan_segments",
            }
        )

    basket = raw["basket"]
    if (
        basket["flagged"]
        and basket["direction"] == "drop"
        and abs(basket["robust_score"]) >= cfg["basket_score_threshold"]
        and abs(basket["pct_diff_vs_median"]) >= cfg["basket_pct_threshold"]
    ):
        candidates.append(
            {
                "cause_type": "basket_shrink",
                "dimension": "basket",
                "segment": "items_per_order",
                "estimated_impact_brl": basket["estimated_impact_brl"],
                "robust_score": basket["robust_score"],
                "pct_diff_vs_median": basket["pct_diff_vs_median"],
                "source_tool": "check_basket_and_price",
            }
        )

    for cat in raw["category_prices"]:
        if cat["direction"] != "drop":
            continue
        if abs(cat["robust_score"]) < cfg["price_score_threshold"]:
            continue
        if abs(cat["pct_diff_vs_median"]) < cfg["price_pct_threshold"]:
            continue
        candidates.append(
            {
                "cause_type": "price_drop",
                "dimension": "category",
                "segment": cat["segment"],
                "estimated_impact_brl": cat["estimated_impact_brl"],
                "robust_score": cat["robust_score"],
                "pct_diff_vs_median": cat["pct_diff_vs_median"],
                "source_tool": "check_basket_and_price",
            }
        )

    best_by_key: dict[tuple[str, str], dict] = {}
    for cand in candidates:
        key = (cand["dimension"], cand["segment"])
        prev = best_by_key.get(key)
        if prev is None or abs(cand["estimated_impact_brl"]) > abs(prev["estimated_impact_brl"]):
            best_by_key[key] = cand

    ranked = sorted(
        best_by_key.values(),
        key=lambda r: (-abs(r["estimated_impact_brl"]), r["cause_type"], r["dimension"], r["segment"]),
    )

    if not ranked:
        return {
            "baseline": "detector",
            "flagged": False,
            "predicted_cause_type": "nothing_wrong",
            "top_1": None,
            "top_3": [],
        }
    return {
        "baseline": "detector",
        "flagged": True,
        "predicted_cause_type": ranked[0]["cause_type"],
        "top_1": ranked[0],
        "top_3": ranked[:3],
    }


def main() -> None:
    recipes = json.loads(BUILD_RECIPES_PATH.read_text(encoding="utf-8"))
    answers = json.loads(BUILD_ANSWERS_PATH.read_text(encoding="utf-8"))
    build_weeks = {r["target_week"] for r in recipes}

    with duckdb.connect(str(DB_PATH), read_only=True) as con:
        all_eval = evaluate_all_weeks(con)
    unflagged_non_build_weeks = [
        w["target_week"]
        for w in all_eval["all_scored_weeks"]
        if (not w["is_unusual"]) and (w["target_week"] not in build_weeks)
    ]

    print(
        f"Extracting raw signals for {len(recipes)} build cases and "
        f"{len(unflagged_non_build_weeks)} original unflagged non-build weeks..."
    )

    raw_cases: dict[str, dict] = {}
    with tempfile.TemporaryDirectory(prefix="rootcauseiq_tune_") as tmp_dir_str:
        tmp_dir = Path(tmp_dir_str)
        for recipe in recipes:
            db_file = materialize_case_db(recipe, DB_PATH, tmp_dir)
            try:
                raw_cases[recipe["case_id"]] = _extract_raw_signals(
                    db_file, recipe["target_week"]
                )
            finally:
                if db_file.exists():
                    db_file.unlink()

    raw_unflagged = {
        wk: _extract_raw_signals(DB_PATH, wk)
        for wk in unflagged_non_build_weeks
    }

    records: list[dict] = []
    for cfg in THRESHOLD_GRID:
        preds = {cid: _score_from_raw(raw, cfg) for cid, raw in raw_cases.items()}
        sc = score_predictions(answers, preds)

        orig_fa = sum(
            1 for wk, raw in raw_unflagged.items() if _score_from_raw(raw, cfg)["flagged"]
        )
        rec = {
            "name": cfg["name"],
            "thresholds": {k: v for k, v in cfg.items() if k != "name"},
            "top_1_full": sc["top_1_full"],
            "top_3_full": sc["top_3_full"],
            "top_1_rate": sc["top_1_rate"],
            "top_3_rate": sc["top_3_rate"],
            "build_false_alarms": sc["false_alarms"],
            "build_false_alarm_rate": sc["false_alarm_rate"],
            "missed_problems": sc["missed_problems"],
            "unflagged_weeks_checked": len(unflagged_non_build_weeks),
            "unflagged_weeks_false_alarms": orig_fa,
            "unflagged_weeks_false_alarm_rate": round(
                orig_fa / len(unflagged_non_build_weeks), 4
            ),
        }
        records.append(rec)
        print(
            f"{cfg['name']:<26} | top1={sc['top_1_full']:>2}/32 | top3={sc['top_3_full']:>2}/32 | "
            f"build_FA={sc['false_alarms']}/8 | orig_unflagged_FA={orig_fa:>2}/{len(unflagged_non_build_weeks)} | "
            f"missed={sc['missed_problems']:>2}/32"
        )

    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    TUNING_LOG_PATH.write_text(json.dumps(records, indent=2), encoding="utf-8")
    print(f"Saved tuning log to {TUNING_LOG_PATH}")


if __name__ == "__main__":
    main()
