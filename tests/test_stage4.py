"""Tests for Stage 4 planted problems, filtered drill_down, baselines, and scorer."""

import inspect
from pathlib import Path
import duckdb
import pytest

from eval.baseline import run_always_pick_baseline, run_gated_baseline
from eval.config import BUILD_COUNT, LOCKED_COUNT, TYPE_COUNTS
from eval.materialize import apply_mutation, materialize_case_db
from eval.scorer import score_predictions
from src.revenue import create_order_revenue_view
from src.tools.check_data import check_data
from src.tools.drill_down import drill_down


def _create_synthetic_db(db_path: Path) -> None:
    """Create a tiny self-contained DuckDB matching the Olist schema for fast unit tests."""
    with duckdb.connect(str(db_path)) as con:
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
            CREATE TABLE order_payments (
                order_id VARCHAR,
                payment_sequential INTEGER,
                payment_type VARCHAR,
                payment_value DOUBLE
            );
            CREATE TABLE products (
                product_id VARCHAR,
                product_category_name VARCHAR
            );
            CREATE TABLE product_category_name_translation (
                product_category_name VARCHAR,
                product_category_name_english VARCHAR
            );
        """)
        con.execute("""
            INSERT INTO product_category_name_translation VALUES
                ('cat_a_pt', 'cat_a'),
                ('cat_b_pt', 'cat_b');
            INSERT INTO products VALUES
                ('p1', 'cat_a_pt'),
                ('p2', 'cat_b_pt');
        """)
        # Baseline week (2018-03-26) so baseline_share is defined for excess_change tests.
        # Target week (2018-04-02..2018-04-08) has 4 orders totaling 600.0.
        con.execute("""
            INSERT INTO customers VALUES
                ('c0', 'u0', 1000, 'city1', 'SP'),
                ('c1', 'u1', 1000, 'city1', 'SP'),
                ('c2', 'u2', 1000, 'city1', 'SP'),
                ('c3', 'u3', 2000, 'city2', 'RJ'),
                ('c4', 'u4', 2000, 'city2', 'RJ');
            INSERT INTO orders VALUES
                ('o0', 'c0', 'delivered', TIMESTAMP '2018-03-27 10:00:00'),
                ('o1', 'c1', 'delivered', TIMESTAMP '2018-04-02 10:00:00'),
                ('o2', 'c2', 'delivered', TIMESTAMP '2018-04-03 10:00:00'),
                ('o3', 'c3', 'delivered', TIMESTAMP '2018-04-04 10:00:00'),
                ('o4', 'c4', 'delivered', TIMESTAMP '2018-04-05 10:00:00');
            INSERT INTO order_items VALUES
                ('o0', 1, 'p1', 's1', 80.0, 10.0),
                ('o1', 1, 'p1', 's1', 100.0, 10.0),
                ('o1', 2, 'p1', 's1', 50.0, 5.0),
                ('o2', 1, 'p1', 's2', 100.0, 10.0),
                ('o3', 1, 'p2', 's1', 200.0, 10.0),
                ('o4', 1, 'p2', 's2', 150.0, 10.0);
            INSERT INTO order_payments VALUES
                ('o0', 1, 'credit_card', 90.0),
                ('o1', 1, 'credit_card', 165.0),
                ('o2', 1, 'boleto', 110.0),
                ('o3', 1, 'credit_card', 210.0),
                ('o4', 1, 'credit_card', 160.0);
        """)
        create_order_revenue_view(con)


def _week_revenue(con: duckdb.DuckDBPyConnection, week_start: str) -> float:
    return float(
        con.execute(
            f"""
            SELECT COALESCE(SUM(item_revenue), 0.0)
            FROM order_revenue
            WHERE is_valid_revenue_order
              AND week_start = DATE '{week_start}'
            """
        ).fetchone()[0]
    )


def test_type_counts_match_spec():
    assert sum(v["build"] for v in TYPE_COUNTS.values()) == BUILD_COUNT == 40
    assert sum(v["locked"] for v in TYPE_COUNTS.values()) == LOCKED_COUNT == 20
    assert TYPE_COUNTS["nothing_wrong"]["build"] + TYPE_COUNTS["nothing_wrong"]["locked"] >= 12


def test_drill_down_with_filters_exact_and_no_double_count(tmp_path):
    db = tmp_path / "synth.duckdb"
    _create_synthetic_db(db)
    with duckdb.connect(str(db), read_only=True) as con:
        # Filter to cat_a and drill by customer_state -> only SP (o1:150 + o2:100 = 250)
        res = drill_down(
            con,
            "2018-04-02",
            dimension="customer_state",
            filters={"category": "cat_a"},
        )
        assert res["filters"] == {"category": "cat_a"}
        assert res["total_target_revenue"] == pytest.approx(250.0, abs=1e-6)
        assert abs(res["reconciliation_diff"]) < 1e-6
        assert abs(res["sum_excess_change"]) < 1e-6
        sp = [r for r in res["all_segments"] if r["segment"] == "SP"]
        assert len(sp) == 1 and sp[0]["target_revenue"] == pytest.approx(250.0, abs=1e-6)

        # Filter to customer_state=RJ and drill by payment_type -> credit_card = 350
        res2 = drill_down(
            con,
            "2018-04-02",
            dimension="payment_type",
            filters={"customer_state": "RJ"},
        )
        assert res2["total_target_revenue"] == pytest.approx(350.0, abs=1e-6)

        with pytest.raises(ValueError):
            drill_down(con, "2018-04-02", dimension="category", filters={"bad_dim": "x"})


def test_mutations_change_revenue_accurately(tmp_path):
    src = tmp_path / "orig.duckdb"
    _create_synthetic_db(src)
    with duckdb.connect(str(src), read_only=True) as con:
        base_rev = _week_revenue(con, "2018-04-02")
    assert base_rev == pytest.approx(600.0)

    # 1. nothing_wrong -> 0 change
    r_none = {"case_id": "case_901", "target_week": "2018-04-02", "mutations": [{"kind": "nothing_wrong"}]}
    p_none = materialize_case_db(r_none, src, tmp_path / "out")
    assert p_none.name == "case_901.duckdb"
    with duckdb.connect(str(p_none), read_only=True) as con:
        assert _week_revenue(con, "2018-04-02") == pytest.approx(600.0)

    # 2. category_price_drop: cat_a (250) dropped by 40% -> -100 -> 500
    r_price = {
        "case_id": "case_902",
        "target_week": "2018-04-02",
        "mutations": [{"kind": "category_price_drop", "category": "cat_a", "strength_pct": 40}],
    }
    p_price = materialize_case_db(r_price, src, tmp_path / "out")
    with duckdb.connect(str(p_price), read_only=True) as con:
        assert _week_revenue(con, "2018-04-02") == pytest.approx(500.0)

    # 3. seller_stop: s1 (150 + 200 = 350) removed -> 250
    r_seller = {
        "case_id": "case_903",
        "target_week": "2018-04-02",
        "mutations": [{"kind": "seller_stop", "seller_id": "s1"}],
    }
    p_seller = materialize_case_db(r_seller, src, tmp_path / "out")
    with duckdb.connect(str(p_seller), read_only=True) as con:
        assert _week_revenue(con, "2018-04-02") == pytest.approx(250.0)

    # 4. category_state_collapse: cat_a in SP has 2 orders (o1=150, o2=100); 50% drops o1 -> 450
    r_cs = {
        "case_id": "case_904",
        "target_week": "2018-04-02",
        "mutations": [
            {
                "kind": "category_state_collapse",
                "category": "cat_a",
                "customer_state": "SP",
                "strength_pct": 50,
            }
        ],
    }
    p_cs = materialize_case_db(r_cs, src, tmp_path / "out")
    with duckdb.connect(str(p_cs), read_only=True) as con:
        assert _week_revenue(con, "2018-04-02") == pytest.approx(450.0)

    # 5. basket_shrink: only o1 item_id=2 (50.0) -> drops to 550
    r_basket = {
        "case_id": "case_905",
        "target_week": "2018-04-02",
        "mutations": [{"kind": "basket_shrink", "strength_pct": 100}],
    }
    p_basket = materialize_case_db(r_basket, src, tmp_path / "out")
    with duckdb.connect(str(p_basket), read_only=True) as con:
        assert _week_revenue(con, "2018-04-02") == pytest.approx(550.0)

    # 6. data_fault_missing_day: 2018-04-04 (o3=200) removed -> 400 and flagged by check_data
    r_miss = {
        "case_id": "case_906",
        "target_week": "2018-04-02",
        "mutations": [{"kind": "data_fault_missing_day", "target_day": "2018-04-04"}],
    }
    p_miss = materialize_case_db(r_miss, src, tmp_path / "out")
    with duckdb.connect(str(p_miss), read_only=True) as con:
        assert _week_revenue(con, "2018-04-02") == pytest.approx(400.0)
        chk = check_data(con, start_date="2018-04-02", end_date="2018-04-05")
        assert "2018-04-04" in chk["missing_days"]

    # 7. data_fault_duplicate_rows: 20% of 5 items = 1 item (o1 item 1 = 100) duplicated -> 700
    r_dup = {
        "case_id": "case_907",
        "target_week": "2018-04-02",
        "mutations": [{"kind": "data_fault_duplicate_rows", "strength_pct": 20}],
    }
    p_dup = materialize_case_db(r_dup, src, tmp_path / "out")
    with duckdb.connect(str(p_dup), read_only=True) as con:
        assert _week_revenue(con, "2018-04-02") == pytest.approx(700.0)
        chk = check_data(con, start_date="2018-04-02", end_date="2018-04-05")
        assert "order_items" in chk["tables_with_exact_duplicates"]


def test_baseline_interface_only_takes_db_and_week():
    for fn in (run_always_pick_baseline, run_gated_baseline):
        params = list(inspect.signature(fn).parameters.keys())
        assert params == ["db_path", "target_week"]


def test_scorer_hand_computed_metrics():
    answers = [
        # 1. nothing_wrong -> false alarm if any cause named
        {"case_id": "c1", "scenario": "nothing_wrong", "revenue_delta_pct": 0.0, "causes": [{"cause_type": "nothing_wrong", "segments": []}]},
        # 2. category_state_collapse -> full hit only when BOTH match
        {
            "case_id": "c2",
            "scenario": "category_state_collapse",
            "revenue_delta_pct": -6.0,
            "causes": [{
                "cause_type": "segment_drop",
                "segments": [
                    {"dimension": "category", "segment": "health_beauty"},
                    {"dimension": "customer_state", "segment": "SP"},
                ],
            }],
        },
        # 3. category_state_collapse -> partial hit when only 1 matches
        {
            "case_id": "c3",
            "scenario": "category_state_collapse",
            "revenue_delta_pct": -3.0,
            "causes": [{
                "cause_type": "segment_drop",
                "segments": [
                    {"dimension": "category", "segment": "toys"},
                    {"dimension": "customer_state", "segment": "RJ"},
                ],
            }],
        },
        # 4. two_causes -> found both in top 3
        {
            "case_id": "c4",
            "scenario": "two_causes",
            "revenue_delta_pct": -12.0,
            "causes": [
                {"cause_type": "price_drop", "segments": [{"dimension": "category", "segment": "watches"}]},
                {"cause_type": "segment_drop", "segments": [{"dimension": "seller", "segment": "s_top"}]},
            ],
        },
        # 5. basket_shrink -> must be scored as a problem (missed if baseline predicts segment_drop)
        {
            "case_id": "c5",
            "scenario": "basket_shrink",
            "revenue_delta_pct": -4.0,
            "causes": [{"cause_type": "basket_shrink", "segments": []}],
        },
        # 6. data_fault -> missed problem when baseline predicts nothing_wrong
        {
            "case_id": "c6",
            "scenario": "data_fault",
            "revenue_delta_pct": -15.0,
            "causes": [{"cause_type": "data_fault", "segments": []}],
        },
    ]

    preds = {
        "c1": {"predicted_cause_type": "segment_drop", "top_1": {"dimension": "category", "segment": "x"}, "top_3": [{"dimension": "category", "segment": "x"}]},
        "c2": {"predicted_cause_type": "segment_drop", "top_1": {"dimension": "category", "segment": "health_beauty"}, "top_3": [{"dimension": "category", "segment": "health_beauty"}, {"dimension": "customer_state", "segment": "SP"}]},
        "c3": {"predicted_cause_type": "segment_drop", "top_1": {"dimension": "category", "segment": "toys"}, "top_3": [{"dimension": "category", "segment": "toys"}]},
        "c4": {"predicted_cause_type": "segment_drop", "top_1": {"dimension": "seller", "segment": "s_top"}, "top_3": [{"dimension": "seller", "segment": "s_top"}, {"dimension": "category", "segment": "watches"}]},
        "c5": {"predicted_cause_type": "segment_drop", "top_1": {"dimension": "category", "segment": "other"}, "top_3": [{"dimension": "category", "segment": "other"}]},
        "c6": {"predicted_cause_type": "nothing_wrong", "top_1": None, "top_3": []},
    }

    s = score_predictions(answers, preds)
    assert s["total_cases"] == 6
    assert s["problem_cases"] == 5
    assert s["nothing_wrong_cases"] == 1
    assert s["false_alarms"] == 1
    assert s["false_alarm_rate"] == 1.0
    assert s["missed_problems"] == 1
    assert s["missed_problem_rate"] == pytest.approx(0.2)
    # Top-1 full: none of the 5 (c2 partial, c3 partial, c4 found one, c5 miss, c6 miss)
    assert s["top_1_full"] == 0
    assert s["top_1_partial"] == 3
    # Top-3 full: c2 (both cat+state) and c4 (both causes) = 2/5
    assert s["top_3_full"] == 2
    assert s["top_3_partial"] == 1
    assert s["top_3_rate"] == pytest.approx(0.4)
    # Dedicated category_state_collapse breakdown
    assert s["category_state_collapse"]["top_3_full_hits"] == 1
    assert s["category_state_collapse"]["top_3_partial_hits"] == 1
    # Dedicated two_causes breakdown
    assert s["two_causes"]["top_1_found_one"] == 1
    assert s["two_causes"]["top_3_found_both"] == 1
    # Impact buckets include all 5 problems
    assert sum(b["count"] for b in s["by_impact_bucket"].values()) == 5
