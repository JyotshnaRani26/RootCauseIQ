"""Configuration for Stage 4 planted problem generation and evaluation."""

from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
EVAL_DIR = PROJECT_ROOT / "eval"
CASES_DIR = EVAL_DIR / "cases"
RECIPES_DIR = CASES_DIR / "recipes"
ANSWERS_DIR = CASES_DIR / "answers"

BUILD_RECIPES_PATH = RECIPES_DIR / "build_recipes.json"
LOCKED_RECIPES_PATH = RECIPES_DIR / "locked_recipes.json"
BUILD_ANSWERS_PATH = ANSWERS_DIR / "build_answers.json"
LOCKED_ANSWERS_PATH = ANSWERS_DIR / "locked_answers.json"

RESULTS_DIR = PROJECT_ROOT / "docs" / "stage4"
BUILD_RESULTS_JSON = RESULTS_DIR / "baseline_build_results.json"
BUILD_SUMMARY_MD = RESULTS_DIR / "baseline_build_summary.md"

SEED = 42
BUILD_COUNT = 40
LOCKED_COUNT = 20
TOTAL_CASES = BUILD_COUNT + LOCKED_COUNT
STRENGTHS = (20, 40, 60)

# Stratified counts across building (40) and locked (20) splits.
# At least 12 nothing_wrong cases (8 build + 4 locked = 12).
TYPE_COUNTS: dict[str, dict[str, int]] = {
    "nothing_wrong": {"build": 8, "locked": 4},
    "category_state_collapse": {"build": 6, "locked": 2},
    "seller_stop": {"build": 6, "locked": 2},
    "category_price_drop": {"build": 5, "locked": 3},
    "basket_shrink": {"build": 5, "locked": 3},
    "two_causes": {"build": 5, "locked": 3},
    "data_fault": {"build": 5, "locked": 3},
}

# Actual weekly revenue impact buckets (|revenue_delta_pct|).
IMPACT_BUCKETS: tuple[tuple[str, float, float], ...] = (
    ("<2%", 0.0, 2.0),
    ("2%-5%", 2.0, 5.0),
    ("5%-10%", 5.0, 10.0),
    (">=10%", 10.0, float("inf")),
)
