"""Metric decomposition tool: exact order-count vs AOV split."""

from datetime import date, timedelta
from typing import Any
import duckdb

from src.config import ROLLING_WINDOW


def split_metric(
    con: duckdb.DuckDBPyConnection,
    target_week: str,
    window: int = ROLLING_WINDOW,
) -> dict[str, Any]:
    """Split revenue change vs prior-N-week average into exact order-count and AOV effects.

    Uses the symmetric midpoint (Shapley) decomposition:
        order_effect = (N1 - N0) * (A0 + A1) / 2
        aov_effect   = (A1 - A0) * (N0 + N1) / 2

    Algebraically:
        order_effect + aov_effect == N1*A1 - N0*A0 == R1 - R0  (exact, zero residual).
    """
    target = date.fromisoformat(target_week)
    if target.weekday() != 0:
        raise ValueError(f"target_week must be a Monday (YYYY-MM-DD), got {target_week}")
    baseline_start = (target - timedelta(days=7 * window)).isoformat()
    baseline_end = (target - timedelta(days=1)).isoformat()
    target_end = (target + timedelta(days=6)).isoformat()

    sql = f"""
    SELECT
        'baseline' AS period,
        COALESCE(SUM(item_revenue), 0.0) / {window}.0 AS revenue,
        COUNT(*) / {window}.0 AS orders
    FROM order_revenue
    WHERE is_valid_revenue_order
      AND order_purchase_date BETWEEN DATE '{baseline_start}' AND DATE '{baseline_end}'
    UNION ALL
    SELECT
        'target' AS period,
        COALESCE(SUM(item_revenue), 0.0) AS revenue,
        COUNT(*)::DOUBLE AS orders
    FROM order_revenue
    WHERE is_valid_revenue_order
      AND order_purchase_date BETWEEN DATE '{target_week}' AND DATE '{target_end}'
    """.strip()

    rows = {row[0]: (float(row[1]), float(row[2])) for row in con.execute(sql).fetchall()}
    r0, n0 = rows["baseline"]
    r1, n1 = rows["target"]

    total_change = r1 - r0
    a0 = (r0 / n0) if n0 > 0 else 0.0
    a1 = (r1 / n1) if n1 > 0 else 0.0

    # Handle zero-order edge cases so effects still sum exactly to r1 - r0.
    if n0 == 0 and n1 == 0:
        order_effect = 0.0
        aov_effect = 0.0
    elif n0 == 0:
        order_effect = r1
        aov_effect = 0.0
    elif n1 == 0:
        order_effect = -r0
        aov_effect = 0.0
    else:
        order_effect = (n1 - n0) * (a0 + a1) / 2.0
        aov_effect = (a1 - a0) * (n0 + n1) / 2.0

    reconciliation_diff = (order_effect + aov_effect) - total_change

    return {
        "tool": "split_metric",
        "method": "symmetric_midpoint",
        "target_week": target_week,
        "target_week_end": target_end,
        "baseline_start": baseline_start,
        "baseline_end": baseline_end,
        "window": window,
        "baseline": {
            "revenue": r0,
            "orders": n0,
            "aov": a0 if n0 > 0 else None,
        },
        "target": {
            "revenue": r1,
            "orders": n1,
            "aov": a1 if n1 > 0 else None,
        },
        "total_change": total_change,
        "total_pct_change": ((total_change / r0) * 100.0) if r0 != 0 else None,
        "order_effect": order_effect,
        "aov_effect": aov_effect,
        "order_effect_share_pct": (
            (order_effect / total_change) * 100.0 if total_change != 0 else None
        ),
        "aov_effect_share_pct": (
            (aov_effect / total_change) * 100.0 if total_change != 0 else None
        ),
        "reconciliation_diff": reconciliation_diff,
        "sql": {"period_totals": sql},
    }
