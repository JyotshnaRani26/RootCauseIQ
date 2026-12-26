"""Data quality check tool: missing calendar days and duplicate rows."""

from typing import Any
import duckdb

from src.config import ANALYSIS_END, ANALYSIS_START

# Real business keys per table for duplicate checks.
TABLE_KEYS: dict[str, list[str]] = {
    "customers": ["customer_id"],
    "geolocation": ["geolocation_zip_code_prefix", "geolocation_lat", "geolocation_lng"],
    "orders": ["order_id"],
    "order_items": ["order_id", "order_item_id"],
    "order_payments": ["order_id", "payment_sequential"],
    "order_reviews": ["review_id", "order_id"],
    "products": ["product_id"],
    "sellers": ["seller_id"],
    "product_category_name_translation": ["product_category_name"],
}


def check_data(
    con: duckdb.DuckDBPyConnection,
    start_date: str = ANALYSIS_START,
    end_date: str = ANALYSIS_END,
    tables: dict[str, list[str]] | None = None,
) -> dict[str, Any]:
    """Check for missing days in valid revenue orders and duplicate rows across tables.

    Args:
        con: DuckDB connection containing Olist tables and the `order_revenue` view.
        start_date: Inclusive start date (YYYY-MM-DD) for the daily calendar spine.
        end_date: Inclusive end date (YYYY-MM-DD) for the daily calendar spine.
        tables: Optional mapping of table name to business key columns.

    Returns:
        Structured dict with `missing_days`, `duplicate_checks`, `has_issues`, and `sql`.
    """
    sql_evidence: dict[str, str] = {}

    missing_days_sql = f"""
    WITH spine AS (
        SELECT gs.day::DATE AS day
        FROM GENERATE_SERIES(
            DATE '{start_date}',
            DATE '{end_date}',
            INTERVAL 1 DAY
        ) AS gs(day)
    ),
    daily AS (
        SELECT
            order_purchase_date AS day,
            COUNT(*) AS orders,
            COALESCE(SUM(item_revenue), 0.0) AS revenue
        FROM order_revenue
        WHERE is_valid_revenue_order
          AND order_purchase_date BETWEEN DATE '{start_date}' AND DATE '{end_date}'
        GROUP BY order_purchase_date
    )
    SELECT
        s.day,
        COALESCE(d.orders, 0) AS orders,
        COALESCE(d.revenue, 0.0) AS revenue
    FROM spine s
    LEFT JOIN daily d USING (day)
    WHERE COALESCE(d.orders, 0) = 0
    ORDER BY s.day
    """.strip()
    sql_evidence["missing_days"] = missing_days_sql

    missing_rows = con.execute(missing_days_sql).fetchall()
    missing_days = [str(row[0]) for row in missing_rows]

    total_days_sql = f"""
    SELECT (DATE '{end_date}' - DATE '{start_date}')::INTEGER + 1
    """.strip()
    total_days = int(con.execute(total_days_sql).fetchone()[0])

    existing_tables = {
        row[0] for row in con.execute("SHOW TABLES").fetchall()
    }
    target_tables = tables if tables is not None else TABLE_KEYS

    duplicate_checks: list[dict[str, Any]] = []
    for table_name, key_cols in target_tables.items():
        if table_name not in existing_tables:
            continue
        key_list = ", ".join(key_cols)
        dup_sql = f"""
        SELECT
            COUNT(*) AS total_rows,
            (SELECT COUNT(*) FROM (SELECT DISTINCT {key_list} FROM {table_name})) AS distinct_keys,
            (SELECT COUNT(*) FROM (SELECT DISTINCT * FROM {table_name})) AS distinct_rows
        FROM {table_name}
        """.strip()
        sql_evidence[f"duplicates_{table_name}"] = dup_sql

        total_rows, distinct_keys, distinct_rows = con.execute(dup_sql).fetchone()
        dup_key_excess = int(total_rows - distinct_keys)
        exact_dup_rows = int(total_rows - distinct_rows)

        duplicate_checks.append(
            {
                "table": table_name,
                "key_columns": list(key_cols),
                "total_rows": int(total_rows),
                "distinct_keys": int(distinct_keys),
                "duplicate_key_excess_rows": dup_key_excess,
                "exact_full_row_duplicates": exact_dup_rows,
            }
        )

    tables_with_key_dups = [
        c["table"] for c in duplicate_checks if c["duplicate_key_excess_rows"] > 0
    ]
    tables_with_exact_dups = [
        c["table"] for c in duplicate_checks if c["exact_full_row_duplicates"] > 0
    ]

    return {
        "tool": "check_data",
        "start_date": start_date,
        "end_date": end_date,
        "total_calendar_days": total_days,
        "missing_days_count": len(missing_days),
        "missing_days": missing_days,
        "duplicate_checks": duplicate_checks,
        "tables_with_key_duplicates": tables_with_key_dups,
        "tables_with_exact_duplicates": tables_with_exact_dups,
        "has_issues": bool(
            missing_days or tables_with_key_dups or tables_with_exact_dups
        ),
        "sql": sql_evidence,
    }
