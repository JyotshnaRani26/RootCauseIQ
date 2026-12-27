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

# Below-total-revenue detector thresholds (tuned on 40 building cases only).
# Selected T6_very_strict from detector_tuning_log.json: lowest false alarms
# (2/8 build, 0/26 original unflagged weeks) with 9/32 top-1 hits.
SEGMENT_MIN_MEDIAN_REVENUE = 3500.0
SEGMENT_MIN_ACTIVE_WEEKS = 6
SEGMENT_SCORE_THRESHOLD = 6.0
SEGMENT_PCT_CHANGE_THRESHOLD = 50.0

BASKET_SCORE_THRESHOLD = 3.5
BASKET_PCT_CHANGE_THRESHOLD = 5.0

PRICE_MIN_CATEGORY_ITEMS = 20
PRICE_SCORE_THRESHOLD = 6.0
PRICE_PCT_CHANGE_THRESHOLD = 30.0
