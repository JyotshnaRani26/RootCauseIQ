"""Two simple deterministic script baselines for Stage 4 evaluation.

Both baselines receive ONLY `(db_path, target_week)` with no recipes, answers,
or filename hints. Both search across `category`, `customer_state`, and `seller`.
"""

from datetime import date, timedelta
from pathlib import Path
from typing import Any
import duckdb

from src.config import (
    BASKET_PCT_CHANGE_THRESHOLD,
    BASKET_SCORE_THRESHOLD,
    PRICE_MIN_CATEGORY_ITEMS,
    PRICE_PCT_CHANGE_THRESHOLD,
    PRICE_SCORE_THRESHOLD,
    ROLLING_WINDOW,
    SEGMENT_MIN_ACTIVE_WEEKS,
    SEGMENT_MIN_MEDIAN_REVENUE,
    SEGMENT_PCT_CHANGE_THRESHOLD,
    SEGMENT_SCORE_THRESHOLD,
)
from src.tools.check_basket_and_price import check_basket_and_price
from src.tools.check_data import check_data
from src.tools.compare_periods import compare_periods
from src.tools.drill_down import drill_down
from src.tools.scan_segments import scan_segments

BASELINE_DIMENSIONS = ("category", "customer_state", "seller")
REVENUE_CHECK_TABLES = {
    "orders": ["order_id"],
    "order_items": ["order_id", "order_item_id"],
}


def _rank_largest_drops(
    con: duckdb.DuckDBPyConnection,
    target_week: str,
    top_k: int = 3,
) -> list[dict[str, Any]]:
    """Collect the largest negative revenue changes across category, state, and seller."""
    candidates: list[dict[str, Any]] = []
    for dim in BASELINE_DIMENSIONS:
        res = drill_down(con, target_week, dimension=dim, top_n=10)
        for seg in res["all_segments"]:
            if seg["change"] < 0:
                candidates.append(
                    {
                        "dimension": dim,
                        "segment": seg["segment"],
                        "change": round(float(seg["change"]), 2),
                    }
                )
    candidates.sort(key=lambda r: (r["change"], r["dimension"], r["segment"]))
    return candidates[:top_k]


def run_always_pick_baseline(db_path: Path | str, target_week: str) -> dict[str, Any]:
    """Always pick the largest drop across category, customer_state, and seller."""
    with duckdb.connect(str(db_path), read_only=True) as con:
        top_3 = _rank_largest_drops(con, target_week, top_k=3)
    return {
        "baseline": "always_pick",
        "flagged": True,
        "predicted_cause_type": "segment_drop",
        "top_1": top_3[0] if top_3 else None,
        "top_3": top_3,
    }


def run_gated_baseline(db_path: Path | str, target_week: str) -> dict[str, Any]:
    """Gate on compare_periods; if unusual, pick largest drops across category, state, seller."""
    with duckdb.connect(str(db_path), read_only=True) as con:
        cmp_res = compare_periods(con, target_week)
        if not cmp_res["is_unusual"]:
            return {
                "baseline": "gated",
                "flagged": False,
                "predicted_cause_type": "nothing_wrong",
                "top_1": None,
                "top_3": [],
                "robust_score": cmp_res["robust_score"],
                "pct_diff_vs_median": cmp_res["pct_diff_vs_median"],
            }
        top_3 = _rank_largest_drops(con, target_week, top_k=3)
    return {
        "baseline": "gated",
        "flagged": True,
        "predicted_cause_type": "segment_drop",
        "top_1": top_3[0] if top_3 else None,
        "top_3": top_3,
        "robust_score": cmp_res["robust_score"],
        "pct_diff_vs_median": cmp_res["pct_diff_vs_median"],
    }


def _estimate_duplicate_revenue_brl(
    con: duckdb.DuckDBPyConnection,
    target_week: str,
    target_end: str,
) -> float:
    """Estimate excess BRL revenue from duplicate order_items rows in target_week."""
    sql = f"""
    WITH dup_groups AS (
        SELECT
            i.order_id,
            i.order_item_id,
            COUNT(*) AS row_cnt,
            MAX(i.price) AS unit_price
        FROM order_items i
        INNER JOIN orders o ON i.order_id = o.order_id
        WHERE o.order_status NOT IN ('canceled', 'unavailable')
          AND CAST(o.order_purchase_timestamp AS DATE)
              BETWEEN DATE '{target_week}' AND DATE '{target_end}'
        GROUP BY i.order_id, i.order_item_id
        HAVING COUNT(*) > 1
    )
    SELECT COALESCE(SUM((row_cnt - 1) * unit_price), 0.0)
    FROM dup_groups
    """.strip()
    row = con.execute(sql).fetchone()
    return float(row[0]) if row and row[0] is not None else 0.0


def run_detector_baseline(
    db_path: Path | str,
    target_week: str,
    *,
    min_median_revenue: float = SEGMENT_MIN_MEDIAN_REVENUE,
    min_active_weeks: int = SEGMENT_MIN_ACTIVE_WEEKS,
    segment_score_threshold: float = SEGMENT_SCORE_THRESHOLD,
    segment_pct_threshold: float = SEGMENT_PCT_CHANGE_THRESHOLD,
    basket_score_threshold: float = BASKET_SCORE_THRESHOLD,
    basket_pct_threshold: float = BASKET_PCT_CHANGE_THRESHOLD,
    min_category_items: int = PRICE_MIN_CATEGORY_ITEMS,
    price_score_threshold: float = PRICE_SCORE_THRESHOLD,
    price_pct_threshold: float = PRICE_PCT_CHANGE_THRESHOLD,
    drops_only: bool = True,
) -> dict[str, Any]:
    """Run check_data, scan_segments, and check_basket_and_price, ranking by BRL impact."""
    target_end = (date.fromisoformat(target_week) + timedelta(days=6)).isoformat()
    candidates: list[dict[str, Any]] = []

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
            min_median_revenue=min_median_revenue,
            min_active_weeks=min_active_weeks,
            score_threshold=segment_score_threshold,
            pct_threshold=segment_pct_threshold,
        )
        bp_res = check_basket_and_price(
            con,
            target_week,
            window=ROLLING_WINDOW,
            basket_score_threshold=basket_score_threshold,
            basket_pct_threshold=basket_pct_threshold,
            min_category_items=min_category_items,
            min_active_weeks=min_active_weeks,
            price_score_threshold=price_score_threshold,
            price_pct_threshold=price_pct_threshold,
        )

        if data_res["missing_days_count"] > 0:
            prior_med = float(cmp_res["prior_8w_median"] or 0.0)
            est_brl = -data_res["missing_days_count"] * (prior_med / 7.0)
            candidates.append(
                {
                    "cause_type": "data_fault",
                    "sub_type": "missing_days",
                    "dimension": "data_quality",
                    "segment": f"missing_{data_res['missing_days_count']}_days",
                    "estimated_impact_brl": round(est_brl, 2),
                    "source_tool": "check_data",
                }
            )

        if data_res["tables_with_key_duplicates"] or data_res["tables_with_exact_duplicates"]:
            dup_brl = _estimate_duplicate_revenue_brl(con, target_week, target_end)
            if dup_brl == 0.0:
                dup_brl = 1.0
            candidates.append(
                {
                    "cause_type": "data_fault",
                    "sub_type": "duplicate_rows",
                    "dimension": "data_quality",
                    "segment": "duplicate_rows",
                    "estimated_impact_brl": round(dup_brl, 2),
                    "source_tool": "check_data",
                }
            )

    for seg in seg_res["flagged_segments"]:
        if drops_only and seg["direction"] != "drop":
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

    basket = bp_res["basket"]
    if basket["flagged"] and (not drops_only or basket["direction"] == "drop"):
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

    for cat in bp_res["flagged_category_prices"]:
        if drops_only and cat["direction"] != "drop":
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

    # Deduplicate same (dimension, segment) across detectors, keeping larger |BRL|.
    best_by_key: dict[tuple[str, str], dict[str, Any]] = {}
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
            "all_candidates": [],
        }

    top_1 = ranked[0]
    top_3 = ranked[:3]
    return {
        "baseline": "detector",
        "flagged": True,
        "predicted_cause_type": top_1["cause_type"],
        "top_1": top_1,
        "top_3": top_3,
        "all_candidates": ranked,
    }
