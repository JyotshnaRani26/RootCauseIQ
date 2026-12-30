# RootCauseIQ

Live app: https://rootcauseiq.streamlit.app/

## The Problem

When weekly e-commerce revenue drops or spikes, teams often jump to explanations without checking whether the shift is real, caused by order volume versus order value, or the result of broken logging. RootCauseIQ investigates why weekly revenue changed in the Olist dataset, computes every number deterministically in Python and DuckDB SQL, shows the supporting evidence, and states plainly when the data cannot tell.

## How It Works

Every calculation is performed in Python and DuckDB SQL. When an LLM is enabled, it only chooses follow-up tools and explains verified tool outputs. The deterministic detector script runs the same core checks directly with zero API calls.

```mermaid
flowchart LR
    DB["Olist DuckDB Tables"] --> CMP["compare_periods (vs prior 8w median & MAD)"]
    DB --> DATA["check_data (missing days & duplicate rows)"]
    DB --> SPLIT["split_metric (Shapley order vs AOV)"]
    DB --> SCAN["scan_segments (category, state, seller)"]
    DB --> BP["check_basket_and_price (items/order & unit price)"]
    CMP --> DET["Deterministic Detector / Agent"]
    DATA --> DET
    SPLIT --> DET
    SCAN --> DET
    BP --> DET
    DET --> DRILL["drill_down (exact segment contributions)"]
    DET --> OUT["Ranked Causes, Evidence SQL, & What Cannot Be Told"]
    DRILL --> OUT
```

## Locked Results (20 Unseen Cases)

Evaluated on 20 unseen test cases in the locked split (`16` planted problems, `4` normal control weeks), using `123` total Gemini API calls across the LLM methods.

The deterministic script (`detector`) matches the best LLM agent (`agent_sensitive`) on Top-1 accuracy (`4/16`, `25.0%`) with fewer false alarms (`0/4`, `0.0%` vs `1/4`, `25.0%`) and `0` API calls.

| Method | Top-1 Correct | Top-3 Correct | Missed | False Alarms | API Calls |
| --- | ---: | ---: | ---: | ---: | ---: |
| `always_pick` | 1/16 (6.2%) | 2/16 (12.5%) | 0/16 (0.0%) | 4/4 (100.0%) | 0 |
| `gated` | 0/16 (0.0%) | 0/16 (0.0%) | 16/16 (100.0%) | 0/4 (0.0%) | 0 |
| `detector` | 4/16 (25.0%) | 4/16 (25.0%) | 12/16 (75.0%) | 0/4 (0.0%) | 0 |
| `plain_llm` | 0/16 (0.0%) | 0/16 (0.0%) | 10/16 (62.5%) | 0/4 (0.0%) | 28 |
| `agent_cautious` | 2/16 (12.5%) | 2/16 (12.5%) | 14/16 (87.5%) | 0/4 (0.0%) | 55 |
| `agent_sensitive` | 4/16 (25.0%) | 4/16 (25.0%) | 9/16 (56.2%) | 1/4 (25.0%) | 40 |

### What Failed and Why

- **Strict thresholds trade recall for zero false alarms:** `detector` missed `12/16` (`75.0%`) planted problems because segment, price, and basket thresholds were tuned to avoid false alarms (`0/4`, `0.0%`) on normal weeks.
- **Data faults were caught reliably:** Both `detector` and `agent_sensitive` caught `3/3` (`100.0%`) `data_fault` cases; `agent_cautious` caught `2/3` (`66.7%`) and `plain_llm` caught `0/3` (`0.0%`).
- **Smaller segment, price, and multi-cause cases were missed:**
  - `basket_shrink` (`3` cases): `detector` and `agent_sensitive` each caught `1/3` (`33.3%`) Top-1; `agent_cautious` and `plain_llm` caught `0/3` (`0.0%`).
  - `category_price_drop` (`3` cases): `detector`, `agent_cautious`, `agent_sensitive`, and `plain_llm` all scored `0/3` (`0.0%`) Top-1 (only `always_pick` hit `1/3`, `33.3%`).
  - `category_state_collapse` (`2` cases): all methods scored `0/2` (`0.0%`) Top-1.
  - `seller_stop` (`2` cases): all methods scored `0/2` (`0.0%`) Top-1 (`always_pick` hit `1/2`, `50.0%` in Top-3).
  - `two_causes` (`3` cases): all methods scored `0/3` (`0.0%`) Top-1 and Top-3.
- **Why `plain_llm` and `gated` scored `0/16` (`0.0%`):** `gated` only triggers when total weekly revenue crosses the overall `compare_periods` gate, missing localized drops; `plain_llm` without structured detector guidance failed to isolate the planted causes across `28` API calls.

## Limits

- **No external context:** Olist tables contain orders, items, payments, products, and sellers, but no traffic, marketing, inventory, competitor pricing, or holiday calendars.
- **Recall vs false-alarm trade-off:** Raising sensitivity catches smaller shifts but increases false alarms on normal weeks (as seen in `agent_sensitive` at `1/4`, `25.0%`).
- **Multi-cause attribution:** When two independent problems occur in the same week, single-cause ranking does not reliably surface both.

## How to Run It

1. Install dependencies:
   ```bash
   pip install -r requirements.txt
   ```
2. Build the local DuckDB database from `data/raw/` (or use the compact `data/app_olist.duckdb` if present):
   ```bash
   python -m src.load_data
   python -m src.build_app_db
   ```
3. Launch the Streamlit app:
   ```bash
   streamlit run app/streamlit_app.py
   ```
   Optional: add `GEMINI_API_KEY` to `.env` (for CLI/eval) or `.streamlit/secrets.toml` (for the live Gemini agent mode in the app).

## Data Licence

This project uses the Brazilian E-Commerce Public Dataset by Olist (Kaggle), licensed under Creative Commons Attribution-NonCommercial-ShareAlike 4.0 International (**CC BY-NC-SA 4.0**).
