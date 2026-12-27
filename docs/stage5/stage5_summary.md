# Stage 5 Building-Case Evaluation (40 cases)

- Total API calls this run: `168`
- Stopped early (daily limit / rate limit): `False`

| Method | Top-1 Rate | Top-3 Rate | False Alarm Rate | Missed Rate |
| --- | ---: | ---: | ---: | ---: |
| always_pick | 0.0 | 0.0938 | 1.0 | 0.0 |
| gated | 0.0 | 0.0 | 0.0 | 0.9062 |
| detector | 0.2812 | 0.2812 | 0.25 | 0.625 |
| plain_llm | 0.0 | 0.0 | 0.125 | 0.7812 |
| agent | 0.1562 | 0.1562 | 0.0 | 0.8125 |
