"""Chart generation tool for structured Stage 3 tool outputs."""

from pathlib import Path
from typing import Any
import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt


def _plot_compare_periods(result: dict[str, Any], output_path: Path) -> str:
    weeks = list(result["baseline_weeks"]) + [result["target_week"]]
    values = list(result["baseline_week_revenues"]) + [result["target_revenue"]]
    colors = ["#5c85b8"] * len(result["baseline_weeks"]) + [
        "#c0392b" if result["diff_vs_median"] < 0 else "#d95f02"
    ]

    fig, ax = plt.subplots(figsize=(10.5, 5.0))
    bars = ax.bar(weeks, values, color=colors, width=0.65)
    ax.axhline(
        result["prior_8w_median"],
        color="#2c3e50",
        linestyle="--",
        linewidth=1.3,
        label=f"Prior 8w median ({result['prior_8w_median']:,.0f})",
    )
    ax.axhline(
        result["prior_8w_mean"],
        color="#7f8c8d",
        linestyle=":",
        linewidth=1.4,
        label=f"Prior 8w mean ({result['prior_8w_mean']:,.0f})",
    )

    for bar, val in zip(bars, values):
        ax.text(
            bar.get_x() + bar.get_width() / 2,
            val,
            f"{val:,.0f}",
            ha="center",
            va="bottom",
            fontsize=8,
        )

    title = (
        f"Week {result['target_week']} vs Prior {result['window']} Weeks "
        f"(score={result['robust_score']:+.2f}, vs median={result['pct_diff_vs_median']:+.1f}%)"
    )
    ax.set_title(title)
    ax.set_ylabel("Revenue (BRL)")
    ax.tick_params(axis="x", rotation=30)
    ax.yaxis.set_major_formatter(plt.FuncFormatter(lambda x, _: f"{x:,.0f}"))
    ax.grid(axis="y", linestyle="--", alpha=0.35)
    ax.legend(loc="best")
    fig.tight_layout()
    fig.savefig(output_path, dpi=150)
    plt.close(fig)
    return title


def _plot_split_metric(result: dict[str, Any], output_path: Path) -> str:
    r0 = result["baseline"]["revenue"]
    order_eff = result["order_effect"]
    aov_eff = result["aov_effect"]
    r1 = result["target"]["revenue"]

    labels = ["Prior 8w Mean", "Order Count Effect", "AOV Effect", "Target Week"]
    heights = [r0, abs(order_eff), abs(aov_eff), r1]
    bottoms = [
        0.0,
        r0 if order_eff >= 0 else r0 + order_eff,
        (r0 + order_eff) if aov_eff >= 0 else (r0 + order_eff + aov_eff),
        0.0,
    ]
    colors = [
        "#5c85b8",
        "#27ae60" if order_eff >= 0 else "#c0392b",
        "#27ae60" if aov_eff >= 0 else "#c0392b",
        "#34495e",
    ]
    text_vals = [
        f"{r0:,.0f}",
        f"{order_eff:+,.0f}",
        f"{aov_eff:+,.0f}",
        f"{r1:,.0f}",
    ]

    fig, ax = plt.subplots(figsize=(9.0, 5.0))
    bars = ax.bar(labels, heights, bottom=bottoms, color=colors, width=0.55)
    for bar, btm, h, txt in zip(bars, bottoms, heights, text_vals):
        ax.text(
            bar.get_x() + bar.get_width() / 2,
            btm + h + max(r0, r1) * 0.015,
            txt,
            ha="center",
            va="bottom",
            fontsize=9,
            fontweight="bold",
        )

    title = (
        f"Revenue Change Split for {result['target_week']} "
        f"(total={result['total_change']:+,.2f} BRL)"
    )
    ax.set_title(title)
    ax.set_ylabel("Revenue (BRL)")
    ax.set_ylim(0, max(r0, r1, r0 + order_eff) * 1.16)
    ax.yaxis.set_major_formatter(plt.FuncFormatter(lambda x, _: f"{x:,.0f}"))
    ax.grid(axis="y", linestyle="--", alpha=0.35)
    fig.tight_layout()
    fig.savefig(output_path, dpi=150)
    plt.close(fig)
    return title


def _plot_drill_down(
    result: dict[str, Any], output_path: Path, metric: str = "change"
) -> str:
    rows = (
        result["by_excess_change"]
        if metric == "excess_change"
        else result["by_actual_change"]
    )
    # Reverse so the largest-magnitude row sits at the top of the horizontal chart.
    rows_plot = list(reversed(rows))
    labels = [r["segment"] for r in rows_plot]
    values = [r[metric] for r in rows_plot]
    colors = ["#27ae60" if v >= 0 else "#c0392b" for v in values]

    fig, ax = plt.subplots(figsize=(10.0, max(4.5, 0.42 * len(labels) + 1.5)))
    ax.barh(labels, values, color=colors)
    ax.axvline(0, color="#333333", linewidth=0.9)

    metric_label = "Excess Change (BRL)" if metric == "excess_change" else "Revenue Change (BRL)"
    title = (
        f"Drill-Down by {result['dimension']} — {result['target_week']} ({metric_label})"
    )
    ax.set_title(title)
    ax.set_xlabel(metric_label)
    ax.xaxis.set_major_formatter(plt.FuncFormatter(lambda x, _: f"{x:,.0f}"))
    ax.grid(axis="x", linestyle="--", alpha=0.35)
    fig.tight_layout()
    fig.savefig(output_path, dpi=150)
    plt.close(fig)
    return title


def make_chart(
    result: dict[str, Any],
    output_path: str | Path,
    metric: str = "change",
) -> dict[str, Any]:
    """Save a PNG chart from a `compare_periods`, `split_metric`, or `drill_down` result."""
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    tool = result.get("tool")

    if tool == "compare_periods":
        title = _plot_compare_periods(result, out)
        chart_type = "compare_periods_bar"
    elif tool == "split_metric":
        title = _plot_split_metric(result, out)
        chart_type = "split_metric_waterfall"
    elif tool == "drill_down":
        title = _plot_drill_down(result, out, metric=metric)
        chart_type = f"drill_down_{metric}_barh"
    else:
        raise ValueError(
            f"Unsupported tool result for charting: '{tool}'"
        )

    return {
        "tool": "make_chart",
        "chart_type": chart_type,
        "title": title,
        "output_path": str(out),
        "source_tool": tool,
    }
