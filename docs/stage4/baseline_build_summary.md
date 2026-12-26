# Stage 4 Script Baselines — Building Split (40 Cases)

Run strictly on the **40 building cases**. The 20 locked cases were never read, run, or tuned on.

Thresholds unchanged from `src/config.py` (`ROBUST_SCORE_THRESHOLD = 3.5`, `PCT_CHANGE_THRESHOLD = 15.0`, `ROLLING_WINDOW = 8`).

## 1. Overall Metrics

| Metric | Always-Pick Baseline | Gated Baseline (`compare_periods`) |
| --- | ---: | ---: |
| Top-1 Full Hit Rate (all 32 problems) | 0.0% (0/32) | 0.0% (0/32) |
| Top-3 Full Hit Rate (all 32 problems) | 9.4% (3/32) | 0.0% (0/32) |
| False Alarm Rate (8 `nothing_wrong`) | 100.0% (8/8) | 0.0% (0/8) |
| Missed Problem Rate (32 problems) | 0.0% (0/32) | 90.6% (29/32) |

## 2. Category-in-State Collapse (Full vs Partial Hits)

| Metric | Always-Pick | Gated |
| --- | ---: | ---: |
| Top-1 Full Hit (both cat & state) | 0/6 | 0/6 |
| Top-1 Partial Hit (1 of 2) | 1/6 | 0/6 |
| Top-3 Full Hit (both cat & state) | 0/6 | 0/6 |
| Top-3 Partial Hit (1 of 2) | 1/6 | 0/6 |

## 3. Two Causes at Once (Found One vs Found Both)

| Metric | Always-Pick | Gated |
| --- | ---: | ---: |
| Top-3 Found Both (full) | 0/5 | 0/5 |
| Top-3 Found One (full) | 2/5 | 0/5 |
| Top-3 Found None (full) | 3/5 | 5/5 |

## 4. Results by Scenario

| Scenario | n | Always Top-1 | Always Top-3 | Gated Top-1 | Gated Top-3 | Gated Missed / FA |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| `basket_shrink` | 5 | 0/5 (p=0) | 0/5 (p=0) | 0/5 (p=0) | 0/5 (p=0) | Missed: 5/5 |
| `category_price_drop` | 5 | 0/5 (p=0) | 2/5 (p=0) | 0/5 (p=0) | 0/5 (p=0) | Missed: 5/5 |
| `category_state_collapse` | 6 | 0/6 (p=1) | 0/6 (p=1) | 0/6 (p=0) | 0/6 (p=0) | Missed: 6/6 |
| `data_fault` | 5 | 0/5 (p=0) | 0/5 (p=0) | 0/5 (p=0) | 0/5 (p=0) | Missed: 2/5 |
| `nothing_wrong` | 8 | — | — | — | — | FA: 0/8 (0.0%) |
| `seller_stop` | 6 | 0/6 (p=0) | 1/6 (p=0) | 0/6 (p=0) | 0/6 (p=0) | Missed: 6/6 |
| `two_causes` | 5 | 0/5 (p=1) | 0/5 (p=2) | 0/5 (p=0) | 0/5 (p=0) | Missed: 5/5 |

## 5. Results by Actual Revenue Impact (`|revenue_delta_pct|`)

| Impact Bucket | n | Always Top-1 | Always Top-3 | Gated Top-1 | Gated Top-3 | Gated Missed |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| `<2%` | 12 | 0/12 (0.0%) | 2/12 (16.7%) | 0/12 (0.0%) | 0/12 (0.0%) | 12/12 (100.0%) |
| `2%-5%` | 12 | 0/12 (0.0%) | 1/12 (8.3%) | 0/12 (0.0%) | 0/12 (0.0%) | 12/12 (100.0%) |
| `5%-10%` | 3 | 0/3 (0.0%) | 0/3 (0.0%) | 0/3 (0.0%) | 0/3 (0.0%) | 3/3 (100.0%) |
| `>=10%` | 5 | 0/5 (0.0%) | 0/5 (0.0%) | 0/5 (0.0%) | 0/5 (0.0%) | 2/5 (40.0%) |
