"""Tests for double-counting totals and weekly order series against pandas."""

import duckdb
import pandas as pd
import pytest

from src.audit_data import build_weekly_orders_df
from src.load_data import DB_PATH, RAW_DIR


def _load_raw_csv(filename: str) -> pd.DataFrame:
    return pd.read_csv(RAW_DIR / filename)


def test_order_items_and_payments_totals_match_pandas() -> None:
    items_pd = _load_raw_csv("olist_order_items_dataset.csv")
    payments_pd = _load_raw_csv("olist_order_payments_dataset.csv")

    exp_items_rows = len(items_pd)
    exp_price = round(float(items_pd["price"].sum()), 2)
    exp_freight = round(float(items_pd["freight_value"].sum()), 2)
    exp_total = round(float((items_pd["price"] + items_pd["freight_value"]).sum()), 2)

    exp_pay_rows = len(payments_pd)
    exp_pay_value = round(float(payments_pd["payment_value"].sum()), 2)

    with duckdb.connect(str(DB_PATH), read_only=True) as con:
        act_items = con.execute(
            """
            SELECT
                COUNT(*),
                ROUND(SUM(price), 2),
                ROUND(SUM(freight_value), 2),
                ROUND(SUM(price + freight_value), 2)
            FROM order_items
            """
        ).fetchone()
        act_pay = con.execute(
            """
            SELECT
                COUNT(*),
                ROUND(SUM(payment_value), 2)
            FROM order_payments
            """
        ).fetchone()

    assert act_items[0] == exp_items_rows
    assert act_items[1] == pytest.approx(exp_price, abs=0.01)
    assert act_items[2] == pytest.approx(exp_freight, abs=0.01)
    assert act_items[3] == pytest.approx(exp_total, abs=0.01)

    assert act_pay[0] == exp_pay_rows
    assert act_pay[1] == pytest.approx(exp_pay_value, abs=0.01)


def test_items_join_payments_double_counting_matches_pandas() -> None:
    items_pd = _load_raw_csv("olist_order_items_dataset.csv")
    payments_pd = _load_raw_csv("olist_order_payments_dataset.csv")

    joined_pd = items_pd.merge(payments_pd, on="order_id", how="inner")
    exp_rows = len(joined_pd)
    exp_price = round(float(joined_pd["price"].sum()), 2)
    exp_price_plus_freight = round(
        float((joined_pd["price"] + joined_pd["freight_value"]).sum()), 2
    )
    exp_payment_value = round(float(joined_pd["payment_value"].sum()), 2)

    true_price = float(items_pd["price"].sum())
    true_payment_value = float(payments_pd["payment_value"].sum())

    with duckdb.connect(str(DB_PATH), read_only=True) as con:
        act_joined = con.execute(
            """
            SELECT
                COUNT(*),
                ROUND(SUM(i.price), 2),
                ROUND(SUM(i.price + i.freight_value), 2),
                ROUND(SUM(p.payment_value), 2)
            FROM order_items i
            JOIN order_payments p ON i.order_id = p.order_id
            """
        ).fetchone()

    assert act_joined[0] == exp_rows
    assert act_joined[1] == pytest.approx(exp_price, abs=0.01)
    assert act_joined[2] == pytest.approx(exp_price_plus_freight, abs=0.01)
    assert act_joined[3] == pytest.approx(exp_payment_value, abs=0.01)
    assert act_joined[1] > true_price
    assert act_joined[3] > true_payment_value


def test_items_left_join_reviews_double_counting_matches_pandas() -> None:
    items_pd = _load_raw_csv("olist_order_items_dataset.csv")
    reviews_pd = _load_raw_csv("olist_order_reviews_dataset.csv")

    joined_pd = items_pd.merge(reviews_pd, on="order_id", how="left")
    exp_rows = len(joined_pd)
    exp_price = round(float(joined_pd["price"].sum()), 2)
    true_price = float(items_pd["price"].sum())

    with duckdb.connect(str(DB_PATH), read_only=True) as con:
        act_joined = con.execute(
            """
            SELECT
                COUNT(*),
                ROUND(SUM(i.price), 2)
            FROM order_items i
            LEFT JOIN order_reviews r ON i.order_id = r.order_id
            """
        ).fetchone()

    assert act_joined[0] == exp_rows
    assert act_joined[1] == pytest.approx(exp_price, abs=0.01)
    assert act_joined[1] > true_price


def test_single_order_double_counting_example_matches_pandas() -> None:
    oid = "895ab968e7bb0d5659d16cd74cd1650c"
    items_pd = _load_raw_csv("olist_order_items_dataset.csv")
    payments_pd = _load_raw_csv("olist_order_payments_dataset.csv")

    order_items_pd = items_pd[items_pd["order_id"] == oid]
    order_pays_pd = payments_pd[payments_pd["order_id"] == oid]
    joined_pd = order_items_pd.merge(order_pays_pd, on="order_id", how="inner")

    exp_true_price = round(float(order_items_pd["price"].sum()), 2)
    exp_true_pay = round(float(order_pays_pd["payment_value"].sum()), 2)
    exp_joined_rows = len(order_items_pd) * len(order_pays_pd)
    exp_joined_price = round(float(joined_pd["price"].sum()), 2)
    exp_joined_pay = round(float(joined_pd["payment_value"].sum()), 2)

    with duckdb.connect(str(DB_PATH), read_only=True) as con:
        act_true_price = con.execute(
            "SELECT ROUND(SUM(price), 2) FROM order_items WHERE order_id = ?", [oid]
        ).fetchone()[0]
        act_true_pay = con.execute(
            "SELECT ROUND(SUM(payment_value), 2) FROM order_payments WHERE order_id = ?",
            [oid],
        ).fetchone()[0]
        act_joined = con.execute(
            """
            SELECT COUNT(*), ROUND(SUM(i.price), 2), ROUND(SUM(p.payment_value), 2)
            FROM order_items i
            JOIN order_payments p ON i.order_id = p.order_id
            WHERE i.order_id = ?
            """,
            [oid],
        ).fetchone()

    assert act_true_price == pytest.approx(exp_true_price, abs=0.01)
    assert act_true_pay == pytest.approx(exp_true_pay, abs=0.01)
    assert act_joined[0] == exp_joined_rows
    assert act_joined[1] == pytest.approx(exp_joined_price, abs=0.01)
    assert act_joined[2] == pytest.approx(exp_joined_pay, abs=0.01)


def test_weekly_orders_series_matches_pandas() -> None:
    orders_pd = _load_raw_csv("olist_orders_dataset.csv")
    ts = pd.to_datetime(orders_pd["order_purchase_timestamp"])
    valid_mask = ts.notna()
    orders_pd = orders_pd.loc[valid_mask].copy()
    orders_pd["purchase_ts"] = ts.loc[valid_mask]

    min_ts = orders_pd["purchase_ts"].min()
    max_ts = orders_pd["purchase_ts"].max()

    # Monday-start week matching DuckDB DATE_TRUNC('week', ...).
    orders_pd["week_start"] = orders_pd["purchase_ts"].dt.normalize() - pd.to_timedelta(
        orders_pd["purchase_ts"].dt.day_of_week, unit="D"
    )
    first_week = min_ts.normalize() - pd.Timedelta(days=min_ts.weekday())
    last_week = max_ts.normalize() - pd.Timedelta(days=max_ts.weekday())

    spine = pd.date_range(first_week, last_week, freq="7D")
    expected_counts = (
        orders_pd.groupby("week_start")
        .agg(
            order_count=("order_id", "count"),
            delivered_count=("order_status", lambda s: int((s == "delivered").sum())),
        )
        .reindex(spine, fill_value=0)
        .reset_index()
        .rename(columns={"index": "week_start"})
    )
    expected_counts["week_end"] = expected_counts["week_start"] + pd.Timedelta(days=6)
    expected_counts["is_partial_week"] = (
        (expected_counts["week_start"] < min_ts.normalize())
        | (expected_counts["week_end"] > max_ts.normalize())
    )
    expected_df = expected_counts[
        ["week_start", "week_end", "order_count", "delivered_count", "is_partial_week"]
    ]

    with duckdb.connect(str(DB_PATH), read_only=True) as con:
        actual_df = build_weekly_orders_df(con)

    # Check continuous 7-day spine and totals.
    week_diffs = actual_df["week_start"].diff().dropna()
    assert (week_diffs == pd.Timedelta(days=7)).all()
    assert int(actual_df["order_count"].sum()) == len(orders_pd)
    assert int(actual_df["delivered_count"].sum()) == int(
        (orders_pd["order_status"] == "delivered").sum()
    )
    assert (actual_df["order_count"] == 0).any()

    pd.testing.assert_frame_equal(
        actual_df.reset_index(drop=True),
        expected_df.reset_index(drop=True),
        check_dtype=False,
    )
