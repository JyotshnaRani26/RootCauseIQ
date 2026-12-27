"""Basket-size and category unit-price anomaly detector."""

from datetime import date, timedelta
from typing import Any
import duckdb
import numpy as np

from src.config import (
    BASKET_PCT_CHANGE_THRESHOLD,
    BASKET_SCORE_THRESHOLD,
    MAD_SCALE,
    PRICE_MIN_CATEGORY_ITEMS,
    PRICE_PCT_CHANGE_THRESHOLD,
    PRICE_SCORE_THRESHOLD,
    ROLLING_WINDOW,
    SEGMENT_MIN_ACTIVE_WEEKS,
)


def _baseline_bounds(target_week: str, window: int) -> tuple[str, str, str]:
    target = date.fromisoformat(target_week)
    if target.weekday() != 0:
        raise ValueError(f"target_week must be a Monday (YYYY-MM-DD), got {target_week}")
    baseline_start = target - timedelta(days=7 * window)
    baseline_end = target - timedelta(days=1)
    target_end = target + timedelta(days=6)
    return baseline_start.isoformat(), baseline_end.isoformat(), target_end.isoformat()


def check_basket_and_price(
    con: duckdb.DuckDBPyConnection,
    target_week: str,
    window: int = ROLLING_WINDOW,
    basket_score_threshold: float = BASKET_SCORE_THRESHOLD,
    basket_pct_threshold: float = BASKET_PCT_CHANGE_THRESHOLD,
    min_category_items: int = PRICE_MIN_CATEGORY_ITEMS,
    min_active_weeks: int = SEGMENT_MIN_ACTIVE_WEEKS,
    price_score_threshold: float = PRICE_SCORE_THRESHOLD,
    price_pct_threshold: float = PRICE_PCT_CHANGE_THRESHOLD,
) -> dict[str, Any]:
    """Detect unusual shifts in items per order and in unit price within categories."""
    baseline_start, baseline_end, target_end = _baseline_bounds(target_week, window)

    basket_sql = f"""
    WITH spine AS (
        SELECT gs.week_start::DATE AS week_start
        FROM GENERATE_SERIES(
            DATE '{baseline_start}',
            DATE '{target_week}',
            INTERVAL 7 DAY
        ) AS gs(week_start)
    ),
    weekly AS (
        SELECT
            week_start,
            COUNT(*) AS orders,
            COALESCE(SUM(item_count), 0) AS total_items,
            COALESCE(SUM(item_revenue), 0.0) AS revenue
        FROM order_revenue
        WHERE is_valid_revenue_order
          AND order_purchase_date BETWEEN DATE '{baseline_start}' AND DATE '{target_end}'
        GROUP BY week_start
    )
    SELECT
        s.week_start,
        COALESCE(w.orders, 0) AS orders,
        COALESCE(w.total_items, 0) AS total_items,
        COALESCE(w.revenue, 0.0) AS revenue
    FROM spine s
    LEFT JOIN weekly w USING (week_start)
    ORDER BY s.week_start
    """.strip()

    basket_rows = con.execute(basket_sql).fetchall()
    if len(basket_rows) != window + 1:
        raise ValueError(
            f"Expected {window + 1} weeks for window={window}, got {len(basket_rows)}"
        )

    ipos = [
        (float(r[2]) / float(r[1])) if int(r[1]) > 0 else 0.0
        for r in basket_rows
    ]
    prior_ipos = np.array(ipos[:window], dtype=float)
    target_ipo = ipos[window]
    target_orders = int(basket_rows[window][1])
    target_items = int(basket_rows[window][2])
    target_revenue = float(basket_rows[window][3])

    median_ipo = float(np.median(prior_ipos))
    mad_ipo = float(np.median(np.abs(prior_ipos - median_ipo)))
    scaled_mad_ipo = MAD_SCALE * mad_ipo
    ipo_diff = target_ipo - median_ipo
    ipo_pct_diff = (ipo_diff / median_ipo) * 100.0 if median_ipo > 0 else None
    ipo_robust_score = (ipo_diff / scaled_mad_ipo) if scaled_mad_ipo > 0 else None

    avg_item_price = (target_revenue / target_items) if target_items > 0 else 0.0
    basket_impact_brl = target_orders * ipo_diff * avg_item_price

    basket_flagged = bool(
        ipo_robust_score is not None
        and ipo_pct_diff is not None
        and abs(ipo_robust_score) >= basket_score_threshold
        and abs(ipo_pct_diff) >= basket_pct_threshold
    )

    basket_result = {
        "flagged": basket_flagged,
        "direction": ("drop" if ipo_diff < 0 else "spike") if basket_flagged else None,
        "target_items_per_order": round(target_ipo, 4),
        "prior_8w_median_items_per_order": round(median_ipo, 4),
        "pct_diff_vs_median": (
            round(float(ipo_pct_diff), 2) if ipo_pct_diff is not None else None
        ),
        "robust_score": (
            round(float(ipo_robust_score), 2) if ipo_robust_score is not None else None
        ),
        "estimated_impact_brl": round(float(basket_impact_brl), 2),
    }

    price_sql = f"""
    SELECT
        r.week_start,
        COALESCE(t.product_category_name_english, p.product_category_name, 'unknown') AS category,
        COUNT(*) AS item_count,
        COALESCE(SUM(i.price), 0.0) AS revenue
    FROM order_items i
    INNER JOIN order_revenue r ON i.order_id = r.order_id
    LEFT JOIN products p ON i.product_id = p.product_id
    LEFT JOIN product_category_name_translation t
        ON p.product_category_name = t.product_category_name
    WHERE r.is_valid_revenue_order
      AND r.order_purchase_date BETWEEN DATE '{baseline_start}' AND DATE '{target_end}'
    GROUP BY r.week_start, category
    """.strip()

    week_list = [str(r[0]) for r in basket_rows]
    week_index = {w: idx for idx, w in enumerate(week_list)}

    cat_counts: dict[str, list[int]] = {}
    cat_revs: dict[str, list[float]] = {}
    for wk_raw, cat_raw, cnt_raw, rev_raw in con.execute(price_sql).fetchall():
        wk = str(wk_raw)
        if wk not in week_index:
            continue
        cat = str(cat_raw)
        if cat not in cat_counts:
            cat_counts[cat] = [0] * (window + 1)
            cat_revs[cat] = [0.0] * (window + 1)
        idx = week_index[wk]
        cat_counts[cat][idx] = int(cnt_raw)
        cat_revs[cat][idx] = float(rev_raw)

    flagged_categories: list[dict[str, Any]] = []
    checked_cats = 0
    filtered_cats = 0

    for cat in sorted(cat_counts):
        counts = cat_counts[cat]
        revs = cat_revs[cat]
        prior_cnts = counts[:window]
        active_weeks = sum(1 for c in prior_cnts if c > 0)
        median_cnt = float(np.median(np.array(prior_cnts, dtype=float)))

        if median_cnt < min_category_items or active_weeks < min_active_weeks or counts[window] == 0:
            filtered_cats += 1
            continue

        checked_cats += 1
        prior_prices = [
            (revs[i] / counts[i]) for i in range(window) if counts[i] > 0
        ]
        if len(prior_prices) < min_active_weeks:
            filtered_cats += 1
            continue

        target_price = revs[window] / counts[window]
        price_arr = np.array(prior_prices, dtype=float)
        median_price = float(np.median(price_arr))
        mad_price = float(np.median(np.abs(price_arr - median_price)))
        scaled_mad_price = MAD_SCALE * mad_price

        price_diff = target_price - median_price
        price_pct_diff = (price_diff / median_price) * 100.0 if median_price > 0 else None
        price_robust_score = (
            (price_diff / scaled_mad_price) if scaled_mad_price > 0 else None
        )
        price_impact_brl = counts[window] * price_diff

        passes_score = (
            price_robust_score is not None
            and abs(price_robust_score) >= price_score_threshold
        )
        passes_pct = (
            price_pct_diff is not None and abs(price_pct_diff) >= price_pct_threshold
        )
        if passes_score and passes_pct:
            flagged_categories.append(
                {
                    "dimension": "category",
                    "segment": cat,
                    "direction": "drop" if price_diff < 0 else "spike",
                    "target_unit_price": round(target_price, 2),
                    "prior_8w_median_unit_price": round(median_price, 2),
                    "target_item_count": counts[window],
                    "pct_diff_vs_median": round(float(price_pct_diff), 2),
                    "robust_score": round(float(price_robust_score), 2),
                    "estimated_impact_brl": round(float(price_impact_brl), 2),
                }
            )

    flagged_categories.sort(
        key=lambda r: (-abs(r["estimated_impact_brl"]), r["segment"])
    )

    return {
        "tool": "check_basket_and_price",
        "target_week": target_week,
        "target_week_end": target_end,
        "baseline_start": baseline_start,
        "baseline_end": baseline_end,
        "window": window,
        "basket": basket_result,
        "checked_categories_count": checked_cats,
        "filtered_out_categories_count": filtered_cats,
        "flagged_categories_count": len(flagged_categories),
        "flagged_category_prices": flagged_categories,
        "has_issues": basket_flagged or len(flagged_categories) > 0,
        "thresholds_used": {
            "basket_score_threshold": basket_score_threshold,
            "basket_pct_threshold": basket_pct_threshold,
            "min_category_items": min_category_items,
            "min_active_weeks": min_active_weeks,
            "price_score_threshold": price_score_threshold,
            "price_pct_threshold": price_pct_threshold,
        },
        "sql": {
            "basket_weekly": basket_sql,
            "category_unit_price_weekly": price_sql,
        },
    }
