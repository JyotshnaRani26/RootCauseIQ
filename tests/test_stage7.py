"""Stage 7 tests: verify the compact app DB matches the full DB on all tools."""

import duckdb
import pytest

from eval.baseline import REVENUE_CHECK_TABLES, run_detector_baseline
from src.build_app_db import APP_DB_PATH, APP_TABLES, MAX_APP_DB_BYTES, build_app_db
from src.load_data import DB_PATH
from src.tools.check_basket_and_price import check_basket_and_price
from src.tools.check_data import check_data
from src.tools.compare_periods import compare_periods, evaluate_all_weeks
from src.tools.drill_down import VALID_DIMENSIONS, drill_down
from src.tools.scan_segments import scan_segments
from src.tools.split_metric import split_metric

SAMPLE_WEEKS = ("2017-11-20", "2018-05-21", "2018-06-11")


def _assert_close(actual, expected, *, abs_tol: float = 0.01 + 1e-9, path: str = "root"):
    """Compare nested structures: exact match for labels/flags/ints, abs_tol for floats."""
    if isinstance(actual, dict) and isinstance(expected, dict):
        assert set(actual.keys()) == set(expected.keys()), f"Key mismatch at {path}"
        for k in actual:
            _assert_close(actual[k], expected[k], abs_tol=abs_tol, path=f"{path}.{k}")
    elif isinstance(actual, list) and isinstance(expected, list):
        assert len(actual) == len(expected), f"Length mismatch at {path}"
        for idx, (a_item, e_item) in enumerate(zip(actual, expected)):
            _assert_close(a_item, e_item, abs_tol=abs_tol, path=f"{path}[{idx}]")
    elif isinstance(actual, float) and isinstance(expected, float):
        assert actual == pytest.approx(expected, abs=abs_tol), (
            f"Float mismatch at {path}: {actual} vs {expected}"
        )
    else:
        assert actual == expected, f"Value mismatch at {path}: {actual!r} vs {expected!r}"


def test_app_db_exists_and_under_50mb(tmp_path):
    """Build or inspect the compact app DB and verify size and excluded tables."""
    if APP_DB_PATH.exists():
        target_db = APP_DB_PATH
    elif DB_PATH.exists():
        target_db = tmp_path / "app_olist.duckdb"
        build_app_db(src_db_path=DB_PATH, dest_db_path=target_db)
    else:
        pytest.skip("Neither data/app_olist.duckdb nor data/olist.duckdb is present.")

    assert target_db.stat().st_size < MAX_APP_DB_BYTES

    with duckdb.connect(str(target_db), read_only=True) as con:
        tables = {row[0] for row in con.execute("SHOW TABLES").fetchall()}

    for expected in APP_TABLES:
        assert expected in tables
    assert "geolocation" not in tables
    assert "order_reviews" not in tables
    assert "order_revenue" in tables


@pytest.mark.skipif(not DB_PATH.exists(), reason="Full data/olist.duckdb not available")
def test_app_db_matches_full_db_across_all_tools(tmp_path):
    """All analysis tools and detector baseline must match between full and app DBs."""
    app_db = APP_DB_PATH if APP_DB_PATH.exists() else (tmp_path / "app_olist.duckdb")
    if not app_db.exists():
        build_app_db(src_db_path=DB_PATH, dest_db_path=app_db)

    with (
        duckdb.connect(str(DB_PATH), read_only=True) as full_con,
        duckdb.connect(str(app_db), read_only=True) as app_con,
    ):
        _assert_close(evaluate_all_weeks(full_con), evaluate_all_weeks(app_con))
        _assert_close(
            check_data(full_con, tables=REVENUE_CHECK_TABLES),
            check_data(app_con, tables=REVENUE_CHECK_TABLES),
        )

        for week in SAMPLE_WEEKS:
            _assert_close(compare_periods(full_con, week), compare_periods(app_con, week))
            _assert_close(split_metric(full_con, week), split_metric(app_con, week))
            _assert_close(scan_segments(full_con, week), scan_segments(app_con, week))
            _assert_close(
                check_basket_and_price(full_con, week),
                check_basket_and_price(app_con, week),
            )
            for dim in VALID_DIMENSIONS:
                _assert_close(
                    drill_down(full_con, week, dimension=dim),
                    drill_down(app_con, week, dimension=dim),
                )

    for week in SAMPLE_WEEKS:
        _assert_close(
            run_detector_baseline(DB_PATH, week),
            run_detector_baseline(app_db, week),
        )


def test_headline_leads_with_total_change_and_separates_spikes():
    """Headline must lead with total change + order/AOV driver; spikes go to other_things_noticed."""
    from app.ui import format_headline_and_notes

    cmp_res = {"pct_diff_vs_median": -43.0, "diff_vs_median": -85000.0}
    split_res = {
        "total_change": -85000.0,
        "order_effect": -81000.0,
        "aov_effect": -4000.0,
    }
    seg_res = {"flagged_segments": []}
    bp_res = {
        "basket": {"flagged": False},
        "flagged_category_prices": [
            {
                "segment": "health_beauty",
                "direction": "spike",
                "pct_diff_vs_median": 42.5,
                "estimated_impact_brl": 3100.0,
            }
        ],
    }

    res = format_headline_and_notes(cmp_res, split_res, seg_res, bp_res)
    assert res["headline"].startswith("Revenue fell 43.0%")
    assert "fewer orders" in res["headline"]
    assert "spike" not in res["headline"].lower()
    assert len(res["other_things_noticed"]) == 1
    assert "health_beauty" in res["other_things_noticed"][0]
