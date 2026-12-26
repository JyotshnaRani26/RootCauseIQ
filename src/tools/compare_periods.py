"""Period comparison tool: compare a week against the previous 8 weeks."""

from datetime import date, timedelta
from typing import Any
import duckdb
import numpy as np

from src.config import (
    ANALYSIS_END,
    ANALYSIS_START,
    MAD_SCALE,
    PCT_CHANGE_THRESHOLD,
    ROBUST_SCORE_THRESHOLD,
    ROLLING_WINDOW,
)


def _baseline_bounds(target_week: str, window: int) -> tuple[str, str, str]:
    """Return (baseline_start, baseline_end, target_week_end) ISO date strings."""
    target = date.fromisoformat(target_week)
    if target.weekday() != 0:
        raise ValueError(f"target_week must be a Monday (YYYY-MM-DD), got {target_week}")
    baseline_start = target - timedelta(days=7 * window)
    baseline_end = target - timedelta(days=1)
    target_end = target + timedelta(days=6)
    return baseline_start.isoformat(), baseline_end.isoformat(), target_end.isoformat()


def _score_week_values(
    target_week: str,
    target_end: str,
    target_revenue: float,
    target_orders: int,
    prior_revenues: list[float],
    prior_weeks: list[str],
    score_threshold: float,
    pct_threshold: float,
) -> dict[str, Any]:
    """Compute robust score and diffs vs both median and mean for one target week."""
    arr = np.array(prior_revenues, dtype=float)
    median = float(np.median(arr))
    mean = float(np.mean(arr))
    mad = float(np.median(np.abs(arr - median)))
    scaled_mad = MAD_SCALE * mad

    diff_vs_median = target_revenue - median
    pct_diff_vs_median = (diff_vs_median / median * 100.0) if median != 0 else None

    diff_vs_mean = target_revenue - mean
    pct_diff_vs_mean = (diff_vs_mean / mean * 100.0) if mean != 0 else None

    robust_score = (diff_vs_median / scaled_mad) if scaled_mad > 0 else None

    passes_score = (
        robust_score is not None and abs(robust_score) >= score_threshold
    )
    passes_pct = (
        pct_diff_vs_median is not None and abs(pct_diff_vs_median) >= pct_threshold
    )
    is_unusual = bool(passes_score and passes_pct)

    target_aov = (target_revenue / target_orders) if target_orders > 0 else None
    direction = None
    if is_unusual:
        direction = "spike" if diff_vs_median > 0 else "drop"

    return {
        "target_week": target_week,
        "target_week_end": target_end,
        "target_revenue": round(target_revenue, 2),
        "target_orders": int(target_orders),
        "target_aov": round(target_aov, 2) if target_aov is not None else None,
        "baseline_weeks": prior_weeks,
        "baseline_week_revenues": [round(float(v), 2) for v in prior_revenues],
        "prior_8w_median": round(median, 2),
        "prior_8w_mean": round(mean, 2),
        "prior_8w_mad": round(mad, 2),
        "prior_8w_scaled_mad": round(scaled_mad, 2),
        "diff_vs_median": round(diff_vs_median, 2),
        "pct_diff_vs_median": (
            round(pct_diff_vs_median, 2) if pct_diff_vs_median is not None else None
        ),
        "diff_vs_mean": round(diff_vs_mean, 2),
        "pct_diff_vs_mean": (
            round(pct_diff_vs_mean, 2) if pct_diff_vs_mean is not None else None
        ),
        "robust_score": round(robust_score, 2) if robust_score is not None else None,
        "passes_score_threshold": passes_score,
        "passes_pct_threshold": passes_pct,
        "is_unusual": is_unusual,
        "direction": direction,
        "thresholds_used": {
            "robust_score_threshold": score_threshold,
            "pct_change_threshold": pct_threshold,
            "status": "provisional",
            "note": "Tune only on building cases, never on locked test cases.",
        },
    }


def compare_periods(
    con: duckdb.DuckDBPyConnection,
    target_week: str,
    window: int = ROLLING_WINDOW,
    score_threshold: float = ROBUST_SCORE_THRESHOLD,
    pct_threshold: float = PCT_CHANGE_THRESHOLD,
) -> dict[str, Any]:
    """Compare a single target week against the previous N weeks.

    A week is flagged `is_unusual=True` only if BOTH `|robust_score|` and
    `|pct_diff_vs_median|` pass their thresholds from `src/config.py`.
    Reports changes vs both the prior-N-week median and mean.
    """
    baseline_start, baseline_end, target_end = _baseline_bounds(target_week, window)

    sql = f"""
    WITH spine AS (
        SELECT
            gs.week_start::DATE AS week_start,
            (gs.week_start::DATE + INTERVAL 6 DAY)::DATE AS week_end
        FROM GENERATE_SERIES(
            DATE '{baseline_start}',
            DATE '{target_week}',
            INTERVAL 7 DAY
        ) AS gs(week_start)
    ),
    weekly AS (
        SELECT
            week_start,
            COALESCE(SUM(item_revenue), 0.0) AS revenue,
            COUNT(*) AS orders
        FROM order_revenue
        WHERE is_valid_revenue_order
          AND order_purchase_date BETWEEN DATE '{baseline_start}' AND DATE '{target_end}'
        GROUP BY week_start
    )
    SELECT
        s.week_start,
        s.week_end,
        COALESCE(w.revenue, 0.0) AS revenue,
        COALESCE(w.orders, 0) AS orders
    FROM spine s
    LEFT JOIN weekly w USING (week_start)
    ORDER BY s.week_start
    """.strip()

    rows = con.execute(sql).fetchall()
    if len(rows) != window + 1:
        raise ValueError(
            f"Expected {window + 1} weeks for window={window}, got {len(rows)}"
        )

    prior_rows = rows[:window]
    target_row = rows[window]

    result = _score_week_values(
        target_week=str(target_row[0]),
        target_end=str(target_row[1]),
        target_revenue=float(target_row[2]),
        target_orders=int(target_row[3]),
        prior_revenues=[float(r[2]) for r in prior_rows],
        prior_weeks=[str(r[0]) for r in prior_rows],
        score_threshold=score_threshold,
        pct_threshold=pct_threshold,
    )
    result["tool"] = "compare_periods"
    result["window"] = window
    result["baseline_start"] = baseline_start
    result["baseline_end"] = baseline_end
    result["sql"] = {"weekly_series": sql}
    return result


def evaluate_all_weeks(
    con: duckdb.DuckDBPyConnection,
    start_date: str = ANALYSIS_START,
    end_date: str = ANALYSIS_END,
    window: int = ROLLING_WINDOW,
    score_threshold: float = ROBUST_SCORE_THRESHOLD,
    pct_threshold: float = PCT_CHANGE_THRESHOLD,
) -> dict[str, Any]:
    """Evaluate every scored week in [start_date, end_date] and count flagged weeks."""
    sql = f"""
    WITH spine AS (
        SELECT
            gs.week_start::DATE AS week_start,
            (gs.week_start::DATE + INTERVAL 6 DAY)::DATE AS week_end
        FROM GENERATE_SERIES(
            DATE '{start_date}',
            DATE '{end_date}' - INTERVAL 6 DAY,
            INTERVAL 7 DAY
        ) AS gs(week_start)
    ),
    weekly AS (
        SELECT
            week_start,
            COALESCE(SUM(item_revenue), 0.0) AS revenue,
            COUNT(*) AS orders
        FROM order_revenue
        WHERE is_valid_revenue_order
          AND order_purchase_date BETWEEN DATE '{start_date}' AND DATE '{end_date}'
        GROUP BY week_start
    )
    SELECT
        s.week_start,
        s.week_end,
        COALESCE(w.revenue, 0.0) AS revenue,
        COALESCE(w.orders, 0) AS orders
    FROM spine s
    LEFT JOIN weekly w USING (week_start)
    ORDER BY s.week_start
    """.strip()

    rows = con.execute(sql).fetchall()
    weeks: list[dict[str, Any]] = []
    for i in range(window, len(rows)):
        prior_rows = rows[i - window : i]
        target_row = rows[i]
        scored = _score_week_values(
            target_week=str(target_row[0]),
            target_end=str(target_row[1]),
            target_revenue=float(target_row[2]),
            target_orders=int(target_row[3]),
            prior_revenues=[float(r[2]) for r in prior_rows],
            prior_weeks=[str(r[0]) for r in prior_rows],
            score_threshold=score_threshold,
            pct_threshold=pct_threshold,
        )
        weeks.append(scored)

    flagged = [w for w in weeks if w["is_unusual"]]
    return {
        "tool": "evaluate_all_weeks",
        "start_date": start_date,
        "end_date": end_date,
        "window": window,
        "total_weeks": len(rows),
        "scored_weeks_count": len(weeks),
        "flagged_count": len(flagged),
        "flagged_weeks": flagged,
        "all_scored_weeks": weeks,
        "thresholds_used": {
            "robust_score_threshold": score_threshold,
            "pct_change_threshold": pct_threshold,
            "status": "provisional",
            "note": "Tune only on building cases, never on locked test cases.",
        },
        "sql": {"all_weeks_series": sql},
    }
