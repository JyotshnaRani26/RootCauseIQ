"""Tool declarations and execution wrapper for existing Stage 3 DuckDB tools."""

from pathlib import Path
from typing import Any
import duckdb

from src.config import ROLLING_WINDOW
from src.tools.check_basket_and_price import check_basket_and_price
from src.tools.check_data import check_data
from src.tools.compare_periods import compare_periods
from src.tools.drill_down import drill_down
from src.tools.scan_segments import scan_segments
from src.tools.split_metric import split_metric

TOOL_DECLARATIONS: list[dict[str, Any]] = [
    {
        "name": "compare_periods",
        "description": (
            "Compare target_week total revenue and orders against the prior 8 weeks "
            "using median, mean, MAD, robust_score, and pct_diff_vs_median."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "target_week": {
                    "type": "STRING",
                    "description": "Monday of target week in YYYY-MM-DD format.",
                },
                "window": {
                    "type": "INTEGER",
                    "description": "Number of prior weeks in rolling baseline (default 8).",
                },
            },
            "required": ["target_week"],
        },
    },
    {
        "name": "check_data",
        "description": (
            "Check for missing calendar days with zero valid orders and duplicate "
            "rows across Olist tables within a date range."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "start_date": {
                    "type": "STRING",
                    "description": "Inclusive start date YYYY-MM-DD.",
                },
                "end_date": {
                    "type": "STRING",
                    "description": "Inclusive end date YYYY-MM-DD.",
                },
            },
            "required": ["start_date", "end_date"],
        },
    },
    {
        "name": "split_metric",
        "description": (
            "Decompose revenue change vs prior 8-week average into exact "
            "order_effect and aov_effect."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "target_week": {
                    "type": "STRING",
                    "description": "Monday of target week in YYYY-MM-DD format.",
                },
                "window": {
                    "type": "INTEGER",
                    "description": "Number of prior weeks (default 8).",
                },
            },
            "required": ["target_week"],
        },
    },
    {
        "name": "scan_segments",
        "description": (
            "Scan category, customer_state, and seller shares against their own "
            "prior 8 weeks and rank flagged segments by estimated BRL impact."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "target_week": {
                    "type": "STRING",
                    "description": "Monday of target week in YYYY-MM-DD format.",
                },
                "window": {
                    "type": "INTEGER",
                    "description": "Number of prior weeks (default 8).",
                },
            },
            "required": ["target_week"],
        },
    },
    {
        "name": "check_basket_and_price",
        "description": (
            "Detect unusual shifts in items per order (basket size) and in "
            "category unit prices."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "target_week": {
                    "type": "STRING",
                    "description": "Monday of target week in YYYY-MM-DD format.",
                },
                "window": {
                    "type": "INTEGER",
                    "description": "Number of prior weeks (default 8).",
                },
            },
            "required": ["target_week"],
        },
    },
    {
        "name": "drill_down",
        "description": (
            "Break down revenue change by one dimension (category, customer_state, "
            "seller, or payment_type), optionally filtered by another dimension."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "target_week": {
                    "type": "STRING",
                    "description": "Monday of target week in YYYY-MM-DD format.",
                },
                "dimension": {
                    "type": "STRING",
                    "description": "One of: category, customer_state, seller, payment_type.",
                },
                "top_n": {
                    "type": "INTEGER",
                    "description": "Number of top segments to return (default 10).",
                },
                "window": {
                    "type": "INTEGER",
                    "description": "Number of prior weeks (default 8).",
                },
                "filters": {
                    "type": "OBJECT",
                    "description": "Optional dimension->value filter map, e.g. {\"category\": \"bed_bath_table\"}.",
                },
            },
            "required": ["target_week", "dimension"],
        },
    },
]


def execute_tool(
    db_path: Path | str,
    name: str,
    args: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Execute one Stage 3 tool read-only against db_path and return its full dict."""
    params = dict(args or {})
    try:
        with duckdb.connect(str(db_path), read_only=True) as con:
            if name == "compare_periods":
                return compare_periods(
                    con,
                    target_week=params["target_week"],
                    window=int(params.get("window", ROLLING_WINDOW)),
                )
            if name == "check_data":
                return check_data(
                    con,
                    start_date=params["start_date"],
                    end_date=params["end_date"],
                )
            if name == "split_metric":
                return split_metric(
                    con,
                    target_week=params["target_week"],
                    window=int(params.get("window", ROLLING_WINDOW)),
                )
            if name == "scan_segments":
                return scan_segments(
                    con,
                    target_week=params["target_week"],
                    window=int(params.get("window", ROLLING_WINDOW)),
                )
            if name == "check_basket_and_price":
                return check_basket_and_price(
                    con,
                    target_week=params["target_week"],
                    window=int(params.get("window", ROLLING_WINDOW)),
                )
            if name == "drill_down":
                return drill_down(
                    con,
                    target_week=params["target_week"],
                    dimension=params["dimension"],
                    top_n=int(params.get("top_n", 10)),
                    window=int(params.get("window", ROLLING_WINDOW)),
                    filters=params.get("filters"),
                )
            return {"error": f"Unknown tool: {name}"}
    except Exception as exc:
        return {"error": f"{type(exc).__name__}: {exc}"}
