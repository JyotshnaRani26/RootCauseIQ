"""Audit Olist DuckDB tables and plot weekly order counts."""

from pathlib import Path
import duckdb
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import pandas as pd

from src.load_data import DB_PATH

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DOCS_DIR = PROJECT_ROOT / "docs"
WEEKLY_PLOT_PATH = DOCS_DIR / "weekly_orders.png"
WEEKLY_CSV_PATH = DOCS_DIR / "weekly_orders.csv"

# Real business keys per table for duplicate checks.
# geolocation has no natural unique row key; zip code prefix is its lookup key.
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


def build_weekly_orders_df(con: duckdb.DuckDBPyConnection) -> pd.DataFrame:
    """Return a complete weekly order count series including zero-order and partial weeks."""
    query = """
    WITH bounds AS (
        SELECT
            MIN(order_purchase_timestamp) AS min_ts,
            MAX(order_purchase_timestamp) AS max_ts,
            DATE_TRUNC('week', MIN(order_purchase_timestamp))::DATE AS first_week,
            DATE_TRUNC('week', MAX(order_purchase_timestamp))::DATE AS last_week
        FROM orders
        WHERE order_purchase_timestamp IS NOT NULL
    ),
    spine AS (
        SELECT
            gs.week_start::DATE AS week_start,
            (gs.week_start::DATE + INTERVAL 6 DAY)::DATE AS week_end,
            bounds.min_ts,
            bounds.max_ts
        FROM bounds,
        GENERATE_SERIES(bounds.first_week, bounds.last_week, INTERVAL 7 DAY) AS gs(week_start)
    ),
    counts AS (
        SELECT
            DATE_TRUNC('week', order_purchase_timestamp)::DATE AS week_start,
            COUNT(*) AS order_count,
            COUNT(*) FILTER (WHERE order_status = 'delivered') AS delivered_count
        FROM orders
        WHERE order_purchase_timestamp IS NOT NULL
        GROUP BY 1
    )
    SELECT
        s.week_start,
        s.week_end,
        COALESCE(c.order_count, 0) AS order_count,
        COALESCE(c.delivered_count, 0) AS delivered_count,
        (s.week_start < CAST(s.min_ts AS DATE) OR s.week_end > CAST(s.max_ts AS DATE)) AS is_partial_week
    FROM spine s
    LEFT JOIN counts c USING (week_start)
    ORDER BY s.week_start
    """
    df = con.execute(query).df()
    df["week_start"] = pd.to_datetime(df["week_start"])
    df["week_end"] = pd.to_datetime(df["week_end"])
    return df


def plot_weekly_orders(weekly_df: pd.DataFrame, output_path: Path = WEEKLY_PLOT_PATH) -> None:
    """Save a line/bar chart of weekly order counts with partial weeks flagged."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    fig, ax = plt.subplots(figsize=(13, 5.5))

    full_df = weekly_df[~weekly_df["is_partial_week"]]
    partial_df = weekly_df[weekly_df["is_partial_week"]]
    zero_df = weekly_df[weekly_df["order_count"] == 0]

    ax.plot(
        weekly_df["week_start"],
        weekly_df["order_count"],
        color="#2c6eb2",
        linewidth=1.6,
        label="Weekly orders (all weeks incl. zero-order)",
        zorder=2,
    )
    ax.scatter(
        full_df["week_start"],
        full_df["order_count"],
        color="#2c6eb2",
        s=18,
        zorder=3,
    )
    if not partial_df.empty:
        ax.scatter(
            partial_df["week_start"],
            partial_df["order_count"],
            color="#d95f02",
            marker="x",
            s=70,
            linewidths=2,
            label="Partial week",
            zorder=4,
        )
    if not zero_df.empty:
        ax.scatter(
            zero_df["week_start"],
            zero_df["order_count"],
            color="#c0392b",
            marker="o",
            s=28,
            facecolors="none",
            linewidths=1.2,
            label="Zero-order week",
            zorder=4,
        )

    ax.set_title("Olist Weekly Orders (by Purchase Timestamp, Monday-Start Weeks)")
    ax.set_xlabel("Week Start Date")
    ax.set_ylabel("Number of Orders")
    ax.grid(axis="y", linestyle="--", alpha=0.4)
    ax.legend(loc="upper left")
    fig.tight_layout()
    fig.savefig(output_path, dpi=150)
    plt.close(fig)


def run_audit(db_path: Path = DB_PATH) -> None:
    with duckdb.connect(str(db_path), read_only=True) as con:
        print("=== TABLE SUMMARY ===")
        for table, keys in TABLE_KEYS.items():
            total_rows = con.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            key_list = ", ".join(keys)
            distinct_keys = con.execute(
                f"SELECT COUNT(*) FROM (SELECT DISTINCT {key_list} FROM {table})"
            ).fetchone()[0]
            dup_key_excess = total_rows - distinct_keys
            dup_key_groups = con.execute(
                f"SELECT COUNT(*) FROM ("
                f"  SELECT {key_list} FROM {table} GROUP BY {key_list} HAVING COUNT(*) > 1"
                f")"
            ).fetchone()[0]
            distinct_rows = con.execute(
                f"SELECT COUNT(*) FROM (SELECT DISTINCT * FROM {table})"
            ).fetchone()[0]
            exact_dup_rows = total_rows - distinct_rows

            print(f"\nTable: {table}")
            print(f"  rows: {total_rows:,}")
            print(f"  key: ({key_list})")
            print(f"  distinct keys: {distinct_keys:,} | duplicate key excess rows: {dup_key_excess:,} (in {dup_key_groups:,} key groups)")
            print(f"  exact full-row duplicates: {exact_dup_rows:,}")

            # Column nulls
            cols = con.execute(f"DESCRIBE {table}").fetchall()
            null_parts = []
            for col_name, col_type, *_ in cols:
                n_null = con.execute(
                    f"SELECT COUNT(*) FROM {table} WHERE \"{col_name}\" IS NULL"
                ).fetchone()[0]
                if n_null > 0:
                    null_parts.append(f"{col_name}={n_null:,}")
            print(f"  missing (NULL): {', '.join(null_parts) if null_parts else 'none'}")

        print("\n=== SPECIAL KEY CHECKS ===")
        # Review ID alone vs (review_id, order_id)
        rev_dup_id = con.execute(
            "SELECT COUNT(*) - COUNT(DISTINCT review_id) FROM order_reviews"
        ).fetchone()[0]
        print(f"order_reviews duplicate review_id alone: {rev_dup_id:,}")
        cust_unique = con.execute(
            "SELECT COUNT(DISTINCT customer_unique_id) FROM customers"
        ).fetchone()[0]
        print(f"customers distinct customer_unique_id: {cust_unique:,}")
        geo_zip_distinct = con.execute(
            "SELECT COUNT(DISTINCT geolocation_zip_code_prefix) FROM geolocation"
        ).fetchone()[0]
        geo_rows = con.execute("SELECT COUNT(*) FROM geolocation").fetchone()[0]
        print(f"geolocation distinct zip_code_prefix: {geo_zip_distinct:,} (total rows: {geo_rows:,})")

        # Orders without items / payments / reviews
        print("\n=== ORDERS COVERAGE ===")
        for label, sql in [
            ("orders total", "SELECT COUNT(*) FROM orders"),
            ("orders without order_items", "SELECT COUNT(*) FROM orders o WHERE NOT EXISTS (SELECT 1 FROM order_items i WHERE i.order_id = o.order_id)"),
            ("orders without order_payments", "SELECT COUNT(*) FROM orders o WHERE NOT EXISTS (SELECT 1 FROM order_payments p WHERE p.order_id = o.order_id)"),
            ("orders without order_reviews", "SELECT COUNT(*) FROM orders o WHERE NOT EXISTS (SELECT 1 FROM order_reviews r WHERE r.order_id = o.order_id)"),
            ("orders with >1 item row", "SELECT COUNT(*) FROM (SELECT order_id FROM order_items GROUP BY order_id HAVING COUNT(*) > 1)"),
            ("orders with >1 payment row", "SELECT COUNT(*) FROM (SELECT order_id FROM order_payments GROUP BY order_id HAVING COUNT(*) > 1)"),
            ("orders with >1 review row", "SELECT COUNT(*) FROM (SELECT order_id FROM order_reviews GROUP BY order_id HAVING COUNT(*) > 1)"),
        ]:
            val = con.execute(sql).fetchone()[0]
            print(f"  {label}: {val:,}")

        # Missing translations
        untranslated = con.execute("""
            SELECT COUNT(DISTINCT p.product_category_name), COUNT(*)
            FROM products p
            LEFT JOIN product_category_name_translation t
              ON p.product_category_name = t.product_category_name
            WHERE p.product_category_name IS NOT NULL
              AND t.product_category_name IS NULL
        """).fetchone()
        print(f"  products with untranslated non-null category: {untranslated[0]} categories, {untranslated[1]} products")

        print("\n=== ORDER STATUS ===")
        for status, cnt in con.execute(
            "SELECT order_status, COUNT(*) FROM orders GROUP BY 1 ORDER BY 2 DESC"
        ).fetchall():
            print(f"  {status}: {cnt:,}")

        print("\n=== ORDER DATE BOUNDS ===")
        min_ts, max_ts = con.execute(
            "SELECT MIN(order_purchase_timestamp), MAX(order_purchase_timestamp) FROM orders"
        ).fetchone()
        print(f"  min order_purchase_timestamp: {min_ts}")
        print(f"  max order_purchase_timestamp: {max_ts}")

        print("\n=== DOUBLE-COUNTING REVENUE EXAMPLES ===")
        correct_items = con.execute("""
            SELECT COUNT(*), ROUND(SUM(price), 2), ROUND(SUM(freight_value), 2), ROUND(SUM(price + freight_value), 2)
            FROM order_items
        """).fetchone()
        print(f"  CORRECT order_items: {correct_items[0]:,} rows | price={correct_items[1]:,.2f} | freight={correct_items[2]:,.2f} | total(price+freight)={correct_items[3]:,.2f}")

        correct_payments = con.execute("""
            SELECT COUNT(*), ROUND(SUM(payment_value), 2)
            FROM order_payments
        """).fetchone()
        print(f"  CORRECT order_payments: {correct_payments[0]:,} rows | payment_value={correct_payments[1]:,.2f}")

        wrong_items_pay = con.execute("""
            SELECT COUNT(*), ROUND(SUM(i.price), 2), ROUND(SUM(i.price + i.freight_value), 2), ROUND(SUM(p.payment_value), 2)
            FROM order_items i
            JOIN order_payments p ON i.order_id = p.order_id
        """).fetchone()
        print(f"  WRONG (order_items JOIN order_payments on order_id): {wrong_items_pay[0]:,} rows | price={wrong_items_pay[1]:,.2f} | price+freight={wrong_items_pay[2]:,.2f} | payment_value={wrong_items_pay[3]:,.2f}")
        print(f"    item price inflation: +{wrong_items_pay[1] - correct_items[1]:,.2f} ({(wrong_items_pay[1] / correct_items[1] - 1) * 100:.2f}%)")
        print(f"    payment_value inflation: +{wrong_items_pay[3] - correct_payments[1]:,.2f} ({(wrong_items_pay[3] / correct_payments[1] - 1) * 100:.2f}%)")

        wrong_items_rev = con.execute("""
            SELECT COUNT(*), ROUND(SUM(i.price), 2)
            FROM order_items i
            LEFT JOIN order_reviews r ON i.order_id = r.order_id
        """).fetchone()
        print(f"  WRONG (order_items LEFT JOIN order_reviews on order_id): {wrong_items_rev[0]:,} rows | price={wrong_items_rev[1]:,.2f}")
        print(f"    item price inflation: +{wrong_items_rev[1] - correct_items[1]:,.2f} ({(wrong_items_rev[1] / correct_items[1] - 1) * 100:.2f}%)")

        # Single concrete order example for intuition
        ex = con.execute("""
            SELECT i.order_id, COUNT(DISTINCT i.order_item_id) AS n_items, COUNT(DISTINCT p.payment_sequential) AS n_pays
            FROM order_items i
            JOIN order_payments p ON i.order_id = p.order_id
            GROUP BY i.order_id
            HAVING COUNT(DISTINCT i.order_item_id) >= 3 AND COUNT(DISTINCT p.payment_sequential) >= 3
            ORDER BY COUNT(DISTINCT i.order_item_id) * COUNT(DISTINCT p.payment_sequential) DESC
            LIMIT 1
        """).fetchone()
        if ex:
            oid = ex[0]
            true_p = con.execute("SELECT ROUND(SUM(price), 2) FROM order_items WHERE order_id = ?", [oid]).fetchone()[0]
            true_pay = con.execute("SELECT ROUND(SUM(payment_value), 2) FROM order_payments WHERE order_id = ?", [oid]).fetchone()[0]
            joined = con.execute("""
                SELECT COUNT(*), ROUND(SUM(i.price), 2), ROUND(SUM(p.payment_value), 2)
                FROM order_items i
                JOIN order_payments p ON i.order_id = p.order_id
                WHERE i.order_id = ?
            """, [oid]).fetchone()
            print(f"  SINGLE ORDER EXAMPLE ({oid}): {ex[1]} items x {ex[2]} payments -> {joined[0]} joined rows")
            print(f"    true item price={true_p:,.2f} vs joined={joined[1]:,.2f} | true payment_value={true_pay:,.2f} vs joined={joined[2]:,.2f}")

        print("\n=== WEEKLY ORDERS ===")
        weekly_df = build_weekly_orders_df(con)
        DOCS_DIR.mkdir(parents=True, exist_ok=True)
        weekly_df.to_csv(WEEKLY_CSV_PATH, index=False)
        plot_weekly_orders(weekly_df)

        print(f"  total weeks in spine: {len(weekly_df)}")
        print(f"  zero-order weeks: {(weekly_df['order_count'] == 0).sum()}")
        print(f"  partial weeks: {weekly_df['is_partial_week'].sum()}")
        print("\n  First 20 weeks:")
        for _, row in weekly_df.head(20).iterrows():
            flags = []
            if row["is_partial_week"]:
                flags.append("PARTIAL")
            if row["order_count"] == 0:
                flags.append("ZERO")
            flag_str = f" [{' '.join(flags)}]" if flags else ""
            print(f"    {row['week_start'].date()} .. {row['week_end'].date()}: {row['order_count']:>5,} orders ({row['delivered_count']:>5,} delivered){flag_str}")
        print("\n  Last 10 weeks:")
        for _, row in weekly_df.tail(10).iterrows():
            flags = []
            if row["is_partial_week"]:
                flags.append("PARTIAL")
            if row["order_count"] == 0:
                flags.append("ZERO")
            flag_str = f" [{' '.join(flags)}]" if flags else ""
            print(f"    {row['week_start'].date()} .. {row['week_end'].date()}: {row['order_count']:>5,} orders ({row['delivered_count']:>5,} delivered){flag_str}")
        print(f"\nSaved plot to {WEEKLY_PLOT_PATH}")
        print(f"Saved weekly CSV to {WEEKLY_CSV_PATH}")


if __name__ == "__main__":
    run_audit()
