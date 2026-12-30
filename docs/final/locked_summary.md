# Evaluation Summary (locked split, 20 cases)

- Total API calls this run: `123`
- API calls by method (cached + run): `{"always_pick": 0, "gated": 0, "detector": 0, "plain_llm": 28, "agent_cautious": 55, "agent_sensitive": 40}`
- Stopped early (daily limit / rate limit): `False`

## Overall

| Method | Top-1 Correct | Top-3 Correct | Missed | False Alarms | API Calls |
| --- | ---: | ---: | ---: | ---: | ---: |
| always_pick | 1/16 (6.2%) | 2/16 (12.5%) | 0/16 (0.0%) | 4/4 (100.0%) | 0 |
| gated | 0/16 (0.0%) | 0/16 (0.0%) | 16/16 (100.0%) | 0/4 (0.0%) | 0 |
| detector | 4/16 (25.0%) | 4/16 (25.0%) | 12/16 (75.0%) | 0/4 (0.0%) | 0 |
| plain_llm | 0/16 (0.0%) | 0/16 (0.0%) | 10/16 (62.5%) | 0/4 (0.0%) | 28 |
| agent_cautious | 2/16 (12.5%) | 2/16 (12.5%) | 14/16 (87.5%) | 0/4 (0.0%) | 55 |
| agent_sensitive | 4/16 (25.0%) | 4/16 (25.0%) | 9/16 (56.2%) | 1/4 (25.0%) | 40 |

## By Problem Type

| Problem Type | Method | Cases | Top-1 Correct | Top-3 Correct | Missed / False Alarms |
| --- | --- | ---: | ---: | ---: | ---: |
| basket_shrink | always_pick | 3 | 0/3 (0.0%) | 0/3 (0.0%) | 0/3 (0.0%) |
| basket_shrink | gated | 3 | 0/3 (0.0%) | 0/3 (0.0%) | 3/3 (100.0%) |
| basket_shrink | detector | 3 | 1/3 (33.3%) | 1/3 (33.3%) | 2/3 (66.7%) |
| basket_shrink | plain_llm | 3 | 0/3 (0.0%) | 0/3 (0.0%) | 2/3 (66.7%) |
| basket_shrink | agent_cautious | 3 | 0/3 (0.0%) | 0/3 (0.0%) | 3/3 (100.0%) |
| basket_shrink | agent_sensitive | 3 | 1/3 (33.3%) | 1/3 (33.3%) | 2/3 (66.7%) |
| category_price_drop | always_pick | 3 | 1/3 (33.3%) | 1/3 (33.3%) | 0/3 (0.0%) |
| category_price_drop | gated | 3 | 0/3 (0.0%) | 0/3 (0.0%) | 3/3 (100.0%) |
| category_price_drop | detector | 3 | 0/3 (0.0%) | 0/3 (0.0%) | 3/3 (100.0%) |
| category_price_drop | plain_llm | 3 | 0/3 (0.0%) | 0/3 (0.0%) | 1/3 (33.3%) |
| category_price_drop | agent_cautious | 3 | 0/3 (0.0%) | 0/3 (0.0%) | 3/3 (100.0%) |
| category_price_drop | agent_sensitive | 3 | 0/3 (0.0%) | 0/3 (0.0%) | 2/3 (66.7%) |
| category_state_collapse | always_pick | 2 | 0/2 (0.0%) | 0/2 (0.0%) | 0/2 (0.0%) |
| category_state_collapse | gated | 2 | 0/2 (0.0%) | 0/2 (0.0%) | 2/2 (100.0%) |
| category_state_collapse | detector | 2 | 0/2 (0.0%) | 0/2 (0.0%) | 2/2 (100.0%) |
| category_state_collapse | plain_llm | 2 | 0/2 (0.0%) | 0/2 (0.0%) | 2/2 (100.0%) |
| category_state_collapse | agent_cautious | 2 | 0/2 (0.0%) | 0/2 (0.0%) | 2/2 (100.0%) |
| category_state_collapse | agent_sensitive | 2 | 0/2 (0.0%) | 0/2 (0.0%) | 1/2 (50.0%) |
| data_fault | always_pick | 3 | 0/3 (0.0%) | 0/3 (0.0%) | 0/3 (0.0%) |
| data_fault | gated | 3 | 0/3 (0.0%) | 0/3 (0.0%) | 3/3 (100.0%) |
| data_fault | detector | 3 | 3/3 (100.0%) | 3/3 (100.0%) | 0/3 (0.0%) |
| data_fault | plain_llm | 3 | 0/3 (0.0%) | 0/3 (0.0%) | 2/3 (66.7%) |
| data_fault | agent_cautious | 3 | 2/3 (66.7%) | 2/3 (66.7%) | 1/3 (33.3%) |
| data_fault | agent_sensitive | 3 | 3/3 (100.0%) | 3/3 (100.0%) | 0/3 (0.0%) |
| nothing_wrong | always_pick | 4 | N/A | N/A | 4/4 (100.0%) |
| nothing_wrong | gated | 4 | N/A | N/A | 0/4 (0.0%) |
| nothing_wrong | detector | 4 | N/A | N/A | 0/4 (0.0%) |
| nothing_wrong | plain_llm | 4 | N/A | N/A | 0/4 (0.0%) |
| nothing_wrong | agent_cautious | 4 | N/A | N/A | 0/4 (0.0%) |
| nothing_wrong | agent_sensitive | 4 | N/A | N/A | 1/4 (25.0%) |
| seller_stop | always_pick | 2 | 0/2 (0.0%) | 1/2 (50.0%) | 0/2 (0.0%) |
| seller_stop | gated | 2 | 0/2 (0.0%) | 0/2 (0.0%) | 2/2 (100.0%) |
| seller_stop | detector | 2 | 0/2 (0.0%) | 0/2 (0.0%) | 2/2 (100.0%) |
| seller_stop | plain_llm | 2 | 0/2 (0.0%) | 0/2 (0.0%) | 0/2 (0.0%) |
| seller_stop | agent_cautious | 2 | 0/2 (0.0%) | 0/2 (0.0%) | 2/2 (100.0%) |
| seller_stop | agent_sensitive | 2 | 0/2 (0.0%) | 0/2 (0.0%) | 2/2 (100.0%) |
| two_causes | always_pick | 3 | 0/3 (0.0%) | 0/3 (0.0%) | 0/3 (0.0%) |
| two_causes | gated | 3 | 0/3 (0.0%) | 0/3 (0.0%) | 3/3 (100.0%) |
| two_causes | detector | 3 | 0/3 (0.0%) | 0/3 (0.0%) | 3/3 (100.0%) |
| two_causes | plain_llm | 3 | 0/3 (0.0%) | 0/3 (0.0%) | 3/3 (100.0%) |
| two_causes | agent_cautious | 3 | 0/3 (0.0%) | 0/3 (0.0%) | 3/3 (100.0%) |
| two_causes | agent_sensitive | 3 | 0/3 (0.0%) | 0/3 (0.0%) | 2/3 (66.7%) |
