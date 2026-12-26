"""Independent tests for Stage 3 analysis tools (raw CSV pandas + altered DB copies)."""

from pathlib import Path
import duckdb
import numpy as np
import pandas as pd
import pytest

from src.config import MAD_SCALE, PCT_CHANGE_THRESHOLD, ROBUST_SCORE_THRESHOLD
from src.load_data import DB_PATH, RAW_DIR
from src.revenue import create_order_revenue_view
from src.tools import (
    check_data,
    compare_periods,
    drill_down,
    evaluate_all_weeks,
    make_chart,
    split_metric,
)

TARGET_WEEK = "2018-05-21"
EXCLUDED_STATUSES = {"canceled", "unavailable"}


@pytest.fixture(scope="module")
def con():
    conn = duckdb.connect(str(DB_PATH), read_only=True)
    yield conn
    conn.close()


@pytest.fixture(scope="module")
def raw_data():
    orders = pd.read_csv(RAW_DIR / "olist_orders_dataset.csv")
    items = pd.read_csv(RAW_DIR / "olist_order_items_dataset.csv")
    customers = pd.read_csv(RAW_DIR / "olist_customers_dataset.csv")
    payments = pd.read_csv(RAW_DIR / "olist_order_payments_dataset.csv")
    products = pd.read_csv(RAW_DIR / "olist_products_dataset.csv")
    translations = pd.read_csv(RAW_DIR / "product_category_name_translation.csv")
    orders["order_purchase_timestamp"] = pd.to_datetime(orders["order_purchase_timestamp"])
    orders["order_purchase_date"] = orders["order_purchase_timestamp"].dt.normalize()
    return {
        "orders": orders,
        "items": items,
        "customers": customers,
        "payments": payments,
        "products": products,
        "translations": translations,
    }


def _copy_olist_to_temp_db(tmp_path: Path, name: str = "altered.duckdb") -> duckdb.DuckDBPyConnection:
    """Create a writable temp DuckDB copy of data/olist.duckdb for altered-data tests."""
    dest = tmp_path / name
    src_con = duckdb.connect(str(DB_PATH), read_only=True)
    dest_con = duckdb.connect(str(dest))
    try:
        tables = [
            "customers",
            "orders",
            "order_items",
            "order_payments",
            "order_reviews",
            "products",
            "sellers",
            "product_category_name_translation",
        ]
        dest_sql_path = DB_PATH.as_posix().replace("'", "''")
        dest_con.execute(f"ATTACH '{dest_sql_path}' AS src_db (READ_ONLY)")
        for t in tables:
            dest_con.execute(f"CREATE TABLE {t} AS SELECT * FROM src_db.{t}")
        dest_con.execute("DETACH src_db")
        create_order_revenue_view(dest_con)
    finally:
        src_con.close()
    return dest_con


def _valid_orders_with_items(raw_data: dict) -> pd.DataFrame:
    orders = raw_data["orders"]
    items = raw_data["items"]
    items_agg = items.groupby("order_id", as_index=False)["price"].sum()
    merged = orders.merge(items_agg, on="order_id", how="inner")
    valid = merged[~merged["order_status"].isin(EXCLUDED_STATUSES)].copy()
    valid["week_start"] = valid["order_purchase_date"] - pd.to_timedelta(
        valid["order_purchase_date"].dt.day_of_week, unit="D"
    )
    return valid


def test_check_data_on_real_db(con):
    res = check_data(con)
    assert res["tool"] == "check_data"
    assert res["sql"]["missing_days"]
    assert res["missing_days_count"] == len(res["missing_days"])
    assert isinstance(res["duplicate_checks"], list)
    assert len(res["duplicate_checks"]) >= 8


def test_check_data_detects_missing_day_and_duplicates(tmp_path):
    alt_con = _copy_olist_to_temp_db(tmp_path)
    try:
        # Remove all orders on one day and insert one duplicate row into orders.
        alt_con.execute(
            "DELETE FROM orders WHERE CAST(order_purchase_timestamp AS DATE) = DATE '2018-05-23'"
        )
        alt_con.execute(
            "INSERT INTO orders SELECT * FROM orders WHERE CAST(order_purchase_timestamp AS DATE) = DATE '2018-05-22' LIMIT 1"
        )
        res = check_data(alt_con, start_date="2018-05-20", end_date="2018-05-27")
        assert "2018-05-23" in res["missing_days"]
        assert "orders" in res["tables_with_key_duplicates"]
        assert "orders" in res["tables_with_exact_duplicates"]
        assert res["has_issues"] is True
    finally:
        alt_con.close()


def test_compare_periods_matches_independent_pandas(con, raw_data):
    valid = _valid_orders_with_items(raw_data)
    target_dt = pd.Timestamp(TARGET_WEEK)
    prior_starts = [target_dt - pd.Timedelta(days=7 * i) for i in range(8, 0, -1)]

    prior_revs = np.array(
        [float(valid.loc[valid["week_start"] == wk, "price"].sum()) for wk in prior_starts]
    )
    target_rev = float(valid.loc[valid["week_start"] == target_dt, "price"].sum())
    target_orders = int((valid["week_start"] == target_dt).sum())

    med = float(np.median(prior_revs))
    mean = float(np.mean(prior_revs))
    mad = float(np.median(np.abs(prior_revs - med)))
    score = (target_rev - med) / (MAD_SCALE * mad)

    res = compare_periods(con, TARGET_WEEK)
    assert res["sql"]["weekly_series"]
    assert res["target_revenue"] == pytest.approx(target_rev, abs=0.01)
    assert res["target_orders"] == target_orders
    assert res["prior_8w_median"] == pytest.approx(med, abs=0.01)
    assert res["prior_8w_mean"] == pytest.approx(mean, abs=0.01)
    assert res["diff_vs_median"] == pytest.approx(target_rev - med, abs=0.01)
    assert res["diff_vs_mean"] == pytest.approx(target_rev - mean, abs=0.01)
    assert res["pct_diff_vs_median"] == pytest.approx((target_rev - med) / med * 100.0, abs=0.01)
    assert res["pct_diff_vs_mean"] == pytest.approx((target_rev - mean) / mean * 100.0, abs=0.01)
    assert res["robust_score"] == pytest.approx(score, abs=0.01)
    assert res["thresholds_used"]["status"] == "provisional"
    assert res["thresholds_used"]["robust_score_threshold"] == ROBUST_SCORE_THRESHOLD
    assert res["thresholds_used"]["pct_change_threshold"] == PCT_CHANGE_THRESHOLD
    assert res["is_unusual"] is True
    assert res["direction"] == "drop"


def test_compare_periods_requires_both_thresholds(con):
    # Raising pct threshold above the week's drop must unflag it even though score passes.
    res_unflagged = compare_periods(con, TARGET_WEEK, score_threshold=3.5, pct_threshold=90.0)
    assert res_unflagged["passes_score_threshold"] is True
    assert res_unflagged["passes_pct_threshold"] is False
    assert res_unflagged["is_unusual"] is False

    # Raising score threshold above |score| must unflag it even though pct passes.
    res_unflagged_2 = compare_periods(con, TARGET_WEEK, score_threshold=20.0, pct_threshold=15.0)
    assert res_unflagged_2["passes_score_threshold"] is False
    assert res_unflagged_2["passes_pct_threshold"] is True
    assert res_unflagged_2["is_unusual"] is False


def test_evaluate_all_weeks_counts_correctly(con):
    res = evaluate_all_weeks(con)
    assert res["total_weeks"] == 82
    assert res["scored_weeks_count"] == 74
    assert res["flagged_count"] == len(res["flagged_weeks"])
    assert res["sql"]["all_weeks_series"]
    for w in res["flagged_weeks"]:
        assert abs(w["robust_score"]) >= ROBUST_SCORE_THRESHOLD
        assert abs(w["pct_diff_vs_median"]) >= PCT_CHANGE_THRESHOLD


def test_split_metric_exact_additivity_and_pandas(con, raw_data):
    valid = _valid_orders_with_items(raw_data)
    target_dt = pd.Timestamp(TARGET_WEEK)
    base_start = target_dt - pd.Timedelta(days=56)
    base_end = target_dt - pd.Timedelta(days=1)
    target_end = target_dt + pd.Timedelta(days=6)

    base_df = valid[(valid["order_purchase_date"] >= base_start) & (valid["order_purchase_date"] <= base_end)]
    targ_df = valid[(valid["order_purchase_date"] >= target_dt) & (valid["order_purchase_date"] <= target_end)]

    r0 = float(base_df["price"].sum()) / 8.0
    n0 = len(base_df) / 8.0
    r1 = float(targ_df["price"].sum())
    n1 = float(len(targ_df))
    a0, a1 = r0 / n0, r1 / n1

    exp_order_eff = (n1 - n0) * (a0 + a1) / 2.0
    exp_aov_eff = (a1 - a0) * (n0 + n1) / 2.0

    res = split_metric(con, TARGET_WEEK)
    assert res["sql"]["period_totals"]
    assert res["baseline"]["revenue"] == pytest.approx(r0, abs=0.01)
    assert res["target"]["revenue"] == pytest.approx(r1, abs=0.01)
    assert res["order_effect"] == pytest.approx(exp_order_eff, abs=0.01)
    assert res["aov_effect"] == pytest.approx(exp_aov_eff, abs=0.01)
    assert (res["order_effect"] + res["aov_effect"]) == pytest.approx(res["total_change"], abs=1e-9)
    assert abs(res["reconciliation_diff"]) < 1e-9


@pytest.mark.parametrize("dimension", ["category", "customer_state", "seller", "payment_type"])
def test_drill_down_additivity_and_excess_sum_zero(con, dimension):
    res = drill_down(con, TARGET_WEEK, dimension=dimension, top_n=5)
    assert res["sql"]["segment_revenue"]
    assert res["sum_segment_changes"] == pytest.approx(res["total_change"], abs=1e-6)
    assert abs(res["reconciliation_diff"]) < 1e-6
    assert abs(res["table_change_reconciliation_diff"]) < 1e-6
    assert abs(res["sum_excess_change"]) < 1e-6
    assert abs(res["table_excess_change_sum"]) < 1e-6
    # Verify tail grouped into 'other' when total segments > top_n
    if res["total_segments"] > 5:
        assert any(r["segment"] == "other" for r in res["by_actual_change"])
        assert any(r["segment"] == "other" for r in res["by_excess_change"])


def test_drill_down_keeps_single_period_segment(tmp_path):
    alt_con = _copy_olist_to_temp_db(tmp_path, name="single_period.duckdb")
    try:
        # Inject a brand-new state that only appears in the target week 2018-05-21.
        alt_con.execute(
            "INSERT INTO customers VALUES ('test_cust_id', 'test_uniq_id', 10000, 'testcity', 'ZZ')"
        )
        alt_con.execute(
            "INSERT INTO orders VALUES ('test_order_id', 'test_cust_id', 'delivered', "
            "TIMESTAMP '2018-05-22 10:00:00', NULL, NULL, NULL, NULL)"
        )
        alt_con.execute(
            "INSERT INTO order_items VALUES ('test_order_id', 1, 'test_prod', 'test_seller', "
            "NULL, 500.0, 10.0)"
        )
        res = drill_down(alt_con, TARGET_WEEK, dimension="customer_state", top_n=5)
        zz = [r for r in res["all_segments"] if r["segment"] == "ZZ"]
        assert len(zz) == 1
        assert zz[0]["baseline_revenue"] == 0.0
        assert zz[0]["target_revenue"] == 500.0
        assert zz[0]["change"] == 500.0
        assert zz[0]["pct_change"] is None
        assert abs(res["reconciliation_diff"]) < 1e-6
        assert abs(res["sum_excess_change"]) < 1e-6
    finally:
        alt_con.close()


def test_make_chart_creates_pngs(con, tmp_path):
    cmp_res = compare_periods(con, TARGET_WEEK)
    split_res = split_metric(con, TARGET_WEEK)
    dd_res = drill_down(con, TARGET_WEEK, dimension="customer_state", top_n=6)

    p1 = tmp_path / "cmp.png"
    p2 = tmp_path / "split.png"
    p3 = tmp_path / "dd_change.png"
    p4 = tmp_path / "dd_excess.png"

    make_chart(cmp_res, p1)
    make_chart(split_res, p2)
    make_chart(dd_res, p3, metric="change")
    make_chart(dd_res, p4, metric="excess_change")

    for p in (p1, p2, p3, p4):
        assert p.exists() and p.stat().st_size > 1000
