# Metric Definitions (Stage 2)

All numbers below are computed directly by `src/revenue.py` using DuckDB (`data/olist.duckdb`) and independently verified against the raw CSV files in `data/raw/` using pandas (`tests/test_revenue.py`).

## 1. Core Definitions

| Metric | Definition |
| --- | --- |
| **Revenue** | `SUM(order_items.price)` grouped by `orders.order_purchase_timestamp` date (Monday-start weeks via `DATE_TRUNC('week', order_purchase_timestamp)`). Excludes `freight_value` and excludes orders with `order_status` in `('canceled', 'unavailable')`. |
| **Orders** | Count of distinct `order_id`s that have a valid status (`NOT IN ('canceled', 'unavailable')`) **and** at least one row in `order_items` (`has_items = TRUE`). |
| **Average Order Value (AOV)** | `Revenue / Orders` for the same set of valid orders with items. |
| **Analysis Window** | **`2017-01-23` through `2018-08-19`** inclusive (**82 full Monday–Sunday weeks**), per Stage 1 (`docs/data_notes.md`). |

### Rationale for Each Choice
- **Item `price` only (excluding `freight_value`):** Shipping is a pass-through logistics fee that varies by customer distance and package weight rather than merchandise sales. Keeping `freight_value` in a separate column lets later stages inspect shipping effects without mixing them into product revenue.
- **Purchase date (`order_purchase_timestamp`):** Ties revenue to when customers placed orders, matching the weekly operating series in Stage 1 and avoiding missing timestamps present in approval/delivery columns.
- **Excluding `canceled` and `unavailable`:** These orders did not fulfill and should not be counted as realized revenue.
- **Requiring `has_items = TRUE` for `orders` and `AOV`:** An order with zero rows in `order_items` contributes `0.00` to revenue and has no product line items. Counting it in the denominator would artificially lower AOV.
- **Window `2017-01-23` to `2018-08-19`:** Removes the sparse late-2016/early-January ramp-up and the post-`2018-08-20` collection cutoff.

## 2. Reusable Order-Level View (`order_revenue`)

Created by `create_order_revenue_view()` in `src/revenue.py`. All later stages should query `order_revenue` instead of joining raw one-to-many tables directly.

- **Grain:** Exactly **1 row per `order_id`** (**99,441 rows**, 0 duplicates).
- **Anti-double-counting rule:** `order_items` is aggregated to `order_id` in a CTE (`items_by_order`) *before* `LEFT JOIN`ing to `orders` and `customers` (which is 1:1 on `customer_id`).
- **Key columns:**
  - `order_id`, `order_purchase_timestamp`, `order_purchase_date`, `week_start` (Monday-start)
  - `order_status`, `customer_id`, `customer_unique_id`, `customer_state`
  - `item_count`, `item_revenue` (`SUM(price)`), `freight_value` (`SUM(freight_value)`)
  - `has_items` (`item_count > 0`)
  - `is_valid_status` (`order_status NOT IN ('canceled', 'unavailable')`)
  - `is_in_analysis_window` (`order_purchase_date BETWEEN DATE '2017-01-23' AND DATE '2018-08-19'`)
  - `is_valid_revenue_order` (`is_valid_status AND has_items`)

## 3. Exclusion Reconciliation (Fixed Order)

Freight is reported first as a separate reference line because the revenue baseline starts from `SUM(order_items.price)`. Each subsequent exclusion is applied in a fixed order so that the numbers subtract cleanly to the exact final revenue (`0.000000` rounding difference).

| Step | Orders | Amount (BRL) | Share of All-Orders Price |
| --- | ---: | ---: | ---: |
| *Reference: all orders `price + freight_value`* | *99,441* | *15,843,553.24* | — |
| *Less: `freight_value` (all orders, excluded upfront)* | *—* | *-2,251,909.54* | — |
| **Baseline: all orders `SUM(price)`** | **99,441** | **13,591,643.70** | **100.00%** |
| 1. Minus `canceled` orders | 625 | -95,235.27 | -0.70% |
| 2. Minus `unavailable` orders | 609 | -2,007.69 | -0.01% |
| 3. Minus valid-status orders outside `2017-01-23`..`2018-08-19` | 1,790 | -222,280.87 | -1.64% |
| **Final revenue (in window, valid status)** | **96,412** *(with items)* | **13,272,119.87** | **97.65%** |

- Check: `13,591,643.70 - 95,235.27 - 2,007.69 - 222,280.87 = 13,272,119.87` (diff = `0.000000`).
- Freight excluded within the final revenue orders (`2017-01-23`..`2018-08-19`, valid status with items): **2,205,944.77 BRL**.

### Valid Orders With No Items
Across the **entire dataset**, **8** valid-status orders have zero rows in `order_items`; **5** of them fall inside the analysis window (`2017-01-23`..`2018-08-19`):

| `order_status` | All Dates | Inside Analysis Window |
| --- | ---: | ---: |
| `created` | 5 | 5 |
| `invoiced` | 2 | 0 |
| `shipped` | 1 | 0 |
| **Total** | **8** | **5** |

Because `is_valid_revenue_order` requires `has_items = TRUE`, these 5 orders are excluded from `orders` and `AOV` inside the window (`96,417 - 5 = 96,412` revenue orders).

## 4. Weekly Revenue Series (`docs/weekly_revenue.csv`)

- **Range:** `2017-01-23` to `2018-08-19` (**82 complete Monday–Sunday weeks**, no gaps, no zero-revenue weeks).
- **Total revenue:** **13,272,119.87 BRL**
- **Total orders:** **96,412**
- **Overall AOV:** **137.66 BRL**

![Olist Weekly Revenue](weekly_revenue.png)

## 5. Three Suggested Unusual Weeks

Each week (starting from week 9 of the series) is compared with the **median** and **spread** (`MAD` and `IQR`) of the **previous 8 weeks** using the robust z-score:

$$\text{score} = \frac{\text{revenue} - \text{median}_{8\text{w}}}{1.4826 \times \text{MAD}_{8\text{w}}}$$

The factor `1.4826` scales the median absolute deviation (`MAD`) to be comparable to a standard deviation under normality. Below are the top 3 unusual weeks selected by `|score|`, including a major drop:

| Week (`Mon..Sun`) | Revenue (BRL) | Orders | AOV (BRL) | Prior 8w Median (BRL) | Prior 8w MAD (BRL) | `1.4826 × MAD` | Prior 8w IQR (BRL) | Diff vs. Median | Score | Context Note |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| **`2017-11-20`..`2017-11-26`** | 405,241.17 | 2,972 | 136.35 | 149,602.96 | 7,596.72 | 11,262.90 | 16,509.41 | +255,638.21 (+170.88%) | **+22.70** | **Spike:** Black Friday week (Nov 24, 2017). Order volume nearly tripled while AOV stayed near the series average. |
| **`2018-05-07`..`2018-05-13`** | 293,731.41 | 1,971 | 149.03 | 230,493.59 | 4,990.29 | 7,398.60 | 10,349.32 | +63,237.82 (+27.44%) | **+8.55** | **Spike:** Mother's Day week in Brazil (*Dia das Mães*, Sunday May 13, 2018). Both orders and AOV rose above recent weeks. |
| **`2018-05-21`..`2018-05-27`** | 133,584.72 | 946 | 141.21 | 235,357.27 | 9,730.72 | 14,426.76 | 19,039.73 | -101,772.55 (-43.24%) | **-7.05** | **Drop:** Late-May 2018 sharp drop in order count (coincides with the nationwide truckers' strike in Brazil; root-cause checks in later stages should verify whether this was platform-wide or concentrated in specific states/categories). |

### Interpretation Caveat: Growth Trend vs. Unusual Spikes
Because the score compares each week against the **previous 8 weeks** without detrending, **steady upward growth can make normal rises look unusually high** — especially when the prior 8 weeks were flat and had a small `MAD` (which shrinks the denominator and amplifies the score). For example, positive weeks like `2017-08-28` (`+6.65`) and `2017-05-15` (`+5.17`) stand out partly because the platform was growing rapidly through 2017. Black Friday (`2017-11-20`) and Mother's Day (`2018-05-07`) are genuine calendar-driven spikes on top of that trend, and the late-May 2018 drop (`2018-05-21`) is clearly outside recent variation in the opposite direction.
