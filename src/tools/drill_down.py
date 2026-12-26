"""Dimension drill-down tool with exact additivity and excess-change ranking."""

from datetime import date, timedelta
from typing import Any
import duckdb

from src.config import ROLLING_WINDOW

VALID_DIMENSIONS = ("category", "customer_state", "seller", "payment_type")


def _sql_literal(value: str) -> str:
    """Safely quote a SQL string literal."""
    return "'" + str(value).replace("'", "''") + "'"


def _build_dimension_sql(
    dimension: str,
    baseline_start: str,
    baseline_end: str,
    target_week: str,
    target_end: str,
    window: int,
    filters: dict[str, str] | None = None,
) -> str:
    """Build SQL that aggregates segment revenue without double counting.

    When `filters` is supplied (e.g. `{"category": "health_beauty"}`), queries at
    the `order_items` grain with many-to-one joins to `order_revenue`, `products`,
    `product_category_name_translation`, and `main_payment` so sums stay exact.
    """
    if dimension not in VALID_DIMENSIONS:
        raise ValueError(
            f"Unsupported dimension '{dimension}'. Choose from: {VALID_DIMENSIONS}"
        )

    active_filters = filters or {}
    for f_dim in active_filters:
        if f_dim not in VALID_DIMENSIONS:
            raise ValueError(
                f"Unsupported filter dimension '{f_dim}'. Choose from: {VALID_DIMENSIONS}"
            )

    if active_filters:
        dim_expr = {
            "category": "COALESCE(t.product_category_name_english, p.product_category_name, 'unknown')",
            "seller": "COALESCE(i.seller_id, 'unknown')",
            "customer_state": "COALESCE(r.customer_state, 'unknown')",
            "payment_type": "COALESCE(mp.payment_type, 'unknown')",
        }
        needs_payment = dimension == "payment_type" or "payment_type" in active_filters
        needs_product = dimension == "category" or "category" in active_filters

        cte_parts: list[str] = []
        if needs_payment:
            cte_parts.append("""main_payment AS (
            SELECT
                order_id,
                payment_type
            FROM (
                SELECT
                    order_id,
                    payment_type,
                    ROW_NUMBER() OVER (
                        PARTITION BY order_id
                        ORDER BY payment_value DESC, payment_sequential ASC
                    ) AS rn
                FROM order_payments
            )
            WHERE rn = 1
        )""")

        join_parts = [
            "FROM order_items i",
            "INNER JOIN order_revenue r ON i.order_id = r.order_id",
        ]
        if needs_product:
            join_parts.append("LEFT JOIN products p ON i.product_id = p.product_id")
            join_parts.append(
                "LEFT JOIN product_category_name_translation t "
                "ON p.product_category_name = t.product_category_name"
            )
        if needs_payment:
            join_parts.append("LEFT JOIN main_payment mp ON r.order_id = mp.order_id")

        where_parts = ["r.is_valid_revenue_order"]
        for f_dim, f_val in sorted(active_filters.items()):
            where_parts.append(f"{dim_expr[f_dim]} = {_sql_literal(f_val)}")

        cte_parts.append(
            "base_rows AS (\n"
            "            SELECT\n"
            "                r.order_purchase_date,\n"
            f"                {dim_expr[dimension]} AS segment,\n"
            "                i.price AS revenue\n"
            + "            " + "\n            ".join(join_parts) + "\n"
            + "            WHERE " + "\n              AND ".join(where_parts) + "\n"
            "        )"
        )
        source_cte = ",\n        ".join(cte_parts)
    elif dimension == "category":
        source_cte = """
        base_rows AS (
            SELECT
                r.order_purchase_date,
                COALESCE(t.product_category_name_english, p.product_category_name, 'unknown') AS segment,
                i.price AS revenue
            FROM order_items i
            INNER JOIN order_revenue r
                ON i.order_id = r.order_id
            LEFT JOIN products p
                ON i.product_id = p.product_id
            LEFT JOIN product_category_name_translation t
                ON p.product_category_name = t.product_category_name
            WHERE r.is_valid_revenue_order
        )
        """
    elif dimension == "seller":
        source_cte = """
        base_rows AS (
            SELECT
                r.order_purchase_date,
                COALESCE(i.seller_id, 'unknown') AS segment,
                i.price AS revenue
            FROM order_items i
            INNER JOIN order_revenue r
                ON i.order_id = r.order_id
            WHERE r.is_valid_revenue_order
        )
        """
    elif dimension == "customer_state":
        source_cte = """
        base_rows AS (
            SELECT
                r.order_purchase_date,
                COALESCE(r.customer_state, 'unknown') AS segment,
                r.item_revenue AS revenue
            FROM order_revenue r
            WHERE r.is_valid_revenue_order
        )
        """
    elif dimension == "payment_type":
        # Choose exactly one main payment type per order to prevent double counting.
        source_cte = """
        main_payment AS (
            SELECT
                order_id,
                payment_type
            FROM (
                SELECT
                    order_id,
                    payment_type,
                    ROW_NUMBER() OVER (
                        PARTITION BY order_id
                        ORDER BY payment_value DESC, payment_sequential ASC
                    ) AS rn
                FROM order_payments
            )
            WHERE rn = 1
        ),
        base_rows AS (
            SELECT
                r.order_purchase_date,
                COALESCE(mp.payment_type, 'unknown') AS segment,
                r.item_revenue AS revenue
            FROM order_revenue r
            LEFT JOIN main_payment mp
                ON r.order_id = mp.order_id
            WHERE r.is_valid_revenue_order
        )
        """
    else:
        raise ValueError(
            f"Unsupported dimension '{dimension}'. Choose from: {VALID_DIMENSIONS}"
        )

    sql = f"""
    WITH {source_cte.strip()},
    baseline AS (
        SELECT
            segment,
            COALESCE(SUM(revenue), 0.0) / {window}.0 AS baseline_revenue
        FROM base_rows
        WHERE order_purchase_date BETWEEN DATE '{baseline_start}' AND DATE '{baseline_end}'
        GROUP BY segment
    ),
    target AS (
        SELECT
            segment,
            COALESCE(SUM(revenue), 0.0) AS target_revenue
        FROM base_rows
        WHERE order_purchase_date BETWEEN DATE '{target_week}' AND DATE '{target_end}'
        GROUP BY segment
    )
    SELECT
        COALESCE(b.segment, t.segment) AS segment,
        COALESCE(b.baseline_revenue, 0.0) AS baseline_revenue,
        COALESCE(t.target_revenue, 0.0) AS target_revenue,
        COALESCE(t.target_revenue, 0.0) - COALESCE(b.baseline_revenue, 0.0) AS change
    FROM baseline b
    FULL OUTER JOIN target t
        ON b.segment = t.segment
    ORDER BY ABS(COALESCE(t.target_revenue, 0.0) - COALESCE(b.baseline_revenue, 0.0)) DESC,
             segment ASC
    """.strip()
    return sql


def _group_tail_into_other(
    rows: list[dict[str, Any]],
    top_n: int,
    total_baseline: float,
    total_change: float,
    sort_key: str,
) -> list[dict[str, Any]]:
    """Keep the top_n rows by |sort_key| and roll the remaining rows into 'other'."""
    ordered = sorted(
        rows,
        key=lambda r: (-abs(r[sort_key]), r["segment"]),
    )
    if len(ordered) <= top_n:
        return ordered

    head = ordered[:top_n]
    tail = ordered[top_n:]

    other_baseline = sum(r["baseline_revenue"] for r in tail)
    other_target = sum(r["target_revenue"] for r in tail)
    other_change = other_target - other_baseline
    other_pct = (
        (other_change / other_baseline) * 100.0 if other_baseline != 0 else None
    )
    other_share = (
        other_baseline / total_baseline if total_baseline != 0 else 0.0
    )
    other_excess = other_change - (other_share * total_change)

    other_row = {
        "segment": "other",
        "baseline_revenue": other_baseline,
        "target_revenue": other_target,
        "change": other_change,
        "pct_change": other_pct,
        "baseline_share": other_share,
        "excess_change": other_excess,
        "share_of_total_change_pct": (
            (other_change / total_change) * 100.0 if total_change != 0 else None
        ),
        "grouped_segment_count": len(tail),
    }
    return head + [other_row]


def drill_down(
    con: duckdb.DuckDBPyConnection,
    target_week: str,
    dimension: str,
    window: int = ROLLING_WINDOW,
    top_n: int = 10,
    filters: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Rank segment contributors for a week vs prior-N-week mean revenue.

    Computes for every segment (including segments present in only one period):
    - `baseline_revenue`, `target_revenue`, `change`, `pct_change`
    - `baseline_share = baseline_revenue / total_baseline`
    - `excess_change = change - (baseline_share * total_change)` (sums to ~0)

    Optional `filters` restricts the drill-down to a slice (e.g.
    `{"category": "health_beauty"}` while drilling `customer_state`).

    Returns both rankings (`by_actual_change` and `by_excess_change`), each
    with the tail grouped into `'other'` so totals add up exactly.
    """
    target = date.fromisoformat(target_week)
    if target.weekday() != 0:
        raise ValueError(f"target_week must be a Monday (YYYY-MM-DD), got {target_week}")
    baseline_start = (target - timedelta(days=7 * window)).isoformat()
    baseline_end = (target - timedelta(days=1)).isoformat()
    target_end = (target + timedelta(days=6)).isoformat()

    sql = _build_dimension_sql(
        dimension=dimension,
        baseline_start=baseline_start,
        baseline_end=baseline_end,
        target_week=target_week,
        target_end=target_end,
        window=window,
        filters=filters,
    )

    raw_rows = con.execute(sql).fetchall()

    total_baseline = sum(float(r[1]) for r in raw_rows)
    total_target = sum(float(r[2]) for r in raw_rows)
    total_change = total_target - total_baseline

    segments: list[dict[str, Any]] = []
    for seg, b_rev, t_rev, chg in raw_rows:
        b = float(b_rev)
        t = float(t_rev)
        c = float(chg)
        pct = (c / b) * 100.0 if b != 0 else None
        b_share = (b / total_baseline) if total_baseline != 0 else 0.0
        excess = c - (b_share * total_change)
        segments.append(
            {
                "segment": str(seg),
                "baseline_revenue": b,
                "target_revenue": t,
                "change": c,
                "pct_change": pct,
                "baseline_share": b_share,
                "excess_change": excess,
                "share_of_total_change_pct": (
                    (c / total_change) * 100.0 if total_change != 0 else None
                ),
            }
        )

    by_actual = _group_tail_into_other(
        segments, top_n=top_n, total_baseline=total_baseline, total_change=total_change, sort_key="change"
    )
    by_excess = _group_tail_into_other(
        segments, top_n=top_n, total_baseline=total_baseline, total_change=total_change, sort_key="excess_change"
    )

    sum_changes_all = sum(r["change"] for r in segments)
    sum_excess_all = sum(r["excess_change"] for r in segments)
    sum_changes_actual_table = sum(r["change"] for r in by_actual)
    sum_excess_excess_table = sum(r["excess_change"] for r in by_excess)

    return {
        "tool": "drill_down",
        "dimension": dimension,
        "filters": dict(filters) if filters else {},
        "target_week": target_week,
        "target_week_end": target_end,
        "baseline_start": baseline_start,
        "baseline_end": baseline_end,
        "window": window,
        "top_n": top_n,
        "total_segments": len(segments),
        "total_baseline_revenue": total_baseline,
        "total_target_revenue": total_target,
        "total_change": total_change,
        "sum_segment_changes": sum_changes_all,
        "reconciliation_diff": sum_changes_all - total_change,
        "table_change_reconciliation_diff": sum_changes_actual_table - total_change,
        "sum_excess_change": sum_excess_all,
        "table_excess_change_sum": sum_excess_excess_table,
        "by_actual_change": by_actual,
        "by_excess_change": by_excess,
        "all_segments": segments,
        "sql": {"segment_revenue": sql},
    }
