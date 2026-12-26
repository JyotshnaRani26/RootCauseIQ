# Olist Dataset Notes (Stage 1 Audit)

All numbers below were computed directly in DuckDB (`data/olist.duckdb`) using `src/audit_data.py` after loading the 9 raw CSV files from `data/raw/` with `src/load_data.py`.

## 1. Table Inventory, Grain, Keys, Missing Values, and Duplicates

Duplicates are measured against each table's real business key (excess rows beyond distinct key combinations, plus exact full-row duplicates).

| Table | Grain (1 row =) | Real Key | Row Count | Key Duplicates (excess rows) | Exact Row Duplicates | Missing Values (`NULL`) |
| --- | --- | --- | ---: | ---: | ---: | --- |
| `orders` | One order | `order_id` | 99,441 | 0 | 0 | `order_approved_at`: 160; `order_delivered_carrier_date`: 1,783; `order_delivered_customer_date`: 2,965 |
| `order_items` | One line item within an order | `(order_id, order_item_id)` | 112,650 | 0 | 0 | None |
| `order_payments` | One payment transaction for an order | `(order_id, payment_sequential)` | 103,886 | 0 | 0 | None |
| `order_reviews` | One review linked to an order | `(review_id, order_id)` | 99,224 | 0 | 0 | `review_comment_title`: 87,656; `review_comment_message`: 58,247 |
| `customers` | One customer record per order | `customer_id` | 99,441 | 0 | 0 | None |
| `products` | One product SKU | `product_id` | 32,951 | 0 | 0 | `product_category_name`: 610; `product_name_lenght`: 610; `product_description_lenght`: 610; `product_photos_qty`: 610; `product_weight_g`: 2; `product_length_cm`: 2; `product_height_cm`: 2; `product_width_cm`: 2 |
| `sellers` | One seller | `seller_id` | 3,095 | 0 | 0 | None |
| `geolocation` | One coordinate sample for a zip code prefix | `(geolocation_zip_code_prefix, geolocation_lat, geolocation_lng)` | 1,000,163 | 280,009 (131,707 key groups) | 261,831 | None |
| `product_category_name_translation` | One Portuguese-to-English category mapping | `product_category_name` | 71 | 0 | 0 | None |

### Additional Key & Coverage Notes
- **`order_reviews` key nuance:** `review_id` alone is **not** unique — there are **814** excess rows when checking `review_id` without `order_id`, because a single review can be linked to multiple orders. `(review_id, order_id)` is unique.
- **`customers` identity:** `customer_id` has 99,441 unique values (one per order), while `customer_unique_id` has **96,096** distinct values (repeat buyers receive a new `customer_id` on each order).
- **`geolocation` lookup key:** There are only **19,015** distinct `geolocation_zip_code_prefix` values across **1,000,163** rows (~52.6 rows per prefix on average).
- **Order-level coverage gaps:**
  - Orders without `order_items`: **775**
  - Orders without `order_payments`: **1**
  - Orders without `order_reviews`: **768**
- **Order-level one-to-many counts:**
  - Orders with `> 1` item row: **9,803**
  - Orders with `> 1` payment row: **2,961**
  - Orders with `> 1` review row: **547**
- **Untranslated categories:** **2** non-null category names covering **13** products do not have a match in `product_category_name_translation`.
- **Order status breakdown (`orders`):** `delivered` 96,478 | `shipped` 1,107 | `canceled` 625 | `unavailable` 609 | `invoiced` 314 | `processing` 301 | `created` 5 | `approved` 2.
- **Note on column spelling:** `products` preserves the source spelling `product_name_lenght` and `product_description_lenght`.

## 2. Joins That Double-Count Revenue

Because `order_items`, `order_payments`, and `order_reviews` are all one-to-many relative to `orders`, joining them directly on `order_id` multiplies rows (an M × N fan-out) and inflates revenue totals. Joining `customers` or `sellers` directly to `geolocation` on zip code prefix causes an even larger fan-out (~52.6x average).

### Measured Example: Wrong Join vs. Correct Total

| Query | Row Count | Sum of `price` (BRL) | Sum of `price + freight_value` (BRL) | Sum of `payment_value` (BRL) | Error vs. Correct Total |
| --- | ---: | ---: | ---: | ---: | --- |
| **Correct:** `order_items` alone | 112,650 | **13,591,643.70** | **15,843,553.24** | — | Baseline |
| **Correct:** `order_payments` alone | 103,886 | — | — | **16,008,872.12** | Baseline |
| **Wrong:** `order_items JOIN order_payments ON order_id` | 117,601 | 14,209,115.34 | 16,566,543.85 | 20,308,134.71 | `price`: **+617,471.64 (+4.54%)**; `payment_value`: **+4,299,262.59 (+26.86%)** |
| **Wrong:** `order_items LEFT JOIN order_reviews ON order_id` | 113,314 | 13,651,923.47 | — | — | `price`: **+60,279.77 (+0.44%)** |

### Single-Order Illustration
For `order_id = '895ab968e7bb0d5659d16cd74cd1650c'`:
- True counts: **3** items × **21** payments = **63** rows after a direct join on `order_id`.
- True `SUM(price)`: **109.78** vs. joined **2,305.38** (21× inflation).
- True `SUM(payment_value)`: **161.32** vs. joined **483.96** (3× inflation).

**Rule for future stages:** Always aggregate each one-to-many table (`order_items`, `order_payments`, `order_reviews`, and `geolocation`) down to the target grain (`order_id` or `zip_code_prefix`) *before* joining.

## 3. Weekly Orders & Recommended Date Range

- Raw `order_purchase_timestamp` span: **`2016-09-04 21:15:19`** to **`2018-10-17 17:30:18`**.
- Full Monday-start weekly spine (`docs/weekly_orders.csv`): **112 weeks** total, including **11 zero-order weeks** and **2 partial weeks** (`2016-08-29 .. 2016-09-04` with 1 order, and `2018-10-15 .. 2018-10-21` with 2 orders).

![Olist Weekly Orders](weekly_orders.png)

### Key Observations from the Weekly Series
- **Sparse start (`2016-08-29` .. `2017-01-01`, 18 weeks):** Only 0–2 orders in most weeks, a brief burst in `2016-10-03` (283 orders) and `2016-10-10` (39 orders), followed by **10 zero-order weeks** (including 8 consecutive zero weeks from `2016-10-24` through `2016-12-18`).
- **Ramp-up (`2017-01-02` .. `2017-01-22`, 3 weeks):** Continuous activity begins with 46, 80, and 197 orders/week before climbing into normal volume (`2017-01-23`: 354 orders).
- **Main operating period (`2017-01-23` .. `2018-08-19`, 82 complete weeks):** No zero-order weeks, no partial weeks. Weekly orders range from 354 to 3,008 (Black Friday week of `2017-11-20`), averaging steady growth through 2017 and ~1,000–2,058 orders/week in 2018.
- **Collection cutoff (`2018-08-20` .. `2018-10-21`, 9 weeks):** Volume falls from **1,875** (`2018-08-13`) to **1,071** (`2018-08-20`), then **130** (`2018-08-27`), and then **0–7 orders/week** with **0 delivered orders** from `2018-09-03` onward.

### Recommended Date Range
**Keep `2017-01-23` through `2018-08-19` (inclusive, 82 full Monday–Sunday weeks)** for root-cause analysis:
1. Avoids the partial first week (`2016-08-29`) and the broken late-2016 period containing 10 zero-order weeks.
2. Starts after the first 3 tiny ramp weeks (`2017-01-02` to `2017-01-22`), so early percentage changes are not distorted by near-zero denominators.
3. Stops before the `2018-08-20` cutoff drop-off and the trailing weeks with 0 delivered orders and a partial final week (`2018-10-15`), preventing artificial "revenue collapsed" alerts caused by incomplete data.
4. Still preserves real seasonality and anomalies (e.g., Black Friday week `2017-11-20` with 3,008 orders, and the late-May 2018 dip to 954 orders) for analysis and evaluation.
