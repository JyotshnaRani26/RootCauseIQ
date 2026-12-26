"""Stage 2: Reusable order-level revenue view, weekly series, and unusual weeks."""

from pathlib import Path
import duckdb
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

from src.load_data import DB_PATH

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DOCS_DIR = PROJECT_ROOT / "docs"
WEEKLY_REVENUE_CSV = DOCS_DIR / "weekly_revenue.csv"
WEEKLY_REVENUE_PLOT = DOCS_DIR / "weekly_revenue.png"

ANALYSIS_START = "2017-01-23"
ANALYSIS_END = "2018-08-19"
EXCLUDED_STATUSES = ("canceled", "unavailable")
MAD_SCALE = 1.4826
ROLLING_WINDOW = 8


def create_order_revenue_view(
    con: duckdb.DuckDBPyConnection,
    start_date: str = ANALYSIS_START,
    end_date: str = ANALYSIS_END,
) -> None:
    """Create the reusable order-level view `order_revenue` with no double counting.

    Each one-to-many table (`order_items`) is aggregated to `order_id` before
    joining to `orders` and `customers` (which is 1:1 on `customer_id`).
    """
    sql = f"""
    CREATE OR REPLACE VIEW order_revenue AS
    WITH items_by_order AS (
        SELECT
            order_id,
            COUNT(*) AS item_count,
            COALESCE(SUM(price), 0.0) AS item_revenue,
            COALESCE(SUM(freight_value), 0.0) AS freight_value
        FROM order_items
        GROUP BY order_id
    )
    SELECT
        o.order_id,
        o.order_purchase_timestamp,
        CAST(o.order_purchase_timestamp AS DATE) AS order_purchase_date,
        DATE_TRUNC('week', o.order_purchase_timestamp)::DATE AS week_start,
        o.order_status,
        o.customer_id,
        c.customer_unique_id,
        c.customer_state,
        COALESCE(i.item_count, 0) AS item_count,
        COALESCE(i.item_revenue, 0.0) AS item_revenue,
        COALESCE(i.freight_value, 0.0) AS freight_value,
        (i.order_id IS NOT NULL) AS has_items,
        (o.order_status NOT IN ('canceled', 'unavailable')) AS is_valid_status,
        (CAST(o.order_purchase_timestamp AS DATE)
            BETWEEN DATE '{start_date}' AND DATE '{end_date}') AS is_in_analysis_window,
        (
            o.order_status NOT IN ('canceled', 'unavailable')
            AND i.order_id IS NOT NULL
        ) AS is_valid_revenue_order
    FROM orders o
    LEFT JOIN items_by_order i
        ON o.order_id = i.order_id
    LEFT JOIN customers c
        ON o.customer_id = c.customer_id
    """
    con.execute(sql)


def compute_exclusion_reconciliation(
    con: duckdb.DuckDBPyConnection,
    start_date: str = ANALYSIS_START,
    end_date: str = ANALYSIS_END,
) -> dict:
    """Compute revenue and order counts removed by exclusions in a fixed order.

    Fixed order from all-orders item price to final revenue:
      1. Baseline: all orders SUM(price) (freight excluded separately)
      2. Remove status = 'canceled'
      3. Remove status = 'unavailable'
      4. Remove orders outside [start_date, end_date]
    """
    query = """
    SELECT
        -- Gross reference (including freight)
        COUNT(*) AS all_orders,
        COALESCE(SUM(item_revenue + freight_value), 0.0) AS all_price_plus_freight,
        COALESCE(SUM(freight_value), 0.0) AS all_freight,
        COALESCE(SUM(item_revenue), 0.0) AS all_price,

        -- Step 1: canceled orders
        COUNT(*) FILTER (WHERE order_status = 'canceled') AS canceled_orders,
        COALESCE(SUM(item_revenue) FILTER (WHERE order_status = 'canceled'), 0.0) AS canceled_price,

        -- Step 2: unavailable orders
        COUNT(*) FILTER (WHERE order_status = 'unavailable') AS unavailable_orders,
        COALESCE(SUM(item_revenue) FILTER (WHERE order_status = 'unavailable'), 0.0) AS unavailable_price,

        -- Step 3: remaining valid-status orders outside analysis window
        COUNT(*) FILTER (
            WHERE is_valid_status AND NOT is_in_analysis_window
        ) AS out_of_window_valid_orders,
        COALESCE(SUM(item_revenue) FILTER (
            WHERE is_valid_status AND NOT is_in_analysis_window
        ), 0.0) AS out_of_window_valid_price,

        -- Final: valid status and inside analysis window
        COUNT(*) FILTER (
            WHERE is_valid_status AND is_in_analysis_window
        ) AS final_valid_orders_all,
        COUNT(*) FILTER (
            WHERE is_valid_status AND is_in_analysis_window AND NOT has_items
        ) AS final_valid_orders_no_items,
        COUNT(*) FILTER (
            WHERE is_valid_revenue_order AND is_in_analysis_window
        ) AS final_revenue_orders,
        COALESCE(SUM(item_revenue) FILTER (
            WHERE is_valid_revenue_order AND is_in_analysis_window
        ), 0.0) AS final_revenue,
        COALESCE(SUM(freight_value) FILTER (
            WHERE is_valid_revenue_order AND is_in_analysis_window
        ), 0.0) AS final_freight_excluded,

        -- Valid status without items across entire dataset
        COUNT(*) FILTER (
            WHERE is_valid_status AND NOT has_items
        ) AS all_valid_orders_no_items
    FROM order_revenue
    """
    row = con.execute(query).fetchone()
    cols = [desc[0] for desc in con.description]
    result = dict(zip(cols, row))

    # Also break down valid orders with no items by status.
    no_items_rows = con.execute("""
        SELECT
            order_status,
            COUNT(*) AS all_no_items,
            COUNT(*) FILTER (WHERE is_in_analysis_window) AS window_no_items
        FROM order_revenue
        WHERE is_valid_status AND NOT has_items
        GROUP BY order_status
        ORDER BY all_no_items DESC, order_status
    """).fetchall()
    result["valid_no_items_by_status"] = [
        {"order_status": s, "all_count": a, "window_count": w}
        for s, a, w in no_items_rows
    ]
    result["start_date"] = start_date
    result["end_date"] = end_date
    return result


def build_weekly_revenue_df(
    con: duckdb.DuckDBPyConnection,
    start_date: str = ANALYSIS_START,
    end_date: str = ANALYSIS_END,
) -> pd.DataFrame:
    """Return the weekly revenue series (revenue, orders, aov) over full Monday-Sunday weeks."""
    query = f"""
    WITH spine AS (
        SELECT
            gs.week_start::DATE AS week_start,
            (gs.week_start::DATE + INTERVAL 6 DAY)::DATE AS week_end
        FROM GENERATE_SERIES(
            DATE '{start_date}',
            DATE '{end_date}' - INTERVAL 6 DAY,
            INTERVAL 7 DAY
        ) AS gs(week_start)
    ),
    weekly AS (
        SELECT
            week_start,
            COALESCE(SUM(item_revenue), 0.0) AS revenue,
            COUNT(*) AS orders
        FROM order_revenue
        WHERE is_valid_revenue_order
          AND is_in_analysis_window
        GROUP BY week_start
    )
    SELECT
        s.week_start,
        s.week_end,
        ROUND(COALESCE(w.revenue, 0.0), 2) AS revenue,
        COALESCE(w.orders, 0) AS orders,
        CASE
            WHEN COALESCE(w.orders, 0) > 0
            THEN ROUND(COALESCE(w.revenue, 0.0) / w.orders, 2)
            ELSE NULL
        END AS aov
    FROM spine s
    LEFT JOIN weekly w USING (week_start)
    ORDER BY s.week_start
    """
    df = con.execute(query).df()
    df["week_start"] = pd.to_datetime(df["week_start"])
    df["week_end"] = pd.to_datetime(df["week_end"])
    return df


def add_rolling_stats(weekly_df: pd.DataFrame, window: int = ROLLING_WINDOW) -> pd.DataFrame:
    """Add prior-N-week median, MAD, scaled MAD, and robust z-score columns."""
    df = weekly_df.copy().sort_values("week_start").reset_index(drop=True)
    prior_median = []
    prior_mad = []
    prior_scaled_mad = []
    prior_iqr = []
    diff_from_median = []
    pct_diff_from_median = []
    score = []

    revs = df["revenue"].to_numpy(dtype=float)
    for i in range(len(df)):
        if i < window:
            prior_median.append(np.nan)
            prior_mad.append(np.nan)
            prior_scaled_mad.append(np.nan)
            prior_iqr.append(np.nan)
            diff_from_median.append(np.nan)
            pct_diff_from_median.append(np.nan)
            score.append(np.nan)
            continue

        hist = revs[i - window : i]
        med = float(np.median(hist))
        mad = float(np.median(np.abs(hist - med)))
        scaled_mad = MAD_SCALE * mad
        iqr = float(np.percentile(hist, 75) - np.percentile(hist, 25))
        diff = float(revs[i] - med)
        pct = float((diff / med) * 100.0) if med != 0 else np.nan
        sc = float(diff / scaled_mad) if scaled_mad > 0 else np.nan

        prior_median.append(round(med, 2))
        prior_mad.append(round(mad, 2))
        prior_scaled_mad.append(round(scaled_mad, 2))
        prior_iqr.append(round(iqr, 2))
        diff_from_median.append(round(diff, 2))
        pct_diff_from_median.append(round(pct, 2))
        score.append(round(sc, 2) if not np.isnan(sc) else np.nan)

    df["prior_8w_median"] = prior_median
    df["prior_8w_mad"] = prior_mad
    df["prior_8w_scaled_mad"] = prior_scaled_mad
    df["prior_8w_iqr"] = prior_iqr
    df["diff_from_median"] = diff_from_median
    df["pct_diff_from_median"] = pct_diff_from_median
    df["score"] = score
    return df


def select_unusual_weeks(stats_df: pd.DataFrame, top_n: int = 3) -> pd.DataFrame:
    """Pick the top unusual weeks by |score|, ensuring at least one drop (score < 0)."""
    scored = stats_df.dropna(subset=["score"]).copy()
    scored["abs_score"] = scored["score"].abs()
    ranked = scored.sort_values("abs_score", ascending=False)

    chosen = ranked.head(top_n).copy()
    if (chosen["score"] < 0).sum() == 0:
        drops = ranked[ranked["score"] < 0]
        if not drops.empty:
            chosen = pd.concat([chosen.head(top_n - 1), drops.head(1)], ignore_index=True)

    return chosen.sort_values("week_start").reset_index(drop=True)


def plot_weekly_revenue(
    stats_df: pd.DataFrame,
    unusual_df: pd.DataFrame,
    output_path: Path = WEEKLY_REVENUE_PLOT,
) -> None:
    """Save a weekly revenue plot with prior 8-week median and 3 unusual weeks annotated."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    fig, ax = plt.subplots(figsize=(13.5, 6.0))

    ax.plot(
        stats_df["week_start"],
        stats_df["revenue"],
        color="#2c6eb2",
        linewidth=1.8,
        label="Weekly revenue (BRL)",
        zorder=2,
    )
    ax.plot(
        stats_df["week_start"],
        stats_df["prior_8w_median"],
        color="#7f8c8d",
        linewidth=1.4,
        linestyle="--",
        label="Prior 8-week median",
        zorder=1,
    )

    spikes = unusual_df[unusual_df["score"] >= 0]
    drops = unusual_df[unusual_df["score"] < 0]

    if not spikes.empty:
        ax.scatter(
            spikes["week_start"],
            spikes["revenue"],
            color="#d95f02",
            s=75,
            zorder=4,
            label="Unusual spike",
        )
    if not drops.empty:
        ax.scatter(
            drops["week_start"],
            drops["revenue"],
            color="#c0392b",
            s=75,
            zorder=4,
            label="Unusual drop",
        )

    for idx, row in unusual_df.iterrows():
        wk_label = row["week_start"].strftime("%Y-%m-%d")
        sign = "+" if row["score"] >= 0 else ""
        label = f"{wk_label}\nR$ {row['revenue']:,.0f} (score {sign}{row['score']:.2f})"
        offset_y = 14 if row["score"] >= 0 else -34
        offset_x = 0
        ha = "center"
        if wk_label == "2017-11-20":
            offset_x = 16
            offset_y = -6
            ha = "left"
        elif idx == len(unusual_df) - 1 and row["week_start"].year == 2018:
            offset_x = -25
        ax.annotate(
            label,
            xy=(row["week_start"], row["revenue"]),
            xytext=(offset_x, offset_y),
            textcoords="offset points",
            ha=ha,
            fontsize=8.2,
            fontweight="bold",
            color="#8e2d00" if row["score"] >= 0 else "#922b21",
            bbox=dict(boxstyle="round,pad=0.25", fc="white", ec="#cccccc", alpha=0.9),
            arrowprops=dict(arrowstyle="->", color="#666666", lw=0.8),
        )

    y_max = stats_df["revenue"].max() * 1.12
    ax.set_ylim(top=y_max)

    ax.set_title("Olist Weekly Revenue (2017-01-23 to 2018-08-19, Excluding Freight, Canceled & Unavailable)")
    ax.set_xlabel("Week Start Date (Monday)")
    ax.set_ylabel("Revenue (BRL)")
    ax.yaxis.set_major_formatter(plt.FuncFormatter(lambda x, _: f"{x:,.0f}"))
    ax.grid(axis="y", linestyle="--", alpha=0.4)
    ax.legend(loc="upper left")
    fig.tight_layout()
    fig.savefig(output_path, dpi=150)
    plt.close(fig)


def run_stage2(db_path: Path = DB_PATH) -> None:
    """Create the view, export CSV & plot, and print reconciliation + unusual weeks."""
    with duckdb.connect(str(db_path)) as con:
        create_order_revenue_view(con)
        rec = compute_exclusion_reconciliation(con)
        weekly_df = build_weekly_revenue_df(con)

        stats_df = add_rolling_stats(weekly_df)
        unusual_df = select_unusual_weeks(stats_df, top_n=3)

        DOCS_DIR.mkdir(parents=True, exist_ok=True)
        weekly_df.to_csv(WEEKLY_REVENUE_CSV, index=False)
        plot_weekly_revenue(stats_df, unusual_df)

        print("=== EXCLUSION RECONCILIATION (FIXED ORDER) ===")
        print(f"All orders price + freight:    {rec['all_price_plus_freight']:>14,.2f} BRL ({rec['all_orders']:,} orders)")
        print(f"  Minus freight (all orders): -{rec['all_freight']:>14,.2f} BRL")
        print(f"Baseline: all orders price:    {rec['all_price']:>14,.2f} BRL")
        print(f"  1. Minus canceled:          -{rec['canceled_price']:>14,.2f} BRL ({rec['canceled_orders']:,} orders)")
        print(f"  2. Minus unavailable:       -{rec['unavailable_price']:>14,.2f} BRL ({rec['unavailable_orders']:,} orders)")
        print(f"  3. Minus outside window:    -{rec['out_of_window_valid_price']:>14,.2f} BRL ({rec['out_of_window_valid_orders']:,} valid orders)")
        computed_final = (
            rec["all_price"]
            - rec["canceled_price"]
            - rec["unavailable_price"]
            - rec["out_of_window_valid_price"]
        )
        print(f"Final revenue (check):         {computed_final:>14,.2f} BRL")
        print(f"Final revenue (query):         {rec['final_revenue']:>14,.2f} BRL ({rec['final_revenue_orders']:,} revenue orders)")
        print(f"Diff (check - query):          {computed_final - rec['final_revenue']:>14,.6f} BRL")
        print(f"Final window freight excluded: {rec['final_freight_excluded']:>14,.2f} BRL")

        print("\n=== VALID ORDERS WITH NO ITEMS ===")
        print(f"All dates: {rec['all_valid_orders_no_items']:,} valid orders without items")
        print(f"In window: {rec['final_valid_orders_no_items']:,} valid orders without items")
        for item in rec["valid_no_items_by_status"]:
            print(f"  {item['order_status']}: {item['all_count']:,} total | {item['window_count']:,} in window")

        print("\n=== WEEKLY SERIES SUMMARY ===")
        print(f"Weeks: {len(weekly_df)} ({weekly_df['week_start'].min().date()} to {weekly_df['week_end'].max().date()})")
        print(f"Total revenue: {weekly_df['revenue'].sum():,.2f} BRL")
        print(f"Total orders:  {weekly_df['orders'].sum():,}")
        print(f"Overall AOV:   {weekly_df['revenue'].sum() / weekly_df['orders'].sum():,.2f} BRL")

        print("\n=== TOP 5 SPIKES BY ROBUST SCORE ===")
        for _, r in stats_df.dropna(subset=["score"]).sort_values("score", ascending=False).head(5).iterrows():
            print(
                f"  {r['week_start'].date()}..{r['week_end'].date()} | "
                f"rev={r['revenue']:>10,.2f} | med={r['prior_8w_median']:>10,.2f} | "
                f"mad={r['prior_8w_mad']:>9,.2f} | score={r['score']:>+6.2f}"
            )

        print("\n=== TOP 5 DROPS BY ROBUST SCORE ===")
        for _, r in stats_df.dropna(subset=["score"]).sort_values("score", ascending=True).head(5).iterrows():
            print(
                f"  {r['week_start'].date()}..{r['week_end'].date()} | "
                f"rev={r['revenue']:>10,.2f} | med={r['prior_8w_median']:>10,.2f} | "
                f"mad={r['prior_8w_mad']:>9,.2f} | score={r['score']:>+6.2f}"
            )

        print("\n=== SELECTED 3 UNUSUAL WEEKS ===")
        for _, r in unusual_df.iterrows():
            print(
                f"  {r['week_start'].date()}..{r['week_end'].date()} | "
                f"rev={r['revenue']:>10,.2f} | orders={int(r['orders']):>4,} | aov={r['aov']:>6,.2f} | "
                f"prior_8w_med={r['prior_8w_median']:>10,.2f} | prior_8w_mad={r['prior_8w_mad']:>9,.2f} | "
                f"1.4826*MAD={r['prior_8w_scaled_mad']:>9,.2f} | IQR={r['prior_8w_iqr']:>9,.2f} | "
                f"diff={r['diff_from_median']:>+10,.2f} ({r['pct_diff_from_median']:>+6.2f}%) | "
                f"score={r['score']:>+6.2f}"
            )

        print(f"\nSaved {WEEKLY_REVENUE_CSV}")
        print(f"Saved {WEEKLY_REVENUE_PLOT}")


if __name__ == "__main__":
    run_stage2()
