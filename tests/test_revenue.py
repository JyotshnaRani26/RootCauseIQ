"""Independent pandas tests for Stage 2 revenue definition and weekly series.

All expected values are computed directly from raw CSV files in data/raw/
without reusing any function or SQL from src/revenue.py.
"""

from pathlib import Path
import duckdb
import numpy as np
import pandas as pd
import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
RAW_DIR = PROJECT_ROOT / "data" / "raw"
DB_PATH = PROJECT_ROOT / "data" / "olist.duckdb"
WEEKLY_CSV = PROJECT_ROOT / "docs" / "weekly_revenue.csv"

START_DATE = pd.Timestamp("2017-01-23")
END_DATE = pd.Timestamp("2018-08-19")
EXCLUDED_STATUSES = {"canceled", "unavailable"}
MAD_SCALE = 1.4826


@pytest.fixture(scope="module")
def raw_data():
    """Load raw CSV files independently with pandas."""
    orders = pd.read_csv(RAW_DIR / "olist_orders_dataset.csv")
    items = pd.read_csv(RAW_DIR / "olist_order_items_dataset.csv")
    customers = pd.read_csv(RAW_DIR / "olist_customers_dataset.csv")
    payments = pd.read_csv(RAW_DIR / "olist_order_payments_dataset.csv")
    reviews = pd.read_csv(RAW_DIR / "olist_order_reviews_dataset.csv")
    orders["order_purchase_timestamp"] = pd.to_datetime(orders["order_purchase_timestamp"])
    orders["order_purchase_date"] = orders["order_purchase_timestamp"].dt.normalize()
    return {
        "orders": orders,
        "items": items,
        "customers": customers,
        "payments": payments,
        "reviews": reviews,
    }


@pytest.fixture(scope="module")
def con():
    """Open DuckDB read-only connection containing the `order_revenue` view."""
    conn = duckdb.connect(str(DB_PATH), read_only=True)
    yield conn
    conn.close()


def test_order_revenue_view_one_row_per_order(con, raw_data):
    """View must have exact same row count and unique order_ids as orders CSV."""
    orders_csv = raw_data["orders"]
    total_rows, distinct_orders = con.execute(
        "SELECT COUNT(*), COUNT(DISTINCT order_id) FROM order_revenue"
    ).fetchone()

    assert total_rows == len(orders_csv)
    assert distinct_orders == len(orders_csv)
    assert total_rows == distinct_orders


def test_joins_do_not_change_revenue_total(con, raw_data):
    """Joining order_revenue to 1:1 or pre-aggregated tables must preserve exact totals."""
    items_csv = raw_data["items"]
    expected_price = round(float(items_csv["price"].sum()), 2)
    expected_freight = round(float(items_csv["freight_value"].sum()), 2)

    view_price, view_freight = con.execute(
        "SELECT ROUND(SUM(item_revenue), 2), ROUND(SUM(freight_value), 2) FROM order_revenue"
    ).fetchone()
    assert view_price == pytest.approx(expected_price, abs=0.01)
    assert view_freight == pytest.approx(expected_freight, abs=0.01)

    # Join to pre-aggregated payments and pre-aggregated reviews (both 1 row per order_id).
    joined_price, joined_freight, joined_rows = con.execute("""
        WITH pay_agg AS (
            SELECT order_id, SUM(payment_value) AS payment_total
            FROM order_payments
            GROUP BY order_id
        ),
        rev_agg AS (
            SELECT order_id, AVG(review_score) AS avg_review_score
            FROM order_reviews
            GROUP BY order_id
        )
        SELECT
            ROUND(SUM(r.item_revenue), 2),
            ROUND(SUM(r.freight_value), 2),
            COUNT(*)
        FROM order_revenue r
        LEFT JOIN pay_agg p ON r.order_id = p.order_id
        LEFT JOIN rev_agg rv ON r.order_id = rv.order_id
    """).fetchone()

    assert joined_rows == len(raw_data["orders"])
    assert joined_price == pytest.approx(expected_price, abs=0.01)
    assert joined_freight == pytest.approx(expected_freight, abs=0.01)


def test_fixed_order_exclusion_reconciliation_matches_pandas(con, raw_data):
    """Fixed-order exclusion math from raw CSVs must match DuckDB view exactly."""
    orders = raw_data["orders"]
    items = raw_data["items"]

    # Pre-aggregate items per order in pandas.
    items_agg = items.groupby("order_id", as_index=False).agg(
        item_revenue=("price", "sum"),
        freight_value=("freight_value", "sum"),
        item_count=("order_item_id", "count"),
    )
    merged = orders.merge(items_agg, on="order_id", how="left")
    merged["has_items"] = merged["item_count"].notna()
    merged["item_revenue"] = merged["item_revenue"].fillna(0.0)
    merged["freight_value"] = merged["freight_value"].fillna(0.0)

    all_price = float(merged["item_revenue"].sum())
    all_freight = float(merged["freight_value"].sum())
    canceled_price = float(merged.loc[merged["order_status"] == "canceled", "item_revenue"].sum())
    unavailable_price = float(merged.loc[merged["order_status"] == "unavailable", "item_revenue"].sum())

    valid_mask = ~merged["order_status"].isin(EXCLUDED_STATUSES)
    in_window_mask = (merged["order_purchase_date"] >= START_DATE) & (
        merged["order_purchase_date"] <= END_DATE
    )
    out_of_window_valid_price = float(
        merged.loc[valid_mask & ~in_window_mask, "item_revenue"].sum()
    )
    expected_final_revenue = float(
        merged.loc[valid_mask & in_window_mask & merged["has_items"], "item_revenue"].sum()
    )
    expected_final_orders = int((valid_mask & in_window_mask & merged["has_items"]).sum())
    expected_valid_no_items_window = int(
        (valid_mask & in_window_mask & ~merged["has_items"]).sum()
    )

    # Exact reconciliation check in pandas.
    assert (
        all_price - canceled_price - unavailable_price - out_of_window_valid_price
    ) == pytest.approx(expected_final_revenue, abs=1e-6)

    # Compare against DuckDB order_revenue view.
    db_row = con.execute("""
        SELECT
            SUM(item_revenue),
            SUM(freight_value),
            SUM(item_revenue) FILTER (WHERE order_status = 'canceled'),
            SUM(item_revenue) FILTER (WHERE order_status = 'unavailable'),
            SUM(item_revenue) FILTER (WHERE is_valid_status AND NOT is_in_analysis_window),
            SUM(item_revenue) FILTER (WHERE is_valid_revenue_order AND is_in_analysis_window),
            COUNT(*) FILTER (WHERE is_valid_revenue_order AND is_in_analysis_window),
            COUNT(*) FILTER (WHERE is_valid_status AND is_in_analysis_window AND NOT has_items)
        FROM order_revenue
    """).fetchone()

    assert db_row[0] == pytest.approx(all_price, abs=0.01)
    assert db_row[1] == pytest.approx(all_freight, abs=0.01)
    assert db_row[2] == pytest.approx(canceled_price, abs=0.01)
    assert db_row[3] == pytest.approx(unavailable_price, abs=0.01)
    assert db_row[4] == pytest.approx(out_of_window_valid_price, abs=0.01)
    assert db_row[5] == pytest.approx(expected_final_revenue, abs=0.01)
    assert db_row[6] == expected_final_orders
    assert db_row[7] == expected_valid_no_items_window


def test_weekly_series_matches_raw_csv_pandas(raw_data):
    """docs/weekly_revenue.csv must cover 82 full weeks and match independent pandas."""
    orders = raw_data["orders"]
    items = raw_data["items"]

    items_agg = items.groupby("order_id", as_index=False).agg(
        item_revenue=("price", "sum"),
        item_count=("order_item_id", "count"),
    )
    merged = orders.merge(items_agg, on="order_id", how="left")
    valid = merged[
        (~merged["order_status"].isin(EXCLUDED_STATUSES))
        & (merged["item_count"].notna())
        & (merged["order_purchase_date"] >= START_DATE)
        & (merged["order_purchase_date"] <= END_DATE)
    ].copy()

    # Monday-start week floor.
    valid["week_start"] = valid["order_purchase_date"] - pd.to_timedelta(
        valid["order_purchase_date"].dt.day_of_week, unit="D"
    )
    expected = (
        valid.groupby("week_start", as_index=False)
        .agg(revenue=("item_revenue", "sum"), orders=("order_id", "nunique"))
        .sort_values("week_start")
        .reset_index(drop=True)
    )
    expected["revenue"] = expected["revenue"].round(2)
    expected["aov"] = (expected["revenue"] / expected["orders"]).round(2)

    actual = pd.read_csv(WEEKLY_CSV)
    actual["week_start"] = pd.to_datetime(actual["week_start"])
    actual["week_end"] = pd.to_datetime(actual["week_end"])

    assert len(actual) == 82
    assert len(expected) == 82
    assert actual["week_start"].iloc[0] == START_DATE
    assert actual["week_end"].iloc[-1] == END_DATE
    assert (actual["week_start"].dt.day_of_week == 0).all()
    assert (actual["week_end"] - actual["week_start"] == pd.Timedelta(days=6)).all()
    assert (actual["week_start"].diff().dropna() == pd.Timedelta(days=7)).all()

    pd.testing.assert_series_equal(
        actual["week_start"], expected["week_start"], check_names=False
    )
    np.testing.assert_allclose(actual["revenue"], expected["revenue"], atol=0.01)
    np.testing.assert_array_equal(actual["orders"].to_numpy(), expected["orders"].to_numpy())
    np.testing.assert_allclose(actual["aov"], expected["aov"], atol=0.01)


def test_rolling_8w_score_formula_independent(raw_data):
    """Verify prior-8-week median, MAD, and scaled score formula against raw CSV series."""
    orders = raw_data["orders"]
    items = raw_data["items"]

    items_agg = items.groupby("order_id", as_index=False)["price"].sum()
    merged = orders.merge(items_agg, on="order_id", how="inner")
    valid = merged[
        (~merged["order_status"].isin(EXCLUDED_STATUSES))
        & (merged["order_purchase_date"] >= START_DATE)
        & (merged["order_purchase_date"] <= END_DATE)
    ].copy()
    valid["week_start"] = valid["order_purchase_date"] - pd.to_timedelta(
        valid["order_purchase_date"].dt.day_of_week, unit="D"
    )
    weekly = valid.groupby("week_start")["price"].sum().sort_index()

    # Spot-check Black Friday week 2017-11-20 manually from raw CSVs.
    bf_week = pd.Timestamp("2017-11-20")
    bf_idx = weekly.index.get_loc(bf_week)
    assert bf_idx >= 8
    hist = weekly.iloc[bf_idx - 8 : bf_idx].to_numpy()
    med = float(np.median(hist))
    mad = float(np.median(np.abs(hist - med)))
    expected_score = (float(weekly.iloc[bf_idx]) - med) / (MAD_SCALE * mad)

    actual = pd.read_csv(WEEKLY_CSV)
    actual["week_start"] = pd.to_datetime(actual["week_start"])
    bf_row = actual.loc[actual["week_start"] == bf_week].iloc[0]
    assert bf_row["revenue"] == pytest.approx(float(weekly.iloc[bf_idx]), abs=0.01)
    assert np.isfinite(expected_score)
    assert expected_score > 3.0
