"""Build a compact, committed DuckDB database for the Streamlit app.

Copies only the 7 tables needed for revenue root-cause analysis from
`data/olist.duckdb` (or `data/raw/` CSVs), omitting `geolocation` and
`order_reviews` (no review text) so the resulting file stays well under 50 MB.
"""

from pathlib import Path
import duckdb

from src.load_data import CSV_TABLES, DB_PATH, PROJECT_ROOT, RAW_DIR
from src.revenue import create_order_revenue_view

APP_DB_PATH = PROJECT_ROOT / "data" / "app_olist.duckdb"
MAX_APP_DB_BYTES = 50 * 1024 * 1024

APP_TABLES = (
    "customers",
    "orders",
    "order_items",
    "order_payments",
    "products",
    "sellers",
    "product_category_name_translation",
)


def build_app_db(
    src_db_path: Path = DB_PATH,
    raw_dir: Path = RAW_DIR,
    dest_db_path: Path = APP_DB_PATH,
) -> dict[str, int]:
    """Create `dest_db_path` containing only `APP_TABLES` and `order_revenue` view."""
    dest_db_path.parent.mkdir(parents=True, exist_ok=True)
    if dest_db_path.exists():
        dest_db_path.unlink()

    wal_path = Path(f"{dest_db_path}.wal")
    if wal_path.exists():
        wal_path.unlink()

    row_counts: dict[str, int] = {}
    with duckdb.connect(str(dest_db_path)) as con:
        if src_db_path.exists():
            src_sql = src_db_path.as_posix().replace("'", "''")
            con.execute(f"ATTACH '{src_sql}' AS src_db (READ_ONLY)")
            for table_name in APP_TABLES:
                con.execute(
                    f"CREATE TABLE {table_name} AS SELECT * FROM src_db.{table_name}"
                )
                row_counts[table_name] = int(
                    con.execute(f"SELECT COUNT(*) FROM {table_name}").fetchone()[0]
                )
            con.execute("DETACH src_db")
        else:
            table_to_csv = {v: k for k, v in CSV_TABLES.items()}
            for table_name in APP_TABLES:
                csv_path = raw_dir / table_to_csv[table_name]
                if not csv_path.exists():
                    raise FileNotFoundError(
                        f"Neither {src_db_path} nor {csv_path} exists."
                    )
                csv_sql = csv_path.as_posix().replace("'", "''")
                con.execute(
                    f"CREATE TABLE {table_name} AS "
                    f"SELECT * FROM read_csv_auto('{csv_sql}', header=true)"
                )
                row_counts[table_name] = int(
                    con.execute(f"SELECT COUNT(*) FROM {table_name}").fetchone()[0]
                )

        create_order_revenue_view(con)
        con.execute("CHECKPOINT")

    size_bytes = dest_db_path.stat().st_size
    if size_bytes >= MAX_APP_DB_BYTES:
        raise RuntimeError(
            f"App database {dest_db_path} is {size_bytes / (1024 * 1024):.2f} MB, "
            f"which exceeds the 50 MB limit."
        )
    return row_counts


def main() -> None:
    counts = build_app_db()
    size_mb = APP_DB_PATH.stat().st_size / (1024 * 1024)
    print(f"Built {APP_DB_PATH} ({size_mb:.2f} MB)")
    for table_name, count in counts.items():
        print(f"  {table_name}: {count:,} rows")


if __name__ == "__main__":
    main()
