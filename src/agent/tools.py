"""Tool declarations and execution wrapper for existing Stage 3 DuckDB tools."""

from datetime import date
from pathlib import Path
from typing import Any
import duckdb

from src.config import ROLLING_WINDOW
from src.tools.check_basket_and_price import check_basket_and_price
from src.tools.check_data import check_data
from src.tools.compare_periods import compare_periods
from src.tools.drill_down import drill_down
from src.tools.scan_segments import scan_segments
from src.tools.split_metric import split_metric

TOOL_DECLARATIONS: list[dict[str, Any]] = [
    {
        "name": "compare_periods",
        "description": (
            "Compare target_week total revenue and orders against the prior 8 weeks "
            "using median, mean, MAD, robust_score, and pct_diff_vs_median."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "target_week": {
                    "type": "STRING",
                    "description": "Monday of target week in YYYY-MM-DD format.",
                },
                "window": {
                    "type": "INTEGER",
                    "description": "Number of prior weeks in rolling baseline (default 8).",
                },
            },
            "required": ["target_week"],
        },
    },
    {
        "name": "check_data",
        "description": (
            "Check for missing calendar days with zero valid orders and duplicate "
            "rows across Olist tables within a date range."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "start_date": {
                    "type": "STRING",
                    "description": "Inclusive start date YYYY-MM-DD.",
                },
                "end_date": {
                    "type": "STRING",
                    "description": "Inclusive end date YYYY-MM-DD.",
                },
            },
            "required": ["start_date", "end_date"],
        },
    },
    {
        "name": "split_metric",
        "description": (
            "Decompose revenue change vs prior 8-week average into exact "
            "order_effect and aov_effect."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "target_week": {
                    "type": "STRING",
                    "description": "Monday of target week in YYYY-MM-DD format.",
                },
                "window": {
                    "type": "INTEGER",
                    "description": "Number of prior weeks (default 8).",
                },
            },
            "required": ["target_week"],
        },
    },
    {
        "name": "scan_segments",
        "description": (
            "Scan category, customer_state, and seller shares against their own "
            "prior 8 weeks and rank flagged segments by estimated BRL impact."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "target_week": {
                    "type": "STRING",
                    "description": "Monday of target week in YYYY-MM-DD format.",
                },
                "window": {
                    "type": "INTEGER",
                    "description": "Number of prior weeks (default 8).",
                },
            },
            "required": ["target_week"],
        },
    },
    {
        "name": "check_basket_and_price",
        "description": (
            "Detect unusual shifts in items per order (basket size) and in "
            "category unit prices."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "target_week": {
                    "type": "STRING",
                    "description": "Monday of target week in YYYY-MM-DD format.",
                },
                "window": {
                    "type": "INTEGER",
                    "description": "Number of prior weeks (default 8).",
                },
            },
            "required": ["target_week"],
        },
    },
    {
        "name": "drill_down",
        "description": (
            "Break down revenue change by one dimension (category, customer_state, "
            "seller, or payment_type), optionally filtered by another dimension."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "target_week": {
                    "type": "STRING",
                    "description": "Monday of target week in YYYY-MM-DD format.",
                },
                "dimension": {
                    "type": "STRING",
                    "description": "One of: category, customer_state, seller, payment_type.",
                },
                "top_n": {
                    "type": "INTEGER",
                    "description": "Number of top segments to return (default 10).",
                },
                "window": {
                    "type": "INTEGER",
                    "description": "Number of prior weeks (default 8).",
                },
                "filters": {
                    "type": "OBJECT",
                    "description": "Optional dimension->value filter map, e.g. {\"category\": \"bed_bath_table\"}.",
                },
            },
            "required": ["target_week", "dimension"],
        },
    },
]


def _enrich_check_data_for_window(
    con: duckdb.DuckDBPyConnection,
    start_date: str,
    end_date: str,
    res: dict[str, Any],
) -> dict[str, Any]:
    """Isolate target-window duplicates in orders/order_items from permanent geolocation duplicates."""
    orders_sql = f"""
    SELECT
        COUNT(*) AS total_rows,
        COUNT(DISTINCT order_id) AS distinct_keys
    FROM orders
    WHERE CAST(order_purchase_timestamp AS DATE)
        BETWEEN DATE '{start_date}' AND DATE '{end_date}'
    """.strip()
    o_total, o_distinct = con.execute(orders_sql).fetchone()
    orders_key_dups = int(o_total - o_distinct)

    items_sql = f"""
    WITH window_items AS (
        SELECT i.*
        FROM order_items i
        INNER JOIN orders o ON i.order_id = o.order_id
        WHERE CAST(o.order_purchase_timestamp AS DATE)
            BETWEEN DATE '{start_date}' AND DATE '{end_date}'
    )
    SELECT
        COUNT(*) AS total_rows,
        (SELECT COUNT(*) FROM (SELECT DISTINCT order_id, order_item_id FROM window_items)) AS distinct_keys,
        (SELECT COUNT(*) FROM (SELECT DISTINCT * FROM window_items)) AS distinct_rows
    FROM window_items
    """.strip()
    i_total, i_distinct_keys, i_distinct_rows = con.execute(items_sql).fetchone()
    items_key_dups = int(i_total - i_distinct_keys)
    items_exact_dups = int(i_total - i_distinct_rows)

    dup_rev_sql = f"""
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
              BETWEEN DATE '{start_date}' AND DATE '{end_date}'
        GROUP BY i.order_id, i.order_item_id
        HAVING COUNT(*) > 1
    )
    SELECT COALESCE(SUM((row_cnt - 1) * unit_price), 0.0) AS duplicate_revenue_brl
    FROM dup_groups
    """.strip()
    dup_rev_row = con.execute(dup_rev_sql).fetchone()
    dup_rev_brl = round(float(dup_rev_row[0]) if dup_rev_row and dup_rev_row[0] is not None else 0.0, 2)

    window_rev_sql = f"""
    SELECT COALESCE(SUM(i.price), 0.0)
    FROM order_items i
    INNER JOIN orders o ON i.order_id = o.order_id
    WHERE o.order_status NOT IN ('canceled', 'unavailable')
      AND CAST(o.order_purchase_timestamp AS DATE)
          BETWEEN DATE '{start_date}' AND DATE '{end_date}'
    """.strip()
    win_rev_row = con.execute(window_rev_sql).fetchone()
    window_rev_brl = round(float(win_rev_row[0]) if win_rev_row and win_rev_row[0] is not None else 0.0, 2)
    rev_excl_dups_brl = round(window_rev_brl - dup_rev_brl, 2)

    prior_median_brl: float | None = None
    prior_mean_brl: float | None = None
    remaining_vs_median_brl: float | None = None
    remaining_vs_mean_brl: float | None = None
    if date.fromisoformat(start_date).weekday() == 0:
        cmp_res = compare_periods(con, target_week=start_date, window=ROLLING_WINDOW)
        prior_median_brl = round(float(cmp_res["prior_8w_median"]), 2)
        prior_mean_brl = round(float(cmp_res["prior_8w_mean"]), 2)
        remaining_vs_median_brl = round(rev_excl_dups_brl - prior_median_brl, 2)
        remaining_vs_mean_brl = round(rev_excl_dups_brl - prior_mean_brl, 2)

    missing_count = int(res.get("missing_days_count", 0))
    target_has_issues = bool(
        missing_count > 0
        or orders_key_dups > 0
        or items_key_dups > 0
        or items_exact_dups > 0
    )

    non_geo_checks = [
        c for c in res.get("duplicate_checks", []) if c.get("table") != "geolocation"
    ]
    geo_checks = [
        c for c in res.get("duplicate_checks", []) if c.get("table") == "geolocation"
    ]

    enriched = dict(res)
    enriched["duplicate_checks"] = non_geo_checks
    enriched["reference_table_duplicate_checks"] = geo_checks
    enriched["tables_with_key_duplicates"] = [
        t for t in res.get("tables_with_key_duplicates", []) if t != "geolocation"
    ]
    enriched["tables_with_exact_duplicates"] = [
        t for t in res.get("tables_with_exact_duplicates", []) if t != "geolocation"
    ]
    enriched["target_window_issues"] = {
        "start_date": start_date,
        "end_date": end_date,
        "missing_days_count": missing_count,
        "missing_days": list(res.get("missing_days", [])),
        "orders_total_rows": int(o_total),
        "orders_key_duplicates": orders_key_dups,
        "order_items_total_rows": int(i_total),
        "order_items_key_duplicates": items_key_dups,
        "order_items_exact_duplicates": items_exact_dups,
        "duplicate_revenue_brl": dup_rev_brl,
        "target_week_revenue_brl": window_rev_brl,
        "revenue_excluding_duplicates_brl": rev_excl_dups_brl,
        "prior_8w_median_brl": prior_median_brl,
        "prior_8w_mean_brl": prior_mean_brl,
        "remaining_change_vs_median_brl": remaining_vs_median_brl,
        "remaining_change_vs_mean_brl": remaining_vs_mean_brl,
        "has_issues": target_has_issues,
    }
    enriched["has_issues"] = bool(
        target_has_issues
        or enriched["tables_with_key_duplicates"]
        or enriched["tables_with_exact_duplicates"]
    )
    sql_map = dict(res.get("sql", {}))
    sql_map["target_window_orders_duplicates"] = orders_sql
    sql_map["target_window_order_items_duplicates"] = items_sql
    sql_map["target_window_duplicate_revenue_brl"] = dup_rev_sql
    enriched["sql"] = sql_map
    return enriched


def execute_tool(
    db_path: Path | str,
    name: str,
    args: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Execute one Stage 3 tool read-only against db_path and return its full dict."""
    params = dict(args or {})
    try:
        with duckdb.connect(str(db_path), read_only=True) as con:
            if name == "compare_periods":
                return compare_periods(
                    con,
                    target_week=params["target_week"],
                    window=int(params.get("window", ROLLING_WINDOW)),
                )
            if name == "check_data":
                res = check_data(
                    con,
                    start_date=params["start_date"],
                    end_date=params["end_date"],
                )
                return _enrich_check_data_for_window(
                    con,
                    start_date=params["start_date"],
                    end_date=params["end_date"],
                    res=res,
                )
            if name == "split_metric":
                return split_metric(
                    con,
                    target_week=params["target_week"],
                    window=int(params.get("window", ROLLING_WINDOW)),
                )
            if name == "scan_segments":
                return scan_segments(
                    con,
                    target_week=params["target_week"],
                    window=int(params.get("window", ROLLING_WINDOW)),
                )
            if name == "check_basket_and_price":
                return check_basket_and_price(
                    con,
                    target_week=params["target_week"],
                    window=int(params.get("window", ROLLING_WINDOW)),
                )
            if name == "drill_down":
                return drill_down(
                    con,
                    target_week=params["target_week"],
                    dimension=params["dimension"],
                    top_n=int(params.get("top_n", 10)),
                    window=int(params.get("window", ROLLING_WINDOW)),
                    filters=params.get("filters"),
                )
            return {"error": f"Unknown tool: {name}"}
    except Exception as exc:
        return {"error": f"{type(exc).__name__}: {exc}"}
