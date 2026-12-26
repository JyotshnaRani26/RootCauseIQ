"""Materialize temporary mutated DuckDB copies from case recipes.

Never modifies the original database file (`data/olist.duckdb`).
"""

from datetime import date, timedelta
from pathlib import Path
import shutil
import duckdb

from src.revenue import create_order_revenue_view


def _sql_literal(value: str) -> str:
    return "'" + str(value).replace("'", "''") + "'"


def _week_bounds(target_week: str) -> tuple[str, str]:
    start = date.fromisoformat(target_week)
    if start.weekday() != 0:
        raise ValueError(f"target_week must be a Monday (YYYY-MM-DD), got {target_week}")
    end = start + timedelta(days=6)
    return start.isoformat(), end.isoformat()


def apply_mutation(
    con: duckdb.DuckDBPyConnection,
    target_week: str,
    mutation: dict,
) -> None:
    """Apply a single planting mutation in place on a temporary DB connection."""
    kind = mutation["kind"]
    week_start, week_end = _week_bounds(target_week)

    if kind == "nothing_wrong":
        return

    if kind == "category_state_collapse":
        cat_sql = _sql_literal(mutation["category"])
        state_sql = _sql_literal(mutation["customer_state"])
        pct = float(mutation["strength_pct"])
        order_rows = con.execute(
            f"""
            SELECT DISTINCT r.order_id
            FROM order_revenue r
            INNER JOIN order_items i ON r.order_id = i.order_id
            LEFT JOIN products p ON i.product_id = p.product_id
            LEFT JOIN product_category_name_translation t
                ON p.product_category_name = t.product_category_name
            WHERE r.is_valid_revenue_order
              AND r.order_purchase_date BETWEEN DATE '{week_start}' AND DATE '{week_end}'
              AND r.customer_state = {state_sql}
              AND COALESCE(t.product_category_name_english, p.product_category_name, 'unknown') = {cat_sql}
            ORDER BY r.order_id
            """
        ).fetchall()
        order_ids = [r[0] for r in order_rows]
        if not order_ids:
            return
        n_drop = max(1, round(len(order_ids) * pct / 100.0))
        to_drop = order_ids[:n_drop]
        drop_sql = ", ".join(_sql_literal(oid) for oid in to_drop)
        con.execute(f"DELETE FROM order_items WHERE order_id IN ({drop_sql})")
        con.execute(f"DELETE FROM orders WHERE order_id IN ({drop_sql})")
        return

    if kind == "seller_stop":
        seller_sql = _sql_literal(mutation["seller_id"])
        affected_rows = con.execute(
            f"""
            SELECT DISTINCT i.order_id
            FROM order_items i
            INNER JOIN order_revenue r ON i.order_id = r.order_id
            WHERE r.is_valid_revenue_order
              AND r.order_purchase_date BETWEEN DATE '{week_start}' AND DATE '{week_end}'
              AND i.seller_id = {seller_sql}
            """
        ).fetchall()
        affected_ids = [r[0] for r in affected_rows]
        if not affected_ids:
            return
        id_sql = ", ".join(_sql_literal(oid) for oid in affected_ids)
        con.execute(
            f"DELETE FROM order_items WHERE seller_id = {seller_sql} AND order_id IN ({id_sql})"
        )
        # Remove orders left with zero items so order counts stay clean.
        con.execute(
            f"""
            DELETE FROM orders
            WHERE order_id IN ({id_sql})
              AND order_id NOT IN (SELECT DISTINCT order_id FROM order_items)
            """
        )
        return

    if kind == "category_price_drop":
        cat_sql = _sql_literal(mutation["category"])
        pct = float(mutation["strength_pct"])
        factor = 1.0 - (pct / 100.0)
        con.execute(
            f"""
            UPDATE order_items
            SET price = ROUND(price * {factor:.6f}, 2)
            WHERE order_id IN (
                SELECT r.order_id
                FROM order_revenue r
                WHERE r.is_valid_revenue_order
                  AND r.order_purchase_date BETWEEN DATE '{week_start}' AND DATE '{week_end}'
            )
            AND product_id IN (
                SELECT p.product_id
                FROM products p
                LEFT JOIN product_category_name_translation t
                    ON p.product_category_name = t.product_category_name
                WHERE COALESCE(t.product_category_name_english, p.product_category_name, 'unknown') = {cat_sql}
            )
            """
        )
        return

    if kind == "basket_shrink":
        pct = float(mutation["strength_pct"])
        extra_rows = con.execute(
            f"""
            SELECT i.order_id, i.order_item_id
            FROM order_items i
            INNER JOIN order_revenue r ON i.order_id = r.order_id
            WHERE r.is_valid_revenue_order
              AND r.order_purchase_date BETWEEN DATE '{week_start}' AND DATE '{week_end}'
              AND i.order_item_id > 1
            ORDER BY i.order_id, i.order_item_id
            """
        ).fetchall()
        if not extra_rows:
            return
        n_drop = max(1, round(len(extra_rows) * pct / 100.0))
        to_drop = extra_rows[:n_drop]
        con.executemany(
            "DELETE FROM order_items WHERE order_id = ? AND order_item_id = ?",
            to_drop,
        )
        return

    if kind == "data_fault_missing_day":
        target_day = mutation["target_day"]
        order_rows = con.execute(
            f"""
            SELECT order_id
            FROM orders
            WHERE CAST(order_purchase_timestamp AS DATE) = DATE '{target_day}'
            """
        ).fetchall()
        if not order_rows:
            return
        id_sql = ", ".join(_sql_literal(r[0]) for r in order_rows)
        con.execute(f"DELETE FROM order_items WHERE order_id IN ({id_sql})")
        con.execute(f"DELETE FROM orders WHERE order_id IN ({id_sql})")
        return

    if kind == "data_fault_duplicate_rows":
        pct = float(mutation["strength_pct"])
        item_rows = con.execute(
            f"""
            SELECT i.order_id, i.order_item_id
            FROM order_items i
            INNER JOIN order_revenue r ON i.order_id = r.order_id
            WHERE r.is_valid_revenue_order
              AND r.order_purchase_date BETWEEN DATE '{week_start}' AND DATE '{week_end}'
            ORDER BY i.order_id, i.order_item_id
            """
        ).fetchall()
        if not item_rows:
            return
        n_dup = max(1, round(len(item_rows) * pct / 100.0))
        to_dup = item_rows[:n_dup]
        con.execute("CREATE TEMP TABLE _dup_keys (order_id VARCHAR, order_item_id INTEGER)")
        con.executemany("INSERT INTO _dup_keys VALUES (?, ?)", to_dup)
        con.execute(
            """
            INSERT INTO order_items
            SELECT i.*
            FROM order_items i
            INNER JOIN _dup_keys k
                ON i.order_id = k.order_id AND i.order_item_id = k.order_item_id
            """
        )
        con.execute("DROP TABLE _dup_keys")
        return

    raise ValueError(f"Unknown mutation kind: {kind}")


def materialize_case_db(
    recipe: dict,
    src_db_path: Path,
    out_dir: Path,
) -> Path:
    """Copy `src_db_path` to `<out_dir>/<case_id>.duckdb` and apply recipe mutations.

    The output filename uses only the opaque `case_id` with no hint about the answer.
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    case_id = recipe["case_id"]
    dest_path = out_dir / f"{case_id}.duckdb"
    shutil.copy2(src_db_path, dest_path)

    with duckdb.connect(str(dest_path)) as con:
        create_order_revenue_view(con)
        for mutation in recipe["mutations"]:
            apply_mutation(con, recipe["target_week"], mutation)
        create_order_revenue_view(con)

    return dest_path
