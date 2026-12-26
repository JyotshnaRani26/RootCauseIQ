"""Load all Olist CSV files from data/raw/ into a local DuckDB database."""

from pathlib import Path
import duckdb

PROJECT_ROOT = Path(__file__).resolve().parent.parent
RAW_DIR = PROJECT_ROOT / "data" / "raw"
DB_PATH = PROJECT_ROOT / "data" / "olist.duckdb"

# Map each raw CSV filename to its DuckDB table name.
CSV_TABLES = {
    "olist_customers_dataset.csv": "customers",
    "olist_geolocation_dataset.csv": "geolocation",
    "olist_orders_dataset.csv": "orders",
    "olist_order_items_dataset.csv": "order_items",
    "olist_order_payments_dataset.csv": "order_payments",
    "olist_order_reviews_dataset.csv": "order_reviews",
    "olist_products_dataset.csv": "products",
    "olist_sellers_dataset.csv": "sellers",
    "product_category_name_translation.csv": "product_category_name_translation",
}


def load_csvs_to_duckdb(raw_dir: Path = RAW_DIR, db_path: Path = DB_PATH) -> dict[str, int]:
    """Load every configured CSV into DuckDB and return table row counts."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    row_counts: dict[str, int] = {}

    with duckdb.connect(str(db_path)) as con:
        for filename, table_name in CSV_TABLES.items():
            csv_path = raw_dir / filename
            if not csv_path.exists():
                raise FileNotFoundError(f"Missing raw CSV file: {csv_path}")

            # Use forward slashes in SQL string literals for Windows compatibility.
            csv_sql_path = csv_path.as_posix().replace("'", "''")
            con.execute(
                f"CREATE OR REPLACE TABLE {table_name} AS "
                f"SELECT * FROM read_csv_auto('{csv_sql_path}', header=true)"
            )
            count = con.execute(f"SELECT COUNT(*) FROM {table_name}").fetchone()[0]
            row_counts[table_name] = count

    return row_counts


def main() -> None:
    counts = load_csvs_to_duckdb()
    print(f"Loaded {len(counts)} tables into {DB_PATH}")
    for table_name, count in counts.items():
        print(f"  {table_name}: {count:,} rows")


if __name__ == "__main__":
    main()
