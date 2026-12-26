"""Generate 60 planted evaluation cases (40 building, 20 locked) with a fixed seed.

Recipes and answers are stored in separate files. Case IDs are opaque (`case_001`..`case_060`)
and shuffled so neither filenames nor IDs hint at the scenario or answer.
"""

from datetime import date, timedelta
import hashlib
import json
from pathlib import Path
import random
import tempfile
import duckdb

from eval.config import (
    BUILD_ANSWERS_PATH,
    BUILD_RECIPES_PATH,
    LOCKED_ANSWERS_PATH,
    LOCKED_RECIPES_PATH,
    SEED,
    STRENGTHS,
    TYPE_COUNTS,
)
from eval.materialize import materialize_case_db
from src.load_data import DB_PATH
from src.tools.compare_periods import compare_periods, evaluate_all_weeks


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _week_bounds(target_week: str) -> tuple[str, str]:
    start = date.fromisoformat(target_week)
    return start.isoformat(), (start + timedelta(days=6)).isoformat()


def _sql_literal(value: str) -> str:
    return "'" + str(value).replace("'", "''") + "'"


def _top_cat_state_pairs(
    con: duckdb.DuckDBPyConnection,
    target_week: str,
    limit: int = 12,
) -> list[tuple[str, str]]:
    ws, we = _week_bounds(target_week)
    rows = con.execute(
        f"""
        SELECT
            COALESCE(t.product_category_name_english, p.product_category_name, 'unknown') AS cat,
            r.customer_state AS st,
            COUNT(DISTINCT r.order_id) AS orders,
            SUM(i.price) AS rev
        FROM order_items i
        INNER JOIN order_revenue r ON i.order_id = r.order_id
        LEFT JOIN products p ON i.product_id = p.product_id
        LEFT JOIN product_category_name_translation t
            ON p.product_category_name = t.product_category_name
        WHERE r.is_valid_revenue_order
          AND r.order_purchase_date BETWEEN DATE '{ws}' AND DATE '{we}'
        GROUP BY cat, st
        HAVING COUNT(DISTINCT r.order_id) >= 5
        ORDER BY rev DESC
        LIMIT {limit}
        """
    ).fetchall()
    return [(str(r[0]), str(r[1])) for r in rows]


def _top_categories(
    con: duckdb.DuckDBPyConnection,
    target_week: str,
    limit: int = 10,
) -> list[str]:
    ws, we = _week_bounds(target_week)
    rows = con.execute(
        f"""
        SELECT
            COALESCE(t.product_category_name_english, p.product_category_name, 'unknown') AS cat,
            SUM(i.price) AS rev
        FROM order_items i
        INNER JOIN order_revenue r ON i.order_id = r.order_id
        LEFT JOIN products p ON i.product_id = p.product_id
        LEFT JOIN product_category_name_translation t
            ON p.product_category_name = t.product_category_name
        WHERE r.is_valid_revenue_order
          AND r.order_purchase_date BETWEEN DATE '{ws}' AND DATE '{we}'
        GROUP BY cat
        ORDER BY rev DESC
        LIMIT {limit}
        """
    ).fetchall()
    return [str(r[0]) for r in rows]


def _top_sellers(
    con: duckdb.DuckDBPyConnection,
    target_week: str,
    limit: int = 10,
) -> list[str]:
    ws, we = _week_bounds(target_week)
    rows = con.execute(
        f"""
        SELECT
            i.seller_id,
            SUM(i.price) AS rev
        FROM order_items i
        INNER JOIN order_revenue r ON i.order_id = r.order_id
        WHERE r.is_valid_revenue_order
          AND r.order_purchase_date BETWEEN DATE '{ws}' AND DATE '{we}'
        GROUP BY i.seller_id
        ORDER BY rev DESC
        LIMIT {limit}
        """
    ).fetchall()
    return [str(r[0]) for r in rows]


def _week_days_by_revenue(
    con: duckdb.DuckDBPyConnection,
    target_week: str,
) -> list[str]:
    ws, we = _week_bounds(target_week)
    rows = con.execute(
        f"""
        SELECT
            order_purchase_date AS day,
            SUM(item_revenue) AS rev
        FROM order_revenue
        WHERE is_valid_revenue_order
          AND order_purchase_date BETWEEN DATE '{ws}' AND DATE '{we}'
        GROUP BY day
        ORDER BY rev DESC
        """
    ).fetchall()
    return [str(r[0]) for r in rows]


def _build_recipe_and_expected_causes(
    con: duckdb.DuckDBPyConnection,
    rng: random.Random,
    case_id: str,
    split: str,
    scenario: str,
    target_week: str,
    strength_pct: int | None,
    data_fault_kind: str | None = None,
) -> tuple[dict, list[dict]]:
    mutations: list[dict] = []
    causes: list[dict] = []

    if scenario == "nothing_wrong":
        mutations.append({"kind": "nothing_wrong"})
        causes.append({"cause_type": "nothing_wrong", "segments": []})

    elif scenario == "category_state_collapse":
        pairs = _top_cat_state_pairs(con, target_week)
        cat, st = rng.choice(pairs)
        mutations.append(
            {
                "kind": "category_state_collapse",
                "category": cat,
                "customer_state": st,
                "strength_pct": strength_pct,
            }
        )
        causes.append(
            {
                "cause_type": "segment_drop",
                "segments": [
                    {"dimension": "category", "segment": cat},
                    {"dimension": "customer_state", "segment": st},
                ],
                "strength_pct": strength_pct,
            }
        )

    elif scenario == "seller_stop":
        sellers = _top_sellers(con, target_week)
        seller = rng.choice(sellers)
        mutations.append({"kind": "seller_stop", "seller_id": seller})
        causes.append(
            {
                "cause_type": "segment_drop",
                "segments": [{"dimension": "seller", "segment": seller}],
                "strength_pct": 100,
            }
        )

    elif scenario == "category_price_drop":
        cats = _top_categories(con, target_week)
        cat = rng.choice(cats)
        mutations.append(
            {
                "kind": "category_price_drop",
                "category": cat,
                "strength_pct": strength_pct,
            }
        )
        causes.append(
            {
                "cause_type": "price_drop",
                "segments": [{"dimension": "category", "segment": cat}],
                "strength_pct": strength_pct,
            }
        )

    elif scenario == "basket_shrink":
        mutations.append({"kind": "basket_shrink", "strength_pct": strength_pct})
        causes.append(
            {
                "cause_type": "basket_shrink",
                "segments": [],
                "strength_pct": strength_pct,
            }
        )

    elif scenario == "two_causes":
        combo = rng.choice(
            [
                ("category_price_drop", "seller_stop"),
                ("category_state_collapse", "seller_stop"),
                ("category_price_drop", "basket_shrink"),
            ]
        )
        s_val = strength_pct if strength_pct is not None else 40
        for part in combo:
            if part == "category_price_drop":
                cat = rng.choice(_top_categories(con, target_week, limit=6))
                mutations.append(
                    {
                        "kind": "category_price_drop",
                        "category": cat,
                        "strength_pct": s_val,
                    }
                )
                causes.append(
                    {
                        "cause_type": "price_drop",
                        "segments": [{"dimension": "category", "segment": cat}],
                        "strength_pct": s_val,
                    }
                )
            elif part == "seller_stop":
                seller = rng.choice(_top_sellers(con, target_week, limit=6))
                mutations.append({"kind": "seller_stop", "seller_id": seller})
                causes.append(
                    {
                        "cause_type": "segment_drop",
                        "segments": [{"dimension": "seller", "segment": seller}],
                        "strength_pct": 100,
                    }
                )
            elif part == "category_state_collapse":
                cat, st = rng.choice(_top_cat_state_pairs(con, target_week, limit=8))
                mutations.append(
                    {
                        "kind": "category_state_collapse",
                        "category": cat,
                        "customer_state": st,
                        "strength_pct": s_val,
                    }
                )
                causes.append(
                    {
                        "cause_type": "segment_drop",
                        "segments": [
                            {"dimension": "category", "segment": cat},
                            {"dimension": "customer_state", "segment": st},
                        ],
                        "strength_pct": s_val,
                    }
                )
            elif part == "basket_shrink":
                mutations.append({"kind": "basket_shrink", "strength_pct": s_val})
                causes.append(
                    {
                        "cause_type": "basket_shrink",
                        "segments": [],
                        "strength_pct": s_val,
                    }
                )

    elif scenario == "data_fault":
        if data_fault_kind == "missing_day":
            days = _week_days_by_revenue(con, target_week)
            target_day = days[0]
            mutations.append(
                {"kind": "data_fault_missing_day", "target_day": target_day}
            )
            causes.append(
                {
                    "cause_type": "data_fault",
                    "sub_type": "missing_day",
                    "segments": [],
                    "target_day": target_day,
                }
            )
        else:
            mutations.append(
                {
                    "kind": "data_fault_duplicate_rows",
                    "strength_pct": strength_pct,
                }
            )
            causes.append(
                {
                    "cause_type": "data_fault",
                    "sub_type": "duplicate_rows",
                    "segments": [],
                    "strength_pct": strength_pct,
                }
            )
    else:
        raise ValueError(f"Unknown scenario: {scenario}")

    recipe = {
        "case_id": case_id,
        "split": split,
        "target_week": target_week,
        "mutations": mutations,
    }
    return recipe, causes


def generate_all_cases(db_path: Path = DB_PATH, seed: int = SEED) -> dict:
    """Create 60 recipes and 60 answers (40 build, 20 locked) without modifying `db_path`."""
    rng = random.Random(seed)
    hash_before = _sha256(db_path)

    with duckdb.connect(str(db_path), read_only=True) as con:
        all_eval = evaluate_all_weeks(con)
        unflagged_weeks = [
            w["target_week"] for w in all_eval["all_scored_weeks"] if not w["is_unusual"]
        ]
        if len(unflagged_weeks) < 60:
            raise RuntimeError(
                f"Need at least 60 unflagged weeks, found only {len(unflagged_weeks)}"
            )

        selected_weeks = rng.sample(unflagged_weeks, 60)

        # Build stratified (split, scenario) slots.
        slots: list[tuple[str, str]] = []
        for scenario, counts in TYPE_COUNTS.items():
            for _ in range(counts["build"]):
                slots.append(("build", scenario))
            for _ in range(counts["locked"]):
                slots.append(("locked", scenario))

        # Assign opaque IDs shuffled across all 60 cases.
        case_ids = [f"case_{i:03d}" for i in range(1, 61)]
        rng.shuffle(case_ids)
        rng.shuffle(slots)

        # Track strength cycling per scenario so 20/40/60 are balanced.
        strength_idx: dict[str, int] = {}
        data_fault_idx = 0

        build_recipes: list[dict] = []
        locked_recipes: list[dict] = []
        build_answers: list[dict] = []
        locked_answers: list[dict] = []

        with tempfile.TemporaryDirectory(prefix="rootcauseiq_gen_") as tmp_dir_str:
            tmp_dir = Path(tmp_dir_str)
            for case_id, (split, scenario), target_week in zip(case_ids, slots, selected_weeks):
                if scenario in ("category_state_collapse", "category_price_drop", "basket_shrink", "two_causes"):
                    idx = strength_idx.get(scenario, 0)
                    strength = STRENGTHS[idx % len(STRENGTHS)]
                    strength_idx[scenario] = idx + 1
                    fault_kind = None
                elif scenario == "data_fault":
                    fault_kind = "missing_day" if (data_fault_idx % 2 == 0) else "duplicate_rows"
                    data_fault_idx += 1
                    if fault_kind == "duplicate_rows":
                        idx = strength_idx.get("duplicate_rows", 0)
                        strength = STRENGTHS[idx % len(STRENGTHS)]
                        strength_idx["duplicate_rows"] = idx + 1
                    else:
                        strength = None
                else:
                    strength = None
                    fault_kind = None

                recipe, causes = _build_recipe_and_expected_causes(
                    con=con,
                    rng=rng,
                    case_id=case_id,
                    split=split,
                    scenario=scenario,
                    target_week=target_week,
                    strength_pct=strength,
                    data_fault_kind=fault_kind,
                )

                before = compare_periods(con, target_week)
                temp_db = materialize_case_db(recipe, db_path, tmp_dir)
                try:
                    with duckdb.connect(str(temp_db), read_only=True) as alt_con:
                        after = compare_periods(alt_con, target_week)
                finally:
                    if temp_db.exists():
                        temp_db.unlink()

                orig_rev = float(before["target_revenue"])
                mut_rev = float(after["target_revenue"])
                delta_brl = round(mut_rev - orig_rev, 2)
                delta_pct = round((delta_brl / orig_rev) * 100.0, 2) if orig_rev != 0 else 0.0

                answer = {
                    "case_id": case_id,
                    "split": split,
                    "target_week": target_week,
                    "scenario": scenario,
                    "causes": causes,
                    "strength_pct": strength,
                    "original_week_revenue": round(orig_rev, 2),
                    "mutated_week_revenue": round(mut_rev, 2),
                    "revenue_delta_brl": delta_brl,
                    "revenue_delta_pct": delta_pct,
                    "prior_8w_median": before["prior_8w_median"],
                    "robust_score_before": before["robust_score"],
                    "robust_score_after": after["robust_score"],
                    "is_flagged_before": before["is_unusual"],
                    "is_flagged_after": after["is_unusual"],
                }

                if split == "build":
                    build_recipes.append(recipe)
                    build_answers.append(answer)
                else:
                    locked_recipes.append(recipe)
                    locked_answers.append(answer)

    # Sort deterministically by opaque case_id.
    build_recipes.sort(key=lambda r: r["case_id"])
    locked_recipes.sort(key=lambda r: r["case_id"])
    build_answers.sort(key=lambda r: r["case_id"])
    locked_answers.sort(key=lambda r: r["case_id"])

    hash_after = _sha256(db_path)
    if hash_before != hash_after:
        raise RuntimeError("Original database hash changed during generation!")

    for p in (BUILD_RECIPES_PATH, LOCKED_RECIPES_PATH, BUILD_ANSWERS_PATH, LOCKED_ANSWERS_PATH):
        p.parent.mkdir(parents=True, exist_ok=True)

    BUILD_RECIPES_PATH.write_text(json.dumps(build_recipes, indent=2), encoding="utf-8")
    LOCKED_RECIPES_PATH.write_text(json.dumps(locked_recipes, indent=2), encoding="utf-8")
    BUILD_ANSWERS_PATH.write_text(json.dumps(build_answers, indent=2), encoding="utf-8")
    LOCKED_ANSWERS_PATH.write_text(json.dumps(locked_answers, indent=2), encoding="utf-8")

    return {
        "seed": seed,
        "build_count": len(build_recipes),
        "locked_count": len(locked_recipes),
        "total_count": len(build_recipes) + len(locked_recipes),
        "original_db_sha256": hash_after,
        "original_db_unchanged": True,
        "unflagged_weeks_available": len(unflagged_weeks),
    }


def main() -> None:
    summary = generate_all_cases()
    print("=== STAGE 4 CASE GENERATION COMPLETE ===")
    print(f"Seed: {summary['seed']}")
    print(f"Unflagged weeks available: {summary['unflagged_weeks_available']}")
    print(
        f"Cases generated: {summary['total_count']} "
        f"(build={summary['build_count']}, locked={summary['locked_count']})"
    )
    print(f"Original DB unchanged: {summary['original_db_unchanged']} (sha256={summary['original_db_sha256'][:16]}...)")

    # Print build split counts & revenue delta summary only (never inspect locked answers).
    build_answers = json.loads(BUILD_ANSWERS_PATH.read_text(encoding="utf-8"))
    print("\n=== BUILD SPLIT BREAKDOWN (40 cases) ===")
    scenarios = sorted({a["scenario"] for a in build_answers})
    for sc in scenarios:
        grp = [a for a in build_answers if a["scenario"] == sc]
        deltas = [a["revenue_delta_pct"] for a in grp]
        flagged = sum(1 for a in grp if a["is_flagged_after"])
        print(
            f"  {sc:<24} n={len(grp):>2} | "
            f"delta_pct=[{min(deltas):>+6.2f}%, {max(deltas):>+6.2f}%] | "
            f"flagged_after={flagged}/{len(grp)}"
        )


if __name__ == "__main__":
    main()
