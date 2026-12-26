"""Two simple deterministic script baselines for Stage 4 evaluation.

Both baselines receive ONLY `(db_path, target_week)` with no recipes, answers,
or filename hints. Both search across `category`, `customer_state`, and `seller`.
"""

from pathlib import Path
from typing import Any
import duckdb

from src.revenue import create_order_revenue_view
from src.tools.compare_periods import compare_periods
from src.tools.drill_down import drill_down

BASELINE_DIMENSIONS = ("category", "customer_state", "seller")


def _rank_largest_drops(
    con: duckdb.DuckDBPyConnection,
    target_week: str,
    top_k: int = 3,
) -> list[dict[str, Any]]:
    """Collect the largest negative revenue changes across category, state, and seller."""
    candidates: list[dict[str, Any]] = []
    for dim in BASELINE_DIMENSIONS:
        res = drill_down(con, target_week, dimension=dim, top_n=10)
        for seg in res["all_segments"]:
            if seg["change"] < 0:
                candidates.append(
                    {
                        "dimension": dim,
                        "segment": seg["segment"],
                        "change": round(float(seg["change"]), 2),
                    }
                )
    candidates.sort(key=lambda r: (r["change"], r["dimension"], r["segment"]))
    return candidates[:top_k]


def run_always_pick_baseline(db_path: Path | str, target_week: str) -> dict[str, Any]:
    """Always pick the largest drop across category, customer_state, and seller."""
    with duckdb.connect(str(db_path), read_only=True) as con:
        top_3 = _rank_largest_drops(con, target_week, top_k=3)
    return {
        "baseline": "always_pick",
        "flagged": True,
        "predicted_cause_type": "segment_drop",
        "top_1": top_3[0] if top_3 else None,
        "top_3": top_3,
    }


def run_gated_baseline(db_path: Path | str, target_week: str) -> dict[str, Any]:
    """Gate on compare_periods; if unusual, pick largest drops across category, state, seller."""
    with duckdb.connect(str(db_path), read_only=True) as con:
        cmp_res = compare_periods(con, target_week)
        if not cmp_res["is_unusual"]:
            return {
                "baseline": "gated",
                "flagged": False,
                "predicted_cause_type": "nothing_wrong",
                "top_1": None,
                "top_3": [],
                "robust_score": cmp_res["robust_score"],
                "pct_diff_vs_median": cmp_res["pct_diff_vs_median"],
            }
        top_3 = _rank_largest_drops(con, target_week, top_k=3)
    return {
        "baseline": "gated",
        "flagged": True,
        "predicted_cause_type": "segment_drop",
        "top_1": top_3[0] if top_3 else None,
        "top_3": top_3,
        "robust_score": cmp_res["robust_score"],
        "pct_diff_vs_median": cmp_res["pct_diff_vs_median"],
    }
