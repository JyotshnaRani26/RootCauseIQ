"""Central configuration and thresholds for RootCauseIQ Stage 3 analysis tools."""

ANALYSIS_START = "2017-01-23"
ANALYSIS_END = "2018-08-19"

# Rolling baseline window (number of full Monday-Sunday weeks before target week)
ROLLING_WINDOW = 8

# Scale factor turning MAD into a standard-deviation-equivalent spread
MAD_SCALE = 1.4826

# PROVISIONAL thresholds for flagging an unusual week.
# Both conditions must hold: |robust_score| >= ROBUST_SCORE_THRESHOLD
# AND |pct_diff_vs_median| >= PCT_CHANGE_THRESHOLD.
# IMPORTANT: Tune these only on the building cases, never on the locked test cases.
ROBUST_SCORE_THRESHOLD = 3.5  # provisional
PCT_CHANGE_THRESHOLD = 15.0   # provisional (percent)
