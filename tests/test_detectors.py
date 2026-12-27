"""Unit tests for below-total-revenue detectors and the detector baseline."""

from datetime import date, timedelta
from pathlib import Path
import duckdb

from eval.baseline import run_detector_baseline
from src.revenue import create_order_revenue_view
from src.tools.check_basket_and_price import check_basket_and_price
from src.tools.check_data import check_data
from src.tools.scan_segments import scan_segments


def _create_base_schema(con: duckdb.DuckDBPyConnection) -> None:
    con.execute("""
        CREATE TABLE customers (
            customer_id VARCHAR,
            customer_unique_id VARCHAR,
            customer_zip_code_prefix INTEGER,
            customer_city VARCHAR,
            customer_state VARCHAR
        );
        CREATE TABLE orders (
            order_id VARCHAR,
            customer_id VARCHAR,
            order_status VARCHAR,
            order_purchase_timestamp TIMESTAMP
        );
        CREATE TABLE order_items (
            order_id VARCHAR,
            order_item_id INTEGER,
            product_id VARCHAR,
            seller_id VARCHAR,
            price DOUBLE,
            freight_value DOUBLE
        );
        CREATE TABLE products (
            product_id VARCHAR,
            product_category_name VARCHAR
        );
        CREATE TABLE product_category_name_translation (
            product_category_name VARCHAR,
            product_category_name_english VARCHAR
        );
        INSERT INTO product_category_name_translation VALUES
            ('cat_big_pt', 'cat_big'),
            ('cat_other_pt', 'cat_other'),
            ('cat_tiny_pt', 'cat_tiny');
        INSERT INTO products VALUES
            ('p_big', 'cat_big_pt'),
            ('p_other', 'cat_other_pt'),
            ('p_tiny', 'cat_tiny_pt');
    """)


def _populate_9_weeks(
    con: duckdb.DuckDBPyConnection,
    start_monday: str = "2018-02-05",
    *,
    market_wide_target_factor: float = 1.0,
    cat_big_target_factor: float = 1.0,
    cat_big_target_price_factor: float = 1.0,
    drop_target_extra_items: bool = False,
) -> str:
    """Populate 8 baseline weeks + 1 target week with slight natural variation."""
    start = date.fromisoformat(start_monday)
    customers = []
    orders = []
    items = []
    seq = 0

    for wk_idx in range(9):
        wk_start = start + timedelta(days=7 * wk_idx)
        is_target = wk_idx == 8
        # Slight weekly jitter across prior 8 weeks so MAD > 0.
        jitter = 1.0 + ((wk_idx % 3) - 1) * 0.03
        big_price = 100.0 * jitter * (cat_big_target_price_factor if is_target else 1.0)
        other_price = 100.0 * (1.0 + ((wk_idx % 4) - 1.5) * 0.02)

        if is_target:
            big_price *= market_wide_target_factor
            other_price *= market_wide_target_factor

        n_big_orders = 20 if not is_target else max(1, round(20 * cat_big_target_factor))
        n_other_orders = 20

        for i in range(n_big_orders):
            seq += 1
            day = wk_start + timedelta(days=i % 7)
            cid = f"c_{seq}"
            oid = f"o_{seq}"
            customers.append((cid, f"u_{seq}", 1000, "city1", "SP"))
            orders.append((oid, cid, "delivered", f"{day.isoformat()} 10:00:00"))
            items.append((oid, 1, "p_big", "seller_big", round(big_price, 2), 10.0))
            if not (is_target and drop_target_extra_items) and ((i + wk_idx) % (2 + (wk_idx % 3)) == 0):
                items.append((oid, 2, "p_big", "seller_big", round(big_price, 2), 10.0))

        for i in range(n_other_orders):
            seq += 1
            day = wk_start + timedelta(days=i % 7)
            cid = f"c_{seq}"
            oid = f"o_{seq}"
            customers.append((cid, f"u_{seq}", 2000, "city2", "RJ"))
            orders.append((oid, cid, "delivered", f"{day.isoformat()} 11:00:00"))
            items.append((oid, 1, "p_other", "seller_other", round(other_price, 2), 10.0))
            if not (is_target and drop_target_extra_items) and ((i + wk_idx) % (2 + (wk_idx % 3)) == 0):
                items.append((oid, 2, "p_other", "seller_other", round(other_price, 2), 10.0))

        # Tiny segment: 1 order of 10 BRL (below min_median_revenue=1000).
        seq += 1
        cid = f"c_tiny_{seq}"
        oid = f"o_tiny_{seq}"
        customers.append((cid, f"u_tiny_{seq}", 3000, "city3", "MG"))
        orders.append((oid, cid, "delivered", f"{wk_start.isoformat()} 12:00:00"))
        tiny_p = 10.0 if not is_target else 0.5
        items.append((oid, 1, "p_tiny", "seller_tiny", tiny_p, 2.0))

    con.executemany("INSERT INTO customers VALUES (?, ?, ?, ?, ?)", customers)
    con.executemany("INSERT INTO orders VALUES (?, ?, ?, CAST(? AS TIMESTAMP))", orders)
    con.executemany("INSERT INTO order_items VALUES (?, ?, ?, ?, ?, ?)", items)
    create_order_revenue_view(con)
    return (start + timedelta(days=7 * 8)).isoformat()


def test_scan_segments_ignores_market_wide_move_and_tiny_segments() -> None:
    with duckdb.connect(":memory:") as con:
        _create_base_schema(con)
        target_week = _populate_9_weeks(con, market_wide_target_factor=0.5)
        res = scan_segments(con, target_week)
        assert res["flagged_count"] == 0
        assert res["filtered_out_count"] >= 3  # cat_tiny, MG, seller_tiny


def test_scan_segments_flags_isolated_segment_drop() -> None:
    with duckdb.connect(":memory:") as con:
        _create_base_schema(con)
        target_week = _populate_9_weeks(con, cat_big_target_factor=0.3)
        res = scan_segments(
            con,
            target_week,
            min_median_revenue=1000.0,
            score_threshold=3.5,
            pct_threshold=25.0,
        )
        assert res["flagged_count"] > 0
        flagged_pairs = {(r["dimension"], r["segment"]) for r in res["flagged_segments"]}
        assert ("category", "cat_big") in flagged_pairs
        assert ("seller", "seller_big") in flagged_pairs
        assert ("customer_state", "SP") in flagged_pairs
        for r in res["flagged_segments"]:
            if r["segment"] in ("cat_big", "seller_big", "SP"):
                assert r["estimated_impact_brl"] < 0


def test_check_basket_and_price_detects_basket_shrink_and_price_drop() -> None:
    with duckdb.connect(":memory:") as con:
        _create_base_schema(con)
        target_week = _populate_9_weeks(
            con,
            cat_big_target_price_factor=0.6,
            drop_target_extra_items=True,
        )
        res = check_basket_and_price(con, target_week)
        assert res["has_issues"] is True
        assert res["basket"]["flagged"] is True
        assert res["basket"]["direction"] == "drop"
        assert res["basket"]["estimated_impact_brl"] < 0
        assert res["flagged_categories_count"] == 1
        cat = res["flagged_category_prices"][0]
        assert cat["segment"] == "cat_big"
        assert cat["direction"] == "drop"
        assert cat["estimated_impact_brl"] < 0


def test_detector_baseline_clean_and_data_fault(tmp_path: Path) -> None:
    clean_db = tmp_path / "clean.duckdb"
    with duckdb.connect(str(clean_db)) as con:
        _create_base_schema(con)
        target_week = _populate_9_weeks(con)

    clean_res = run_detector_baseline(clean_db, target_week)
    assert clean_res["flagged"] is False
    assert clean_res["predicted_cause_type"] == "nothing_wrong"

    fault_db = tmp_path / "fault.duckdb"
    with duckdb.connect(str(fault_db)) as con:
        _create_base_schema(con)
        target_week = _populate_9_weeks(con)
        # Delete one day in target_week to simulate missing-day fault.
        con.execute(
            f"""
            DELETE FROM order_items
            WHERE order_id IN (
                SELECT order_id FROM orders
                WHERE CAST(order_purchase_timestamp AS DATE) = DATE '{target_week}'
            )
            """
        )
        con.execute(
            f"DELETE FROM orders WHERE CAST(order_purchase_timestamp AS DATE) = DATE '{target_week}'"
        )
        create_order_revenue_view(con)

    fault_res = run_detector_baseline(fault_db, target_week)
    assert fault_res["flagged"] is True
    assert fault_res["predicted_cause_type"] == "data_fault"
    assert fault_res["top_1"]["sub_type"] == "missing_days"
    assert fault_res["top_1"]["estimated_impact_brl"] < 0

    # Also verify check_data directly on the target week.
    with duckdb.connect(str(fault_db), read_only=True) as con:
        wk_end = (date.fromisoformat(target_week) + timedelta(days=6)).isoformat()
        cd = check_data(
            con,
            start_date=target_week,
            end_date=wk_end,
            tables={"orders": ["order_id"], "order_items": ["order_id", "order_item_id"]},
        )
        assert cd["missing_days_count"] == 1
