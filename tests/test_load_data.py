"""Tests for loading Olist CSV files into DuckDB."""

import duckdb
import pandas as pd
import pytest

from src.load_data import CSV_TABLES, DB_PATH, RAW_DIR


def test_duckdb_file_exists() -> None:
    assert DB_PATH.exists(), f"DuckDB file not found at {DB_PATH}. Run src/load_data.py first."


def test_all_tables_exist() -> None:
    with duckdb.connect(str(DB_PATH), read_only=True) as con:
        existing_tables = {
            row[0] for row in con.execute("SHOW TABLES").fetchall()
        }
    expected_tables = set(CSV_TABLES.values())
    assert expected_tables.issubset(existing_tables)


@pytest.mark.parametrize("filename,table_name", CSV_TABLES.items())
def test_table_row_count_matches_pandas(filename: str, table_name: str) -> None:
    csv_path = RAW_DIR / filename
    expected_df = pd.read_csv(csv_path, dtype=str, keep_default_na=False)
    expected_count = len(expected_df)

    with duckdb.connect(str(DB_PATH), read_only=True) as con:
        actual_count = con.execute(f"SELECT COUNT(*) FROM {table_name}").fetchone()[0]

    assert actual_count == expected_count, (
        f"{table_name}: DuckDB has {actual_count} rows, pandas read {expected_count} rows."
    )
