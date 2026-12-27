"""Segment scanner: compare each category, state, and seller to its own prior 8 weeks."""

from datetime import date, timedelta
from typing import Any
import duckdb
import numpy as np

from src.config import (
    MAD_SCALE,
    ROLLING_WINDOW,
    SEGMENT_MIN_ACTIVE_WEEKS,
    SEGMENT_MIN_MEDIAN_REVENUE,
    SEGMENT_PCT_CHANGE_THRESHOLD,
    SEGMENT_SCORE_THRESHOLD,
)

SCAN_DIMENSIONS = ("category", "customer_state", "seller")


def _baseline_bounds(target_week: str, window: int) -> tuple[str, str, str]:
    target = date.fromisoformat(target_week)
    if target.weekday() != 0:
        raise ValueError(f"target_week must be a Monday (YYYY-MM-DD), got {target_week}")
    baseline_start = target - timedelta(days=7 * window)
    baseline_end = target - timedelta(days=1)
    target_end = target + timedelta(days=6)
    return baseline_start.isoformat(), baseline_end.isoformat(), target_end.isoformat()


def _dimension_weekly_sql(
    dimension: str,
    baseline_start: str,
    target_end: str,
) -> str:
    if dimension == "category":
        source_cte = """
        SELECT
            r.week_start,
            COALESCE(t.product_category_name_english, p.product_category_name, 'unknown') AS segment,
            SUM(i.price) AS revenue
        FROM order_items i
        INNER JOIN order_revenue r ON i.order_id = r.order_id
        LEFT JOIN products p ON i.product_id = p.product_id
        LEFT JOIN product_category_name_translation t
            ON p.product_category_name = t.product_category_name
        WHERE r.is_valid_revenue_order
          AND r.order_purchase_date BETWEEN DATE '{baseline_start}' AND DATE '{target_end}'
        GROUP BY r.week_start, segment
        """
    elif dimension == "seller":
        source_cte = """
        SELECT
            r.week_start,
            COALESCE(i.seller_id, 'unknown') AS segment,
            SUM(i.price) AS revenue
        FROM order_items i
        INNER JOIN order_revenue r ON i.order_id = r.order_id
        WHERE r.is_valid_revenue_order
          AND r.order_purchase_date BETWEEN DATE '{baseline_start}' AND DATE '{target_end}'
        GROUP BY r.week_start, segment
        """
    elif dimension == "customer_state":
        source_cte = """
        SELECT
            r.week_start,
            COALESCE(r.customer_state, 'unknown') AS segment,
            SUM(r.item_revenue) AS revenue
        FROM order_revenue r
        WHERE r.is_valid_revenue_order
          AND r.order_purchase_date BETWEEN DATE '{baseline_start}' AND DATE '{target_end}'
        GROUP BY r.week_start, segment
        """
    else:
        raise ValueError(
            f"Unsupported dimension '{dimension}'. Choose from: {SCAN_DIMENSIONS}"
        )
    return source_cte.format(
        baseline_start=baseline_start,
        target_end=target_end,
    ).strip()


def scan_segments(
    con: duckdb.DuckDBPyConnection,
    target_week: str,
    dimensions: tuple[str, ...] = SCAN_DIMENSIONS,
    window: int = ROLLING_WINDOW,
    min_median_revenue: float = SEGMENT_MIN_MEDIAN_REVENUE,
    min_active_weeks: int = SEGMENT_MIN_ACTIVE_WEEKS,
    score_threshold: float = SEGMENT_SCORE_THRESHOLD,
    pct_threshold: float = SEGMENT_PCT_CHANGE_THRESHOLD,
) -> dict[str, Any]:
    """Scan category, customer_state, and seller against their own prior N weeks.

    Each segment is scored on its weekly share of total revenue (relative to the
    overall market), so a market-wide move does not flag every segment.
    Segments below `min_median_revenue` or `min_active_weeks` are skipped.
    Flagged segments are ranked by `|estimated_impact_brl|` descending.
    """
    baseline_start, baseline_end, target_end = _baseline_bounds(target_week, window)

    spine_sql = f"""
    WITH spine AS (
        SELECT gs.week_start::DATE AS week_start
        FROM GENERATE_SERIES(
            DATE '{baseline_start}',
            DATE '{target_week}',
            INTERVAL 7 DAY
        ) AS gs(week_start)
    ),
    weekly AS (
        SELECT
            week_start,
            COALESCE(SUM(item_revenue), 0.0) AS revenue
        FROM order_revenue
        WHERE is_valid_revenue_order
          AND order_purchase_date BETWEEN DATE '{baseline_start}' AND DATE '{target_end}'
        GROUP BY week_start
    )
    SELECT s.week_start, COALESCE(w.revenue, 0.0) AS total_revenue
    FROM spine s
    LEFT JOIN weekly w USING (week_start)
    ORDER BY s.week_start
    """.strip()

    total_rows = con.execute(spine_sql).fetchall()
    if len(total_rows) != window + 1:
        raise ValueError(
            f"Expected {window + 1} weeks for window={window}, got {len(total_rows)}"
        )

    week_list = [str(r[0]) for r in total_rows]
    week_index = {w: idx for idx, w in enumerate(week_list)}
    total_revs = [float(r[1]) for r in total_rows]
    total_target_rev = total_revs[window]

    sql_evidence: dict[str, str] = {"total_weekly": spine_sql}
    flagged: list[dict[str, Any]] = []
    checked_count = 0
    filtered_out_count = 0

    for dim in dimensions:
        dim_sql = _dimension_weekly_sql(dim, baseline_start, target_end)
        sql_evidence[f"segment_weekly_{dim}"] = dim_sql
        rows = con.execute(dim_sql).fetchall()

        seg_series: dict[str, list[float]] = {}
        for wk_raw, seg_raw, rev_raw in rows:
            wk = str(wk_raw)
            if wk not in week_index:
                continue
            seg = str(seg_raw)
            if seg not in seg_series:
                seg_series[seg] = [0.0] * (window + 1)
            seg_series[seg][week_index[wk]] = float(rev_raw)

        for seg, revs in seg_series.items():
            prior_revs = revs[:window]
            target_rev = revs[window]
            active_weeks = sum(1 for v in prior_revs if v > 0.0)
            median_rev = float(np.median(np.array(prior_revs, dtype=float)))

            if median_rev < min_median_revenue or active_weeks < min_active_weeks:
                filtered_out_count += 1
                continue

            checked_count += 1
            prior_shares = [
                (prior_revs[i] / total_revs[i]) if total_revs[i] > 0 else 0.0
                for i in range(window)
            ]
            target_share = (target_rev / total_target_rev) if total_target_rev > 0 else 0.0

            share_arr = np.array(prior_shares, dtype=float)
            median_share = float(np.median(share_arr))
            mad_share = float(np.median(np.abs(share_arr - median_share)))
            scaled_mad_share = MAD_SCALE * mad_share

            share_diff = target_share - median_share
            share_pct_diff = (
                (share_diff / median_share) * 100.0 if median_share > 0 else None
            )
            share_robust_score = (
                (share_diff / scaled_mad_share) if scaled_mad_share > 0 else None
            )

            estimated_impact_brl = share_diff * total_target_rev
            passes_score = (
                share_robust_score is not None
                and abs(share_robust_score) >= score_threshold
            )
            passes_pct = (
                share_pct_diff is not None and abs(share_pct_diff) >= pct_threshold
            )

            if passes_score and passes_pct:
                flagged.append(
                    {
                        "dimension": dim,
                        "segment": seg,
                        "direction": "drop" if share_diff < 0 else "spike",
                        "target_revenue": round(target_rev, 2),
                        "prior_8w_median_revenue": round(median_rev, 2),
                        "target_share_pct": round(target_share * 100.0, 3),
                        "prior_8w_median_share_pct": round(median_share * 100.0, 3),
                        "share_pct_diff": round(float(share_pct_diff), 2),
                        "share_robust_score": round(float(share_robust_score), 2),
                        "estimated_impact_brl": round(float(estimated_impact_brl), 2),
                    }
                )

    flagged.sort(
        key=lambda r: (-abs(r["estimated_impact_brl"]), r["dimension"], r["segment"])
    )

    return {
        "tool": "scan_segments",
        "target_week": target_week,
        "target_week_end": target_end,
        "baseline_start": baseline_start,
        "baseline_end": baseline_end,
        "window": window,
        "dimensions": list(dimensions),
        "checked_segments_count": checked_count,
        "filtered_out_count": filtered_out_count,
        "flagged_count": len(flagged),
        "flagged_segments": flagged,
        "has_issues": len(flagged) > 0,
        "thresholds_used": {
            "min_median_revenue": min_median_revenue,
            "min_active_weeks": min_active_weeks,
            "score_threshold": score_threshold,
            "pct_change_threshold": pct_threshold,
        },
        "sql": sql_evidence,
    }
