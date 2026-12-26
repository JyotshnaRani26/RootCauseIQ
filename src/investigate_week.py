"""Investigate a target week (default: 2018-05-21) using Stage 3 analysis tools."""

from pathlib import Path
import duckdb

from src.config import PCT_CHANGE_THRESHOLD, ROBUST_SCORE_THRESHOLD
from src.load_data import DB_PATH
from src.tools import (
    check_data,
    compare_periods,
    drill_down,
    evaluate_all_weeks,
    make_chart,
    split_metric,
)

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CHARTS_DIR = PROJECT_ROOT / "docs" / "stage3"
DEFAULT_TARGET_WEEK = "2018-05-21"


def _fmt_pct(val: float | None) -> str:
    return "n/a" if val is None else f"{val:+.2f}%"


def _print_drill_table(title: str, rows: list[dict]) -> None:
    print(f"  {title}:")
    print(
        f"    {'Segment':<28} {'Base (BRL)':>11} {'Target':>11} "
        f"{'Change':>11} {'% Chg':>8} {'BaseShr':>7} {'Excess':>11}"
    )
    for r in rows:
        seg = r["segment"]
        if len(seg) > 27:
            seg = seg[:24] + "..."
        print(
            f"    {seg:<28} {r['baseline_revenue']:>11,.2f} {r['target_revenue']:>11,.2f} "
            f"{r['change']:>+11,.2f} {_fmt_pct(r['pct_change']):>8} "
            f"{r['baseline_share'] * 100:>6.1f}% {r['excess_change']:>+11,.2f}"
        )


def investigate_week(
    target_week: str = DEFAULT_TARGET_WEEK,
    db_path: Path = DB_PATH,
    charts_dir: Path = CHARTS_DIR,
) -> None:
    charts_dir.mkdir(parents=True, exist_ok=True)

    with duckdb.connect(str(db_path), read_only=True) as con:
        print(f"=== STAGE 3 INVESTIGATION: WEEK {target_week} ===")
        print(
            f"Provisional thresholds: |robust_score| >= {ROBUST_SCORE_THRESHOLD} "
            f"AND |pct_diff_vs_median| >= {PCT_CHANGE_THRESHOLD:.1f}%"
        )

        # 1. All flagged weeks across the analysis window
        all_weeks = evaluate_all_weeks(con)
        print("\n--- FLAGGED WEEKS SUMMARY ---")
        print(
            f"Total weeks: {all_weeks['total_weeks']} | "
            f"Scored weeks: {all_weeks['scored_weeks_count']} | "
            f"Flagged weeks: {all_weeks['flagged_count']}"
        )
        for w in all_weeks["flagged_weeks"]:
            print(
                f"  {w['target_week']} ({w['direction']}): "
                f"rev={w['target_revenue']:>10,.2f} | "
                f"vs med={w['diff_vs_median']:>+10,.2f} ({_fmt_pct(w['pct_diff_vs_median'])}) | "
                f"vs mean={w['diff_vs_mean']:>+10,.2f} ({_fmt_pct(w['pct_diff_vs_mean'])}) | "
                f"score={w['robust_score']:>+6.2f}"
            )

        # 2. Data quality check
        dq = check_data(con)
        print("\n--- 1. DATA QUALITY CHECK ---")
        print(
            f"Window: {dq['start_date']}..{dq['end_date']} "
            f"({dq['total_calendar_days']} days) | "
            f"Missing days: {dq['missing_days_count']}"
        )
        if dq["missing_days"]:
            print(f"  Missing dates: {', '.join(dq['missing_days'])}")
        print(f"Tables with key duplicates:   {dq['tables_with_key_duplicates'] or 'none'}")
        print(f"Tables with exact duplicates: {dq['tables_with_exact_duplicates'] or 'none'}")

        # 3. Period comparison
        cmp_res = compare_periods(con, target_week)
        print("\n--- 2. COMPARE PERIODS ---")
        print(
            f"Target week: {cmp_res['target_week']}..{cmp_res['target_week_end']} | "
            f"Baseline: {cmp_res['baseline_start']}..{cmp_res['baseline_end']}"
        )
        print(
            f"Target revenue: {cmp_res['target_revenue']:,.2f} BRL | "
            f"Orders: {cmp_res['target_orders']:,} | AOV: {cmp_res['target_aov']:,.2f} BRL"
        )
        print(
            f"Vs prior 8w MEDIAN ({cmp_res['prior_8w_median']:,.2f}): "
            f"{cmp_res['diff_vs_median']:+,.2f} BRL ({_fmt_pct(cmp_res['pct_diff_vs_median'])})"
        )
        print(
            f"Vs prior 8w MEAN   ({cmp_res['prior_8w_mean']:,.2f}): "
            f"{cmp_res['diff_vs_mean']:+,.2f} BRL ({_fmt_pct(cmp_res['pct_diff_vs_mean'])})"
        )
        print(
            f"Prior 8w MAD: {cmp_res['prior_8w_mad']:,.2f} | "
            f"1.4826*MAD: {cmp_res['prior_8w_scaled_mad']:,.2f} | "
            f"Robust score: {cmp_res['robust_score']:+.2f}"
        )
        print(
            f"Flagged unusual: {cmp_res['is_unusual']} "
            f"(score pass={cmp_res['passes_score_threshold']}, pct pass={cmp_res['passes_pct_threshold']})"
        )

        cmp_chart = make_chart(cmp_res, charts_dir / f"{target_week}_compare.png")
        print(f"Saved chart: {cmp_chart['output_path']}")

        # 4. Split metric
        split_res = split_metric(con, target_week)
        print("\n--- 3. SPLIT METRIC (EXACT SYMMETRIC) ---")
        print(
            f"Baseline 8w mean: rev={split_res['baseline']['revenue']:,.2f} | "
            f"orders={split_res['baseline']['orders']:,.2f} | "
            f"aov={split_res['baseline']['aov']:,.2f}"
        )
        print(
            f"Target week:      rev={split_res['target']['revenue']:,.2f} | "
            f"orders={split_res['target']['orders']:,.0f} | "
            f"aov={split_res['target']['aov']:,.2f}"
        )
        print(f"Total change:  {split_res['total_change']:+,.2f} BRL ({_fmt_pct(split_res['total_pct_change'])})")
        print(
            f"Order effect:  {split_res['order_effect']:+,.2f} BRL "
            f"({split_res['order_effect_share_pct']:.1f}% of change)"
        )
        print(
            f"AOV effect:    {split_res['aov_effect']:+,.2f} BRL "
            f"({split_res['aov_effect_share_pct']:.1f}% of change)"
        )
        print(f"Recon diff:    {split_res['reconciliation_diff']:+.10f}")

        split_chart = make_chart(split_res, charts_dir / f"{target_week}_split.png")
        print(f"Saved chart: {split_chart['output_path']}")

        # 5. Drill-downs across all 4 dimensions
        print("\n--- 4. DRILL-DOWNS ---")
        for dim in ("category", "customer_state", "seller", "payment_type"):
            dd = drill_down(con, target_week, dimension=dim, top_n=8)
            print(
                f"\nDimension: {dim} ({dd['total_segments']} segments) | "
                f"total_change={dd['total_change']:+,.2f} | "
                f"change_diff={dd['reconciliation_diff']:+.10f} | "
                f"sum_excess={dd['sum_excess_change']:+.10f}"
            )
            _print_drill_table("Ranked by actual change (tail grouped into 'other')", dd["by_actual_change"])
            _print_drill_table("Ranked by excess change (tail grouped into 'other')", dd["by_excess_change"])

            chg_chart = make_chart(
                dd, charts_dir / f"{target_week}_drill_{dim}_change.png", metric="change"
            )
            exc_chart = make_chart(
                dd, charts_dir / f"{target_week}_drill_{dim}_excess.png", metric="excess_change"
            )
            print(f"  Saved charts: {chg_chart['output_path']}, {exc_chart['output_path']}")


if __name__ == "__main__":
    investigate_week()
