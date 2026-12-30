"""Offline tests for Stage 5 agent, claim checker, plain baseline, and runner."""

from datetime import date, timedelta
import json
import logging
from pathlib import Path
import duckdb
import pytest

from eval.scorer import score_case
from src.agent.agent import run_agent
from src.agent.claim_checker import check_claims
from src.agent.llm_client import (
    DailyQuotaExceededError,
    FakeLLMClient,
    FunctionCallRecord,
    LLMResponse,
    QuotaTracker,
    SlidingWindowRateLimiter,
)
from src.agent.plain_baseline import build_summary_table, run_plain_llm_baseline
from src.agent.runner import run_building_cases
from src.revenue import create_order_revenue_view


def _create_mini_db(db_path: Path, target_week: str = "2018-04-16") -> None:
    """Create a minimal Olist-compatible DuckDB with 9 weeks of orders."""
    with duckdb.connect(str(db_path)) as con:
        con.execute(
            "CREATE TABLE customers (customer_id VARCHAR, customer_unique_id VARCHAR, "
            "customer_zip_code_prefix VARCHAR, customer_city VARCHAR, customer_state VARCHAR)"
        )
        con.execute(
            "CREATE TABLE orders (order_id VARCHAR, customer_id VARCHAR, "
            "order_status VARCHAR, order_purchase_timestamp TIMESTAMP)"
        )
        con.execute(
            "CREATE TABLE order_items (order_id VARCHAR, order_item_id INTEGER, "
            "product_id VARCHAR, seller_id VARCHAR, price DOUBLE, freight_value DOUBLE)"
        )
        con.execute(
            "CREATE TABLE products (product_id VARCHAR, product_category_name VARCHAR)"
        )
        con.execute(
            "CREATE TABLE product_category_name_translation ("
            "product_category_name VARCHAR, product_category_name_english VARCHAR)"
        )
        con.execute(
            "CREATE TABLE order_payments (order_id VARCHAR, payment_sequential INTEGER, "
            "payment_type VARCHAR, payment_value DOUBLE)"
        )
        con.execute(
            "CREATE TABLE order_reviews (review_id VARCHAR, order_id VARCHAR)"
        )
        con.execute("CREATE TABLE sellers (seller_id VARCHAR)")
        con.execute(
            "CREATE TABLE geolocation (geolocation_zip_code_prefix VARCHAR, "
            "geolocation_lat DOUBLE, geolocation_lng DOUBLE)"
        )

        con.execute(
            "INSERT INTO customers VALUES "
            "('c1', 'cu1', '01001', 'sao paulo', 'SP'), "
            "('c2', 'cu2', '20010', 'rio de janeiro', 'RJ')"
        )
        con.execute(
            "INSERT INTO products VALUES ('p1', 'cama_mesa_banho'), ('p2', 'beleza_saude')"
        )
        con.execute(
            "INSERT INTO product_category_name_translation VALUES "
            "('cama_mesa_banho', 'bed_bath_table'), ('beleza_saude', 'health_beauty')"
        )
        con.execute("INSERT INTO sellers VALUES ('s1'), ('s2')")

        start = date.fromisoformat(target_week) - timedelta(days=8 * 7)
        oid = 1
        for w in range(9):
            week_day = start + timedelta(days=7 * w)
            for d in range(7):
                cur_day = week_day + timedelta(days=d)
                # Drop SP bed_bath_table on target week (w == 8) to create a clear signal.
                if w < 8:
                    con.execute(
                        "INSERT INTO orders VALUES (?, 'c1', 'delivered', ?)",
                        [f"o_{oid}", f"{cur_day.isoformat()} 10:00:00"],
                    )
                    con.execute(
                        "INSERT INTO order_items VALUES (?, 1, 'p1', 's1', 100.0, 10.0)",
                        [f"o_{oid}"],
                    )
                    con.execute(
                        "INSERT INTO order_payments VALUES (?, 1, 'credit_card', 110.0)",
                        [f"o_{oid}"],
                    )
                    oid += 1

                con.execute(
                    "INSERT INTO orders VALUES (?, 'c2', 'delivered', ?)",
                    [f"o_{oid}", f"{cur_day.isoformat()} 12:00:00"],
                )
                con.execute(
                    "INSERT INTO order_items VALUES (?, 1, 'p2', 's2', 50.0, 5.0)",
                    [f"o_{oid}"],
                )
                con.execute(
                    "INSERT INTO order_payments VALUES (?, 1, 'boleto', 55.0)",
                    [f"o_{oid}"],
                )
                oid += 1

        create_order_revenue_view(con)


def test_agent_tool_loop_preserves_thought_signature_and_scorer_format(tmp_path: Path) -> None:
    db_path = tmp_path / "mini.duckdb"
    _create_mini_db(db_path, "2018-04-16")

    fake_llm = FakeLLMClient(
        [
            LLMResponse(
                function_calls=[
                    FunctionCallRecord(
                        name="compare_periods",
                        args={"target_week": "2018-04-16"},
                        thought_signature=b"sig-step-1",
                    )
                ]
            ),
            LLMResponse(
                function_calls=[
                    FunctionCallRecord(
                        name="scan_segments",
                        args={"target_week": "2018-04-16"},
                        thought_signature=b"sig-step-2",
                    )
                ]
            ),
            LLMResponse(
                text=json.dumps(
                    {
                        "finding": "Revenue dropped from 1050.0 to 350.0 (-66.67%).",
                        "predicted_cause_type": "segment_drop",
                        "top_1": {"dimension": "category", "segment": "bed_bath_table"},
                        "top_3": [
                            {"dimension": "category", "segment": "bed_bath_table"},
                            {"dimension": "customer_state", "segment": "SP"},
                        ],
                        "ranked_causes": [
                            {
                                "cause_type": "segment_drop",
                                "dimension": "category",
                                "segment": "bed_bath_table",
                                "estimated_impact_brl": -700.0,
                                "reason": "bed_bath_table dropped to 0 in 2018-04-16.",
                            }
                        ],
                        "evidence": [
                            {
                                "claim": "Target revenue was 350.0 vs prior 8w median 1050.0.",
                                "tool": "compare_periods",
                                "sql": "weekly_series",
                            }
                        ],
                        "confidence": "high",
                        "what_cannot_be_told": "Why bed_bath_table orders stopped.",
                    }
                )
            ),
        ]
    )

    result = run_agent(db_path, "2018-04-16", llm_client=fake_llm)
    assert result["claim_check_passed"] is True
    assert result["tool_steps_used"] == 6
    assert result["api_calls"] == 3
    assert result["evidence"][0]["sql"]  # SQL attached from tool output

    # Verify thought_signature was kept in conversation history on subsequent calls.
    second_call_contents = fake_llm.calls[1]["contents"]
    model_turns = [c for c in second_call_contents if isinstance(c, dict) and c.get("role") == "model"]
    assert model_turns[0]["parts"][0]["thought_signature"] == b"sig-step-1"

    # Verify eval/scorer.py accepts the output directly.
    answer = {
        "case_id": "case_test",
        "scenario": "category_state_collapse",
        "revenue_delta_pct": -66.67,
        "causes": [
            {
                "cause_type": "segment_drop",
                "segments": [
                    {"dimension": "category", "segment": "bed_bath_table"},
                    {"dimension": "customer_state", "segment": "SP"},
                ],
            }
        ],
    }
    scored = score_case(answer, result)
    assert scored["top_3_status"] == "full"


def test_agent_respects_six_step_cap_and_nothing_unusual(tmp_path: Path) -> None:
    db_path = tmp_path / "mini.duckdb"
    _create_mini_db(db_path, "2018-04-16")

    # 2 extra tool calls scripted after the 4 pre-run checks -> hits 6-step cap, then final JSON.
    responses = [
        LLMResponse(
            function_calls=[
                FunctionCallRecord(
                    name="drill_down",
                    args={"target_week": "2018-04-16", "dimension": "category"},
                    thought_signature=f"sig-{i}",
                )
            ]
        )
        for i in range(2)
    ]
    responses.append(
        LLMResponse(
            text=json.dumps(
                {
                    "finding": "Nothing unusual",
                    "predicted_cause_type": "nothing_wrong",
                    "top_1": None,
                    "top_3": [],
                    "ranked_causes": [],
                    "evidence": [
                        {
                            "claim": "1. Checked week 2018-04-16 with revenue 350.0.",
                            "tool": "compare_periods",
                            "sql": "",
                        }
                    ],
                    "confidence": "medium",
                    "what_cannot_be_told": "No further anomalies detected.",
                }
            )
        )
    )
    fake_llm = FakeLLMClient(responses)
    result = run_agent(db_path, "2018-04-16", llm_client=fake_llm)
    assert result["tool_steps_used"] == 6
    assert result["predicted_cause_type"] == "nothing_wrong"
    assert result["finding"] == "Nothing unusual"
    assert result["claim_check_passed"] is True


def test_claim_checker_ignores_dates_list_nums_allows_rounding_and_logs(
    caplog: pytest.LogCaptureFixture,
) -> None:
    tool_results = [
        {
            "tool": "compare_periods",
            "target_revenue": 58425.53,
            "prior_8w_median": 80352.48,
            "pct_diff_vs_median": -27.29,
        }
    ]
    good_answer = {
        "finding": "1. On 2018-04-16 revenue was 58,426 vs median 80,352.5 (down 27.3%).",
        "ranked_causes": [],
        "evidence": [{"claim": "2) Exact value 58425.53.", "tool": "compare_periods"}],
        "what_cannot_be_told": "Cannot tell external factors in 2018-04.",
    }
    ok, ungrounded = check_claims(good_answer, tool_results)
    assert ok is True
    assert ungrounded == []

    bad_answer = {
        "finding": "Revenue dropped by 99999.00 on 2018-04-16.",
        "ranked_causes": [],
        "evidence": [],
        "what_cannot_be_told": "",
    }
    rejections: list[dict] = []
    with caplog.at_level(logging.WARNING):
        ok_bad, ungrounded_bad = check_claims(
            bad_answer, tool_results, rejection_log=rejections
        )
    assert ok_bad is False
    assert "99999.00" in ungrounded_bad
    assert len(rejections) == 1
    assert "99999.00" in caplog.text


def test_agent_retries_once_on_claim_rejection(tmp_path: Path) -> None:
    db_path = tmp_path / "mini.duckdb"
    _create_mini_db(db_path, "2018-04-16")

    fake_llm = FakeLLMClient(
        [
            LLMResponse(
                function_calls=[
                    FunctionCallRecord(
                        name="compare_periods",
                        args={"target_week": "2018-04-16"},
                    )
                ]
            ),
            # First final answer has hallucinated 123456.78
            LLMResponse(
                text=json.dumps(
                    {
                        "finding": "Revenue was 123456.78.",
                        "predicted_cause_type": "cannot_tell",
                        "top_1": None,
                        "top_3": [],
                        "ranked_causes": [],
                        "evidence": [],
                        "confidence": "low",
                        "what_cannot_be_told": "Unclear.",
                    }
                )
            ),
            # Retry fixes it to grounded 350.0
            LLMResponse(
                text=json.dumps(
                    {
                        "finding": "Revenue was 350.0.",
                        "predicted_cause_type": "cannot_tell",
                        "top_1": None,
                        "top_3": [],
                        "ranked_causes": [],
                        "evidence": [
                            {"claim": "Target revenue 350.0.", "tool": "compare_periods"}
                        ],
                        "confidence": "low",
                        "what_cannot_be_told": "Cannot tell without further breakdown.",
                    }
                )
            ),
        ]
    )

    result = run_agent(db_path, "2018-04-16", llm_client=fake_llm)
    assert result["claim_check_passed"] is True
    assert len(result["claim_rejections"]) == 1
    assert result["api_calls"] == 3


def test_plain_llm_baseline_uses_summary_table_only(tmp_path: Path) -> None:
    db_path = tmp_path / "mini.duckdb"
    _create_mini_db(db_path, "2018-04-16")

    summary = build_summary_table(db_path, "2018-04-16")
    assert summary["overview"]["target_revenue"] == 350.0
    assert summary["top_categories_by_change"]

    fake_llm = FakeLLMClient(
        [
            LLMResponse(
                text=json.dumps(
                    {
                        "finding": "bed_bath_table dropped.",
                        "predicted_cause_type": "segment_drop",
                        "top_1": {"dimension": "category", "segment": "bed_bath_table"},
                        "top_3": [{"dimension": "category", "segment": "bed_bath_table"}],
                        "ranked_causes": [],
                        "evidence": [],
                        "confidence": "medium",
                        "what_cannot_be_told": "No basket/data-quality tools available.",
                    }
                )
            )
        ]
    )
    res = run_plain_llm_baseline(db_path, "2018-04-16", llm_client=fake_llm)
    assert res["baseline"] == "plain_llm"
    assert res["api_calls"] == 1
    assert fake_llm.calls[0]["tool_declarations"] is None


def test_rate_limiter_and_daily_quota_tracker(tmp_path: Path) -> None:
    slept: list[float] = []
    now = [0.0]

    def fake_clock() -> float:
        return now[0]

    def fake_sleep(sec: float) -> None:
        slept.append(sec)
        now[0] += sec

    limiter = SlidingWindowRateLimiter(
        max_per_minute=2,
        window_seconds=60.0,
        sleep_fn=fake_sleep,
        clock_fn=fake_clock,
    )
    limiter.wait_if_needed()
    limiter.wait_if_needed()
    limiter.wait_if_needed()
    assert slept == [60.0]

    state_file = tmp_path / "quota.json"
    qt = QuotaTracker(daily_limit=2, state_path=state_file)
    assert qt.check_and_increment() == 1
    assert qt.check_and_increment() == 2
    with pytest.raises(DailyQuotaExceededError):
        qt.check_and_increment()

    # Reload from disk and verify it still stops cleanly.
    qt2 = QuotaTracker(daily_limit=2, state_path=state_file)
    with pytest.raises(DailyQuotaExceededError):
        qt2.check_and_increment()


def test_resumable_runner_caches_never_caches_failures_and_limits(tmp_path: Path) -> None:
    src_db = tmp_path / "src.duckdb"
    _create_mini_db(src_db, "2018-04-16")

    answers = [
        {
            "case_id": "case_a",
            "split": "build",
            "target_week": "2018-04-16",
            "scenario": "nothing_wrong",
            "causes": [],
            "revenue_delta_pct": 0.0,
        },
        {
            "case_id": "case_b",
            "split": "build",
            "target_week": "2018-04-16",
            "scenario": "nothing_wrong",
            "causes": [],
            "revenue_delta_pct": 0.0,
        },
    ]
    recipes = [
        {
            "case_id": "case_a",
            "target_week": "2018-04-16",
            "mutations": [{"kind": "nothing_wrong"}],
        },
        {
            "case_id": "case_b",
            "target_week": "2018-04-16",
            "mutations": [{"kind": "nothing_wrong"}],
        },
    ]
    answers_path = tmp_path / "answers.json"
    recipes_path = tmp_path / "recipes.json"
    answers_path.write_text(json.dumps(answers), encoding="utf-8")
    recipes_path.write_text(json.dumps(recipes), encoding="utf-8")

    nothing_json = json.dumps(
        {
            "finding": "Nothing unusual",
            "predicted_cause_type": "nothing_wrong",
            "top_1": None,
            "top_3": [],
            "ranked_causes": [],
            "evidence": [],
            "confidence": "high",
            "what_cannot_be_told": "",
        }
    )

    # First run: case_a succeeds (agent_sensitive + plain), case_b hits DailyQuotaExceededError on agent.
    llm1 = FakeLLMClient(
        [
            LLMResponse(text=nothing_json),  # case_a agent_sensitive
            LLMResponse(text=nothing_json),  # case_a plain
            DailyQuotaExceededError("500/day limit reached"),  # case_b agent fails
        ]
    )
    cache_dir = tmp_path / "cache"
    out_dir = tmp_path / "out"
    res1 = run_building_cases(
        limit=2,
        mode="both",
        cache_dir=cache_dir,
        out_dir=out_dir,
        answers_path=answers_path,
        recipes_path=recipes_path,
        src_db_path=src_db,
        llm_client=llm1,
    )
    assert res1["stopped_early"] is True
    assert res1["case_count_scored"] == 1
    assert (cache_dir / "agent_sensitive" / "case_a.json").exists()
    assert not (cache_dir / "agent_sensitive" / "case_b.json").exists()  # failed call not cached

    # Second run resumes: skips case_a, runs only case_b!
    llm2 = FakeLLMClient(
        [
            LLMResponse(text=nothing_json),  # case_b agent_sensitive
            LLMResponse(text=nothing_json),  # case_b plain
        ]
    )
    res2 = run_building_cases(
        limit=2,
        mode="both",
        cache_dir=cache_dir,
        out_dir=out_dir,
        answers_path=answers_path,
        recipes_path=recipes_path,
        src_db_path=src_db,
        llm_client=llm2,
    )
    assert res2["stopped_early"] is False
    assert res2["case_count_scored"] == 2
    assert res2["total_api_calls"] == 2
    assert set(res2["scores"].keys()) == {
        "always_pick",
        "gated",
        "detector",
        "plain_llm",
        "agent_sensitive",
    }


def test_parallel_tool_calls_cannot_exceed_six_step_cap_and_saves_tool_results(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "mini.duckdb"
    _create_mini_db(db_path, "2018-04-16")

    # 4 pre-run checks + 1 turn x 4 parallel tool calls = 8 requested, must cap at 6.
    four_calls = [
        FunctionCallRecord(name="drill_down", args={"target_week": "2018-04-16", "dimension": "category"})
        for _ in range(4)
    ]
    fake_llm = FakeLLMClient(
        [
            LLMResponse(function_calls=four_calls),
            LLMResponse(
                text=json.dumps(
                    {
                        "finding": "Nothing unusual",
                        "predicted_cause_type": "nothing_wrong",
                        "top_1": None,
                        "top_3": [],
                        "ranked_causes": [],
                        "evidence": [],
                        "confidence": "medium",
                        "what_cannot_be_told": "",
                    }
                )
            ),
        ]
    )
    res = run_agent(db_path, "2018-04-16", llm_client=fake_llm)
    assert res["tool_steps_used"] == 6
    assert len(res["tool_results"]) == 6
    assert res["tool_results"][0]["tool"] == "compare_periods"
    assert "target_revenue" in res["tool_results"][0]["result"]


def test_spike_finding_cannot_stay_nothing_wrong() -> None:
    from src.agent.agent import _normalize_output

    parsed = {
        "finding": "Revenue experienced a positive spike of +500.0 BRL.",
        "predicted_cause_type": "nothing_wrong",
        "top_1": None,
        "top_3": [],
        "ranked_causes": [
            {
                "cause_type": "nothing_wrong",
                "dimension": "basket",
                "segment": "items_per_order",
                "estimated_impact_brl": 500.0,
                "reason": "Higher basket.",
            }
        ],
        "evidence": [],
        "confidence": "high",
        "what_cannot_be_told": "",
    }
    out = _normalize_output(parsed, [])
    assert out["predicted_cause_type"] == "cannot_tell"
    assert out["ranked_causes"] == []
    assert out["top_1"] is None


def test_check_data_isolates_target_window_duplicates_from_geolocation(
    tmp_path: Path,
) -> None:
    from src.agent.tools import execute_tool

    db_path = tmp_path / "mini_dup.duckdb"
    _create_mini_db(db_path, "2018-04-16")
    with duckdb.connect(str(db_path)) as con:
        # Permanent geolocation duplicates should NOT flag target_window_issues.
        con.execute("INSERT INTO geolocation VALUES ('01001', -23.5, -46.6)")
        con.execute("INSERT INTO geolocation VALUES ('01001', -23.5, -46.6)")

    clean_res = execute_tool(
        db_path,
        "check_data",
        {"start_date": "2018-04-16", "end_date": "2018-04-22"},
    )
    assert clean_res["target_window_issues"]["has_issues"] is False
    assert clean_res["has_issues"] is False
    assert clean_res["reference_table_duplicate_checks"][0]["table"] == "geolocation"

    # Now duplicate an order_items row inside the target week.
    with duckdb.connect(str(db_path)) as con:
        con.execute(
            "INSERT INTO order_items "
            "SELECT i.* FROM order_items i "
            "INNER JOIN orders o ON i.order_id = o.order_id "
            "WHERE CAST(o.order_purchase_timestamp AS DATE) = DATE '2018-04-16' "
            "LIMIT 1"
        )

    dup_res = execute_tool(
        db_path,
        "check_data",
        {"start_date": "2018-04-16", "end_date": "2018-04-22"},
    )
    assert dup_res["target_window_issues"]["order_items_key_duplicates"] == 1
    assert dup_res["target_window_issues"]["duplicate_revenue_brl"] == 50.0
    assert dup_res["target_window_issues"]["target_week_revenue_brl"] == 400.0
    assert dup_res["target_window_issues"]["revenue_excluding_duplicates_brl"] == 350.0
    assert dup_res["target_window_issues"]["remaining_change_vs_median_brl"] == -700.0
    assert dup_res["target_window_issues"]["remaining_change_vs_mean_brl"] == -700.0
    assert "target_window_duplicate_revenue_brl" in dup_res["sql"]
    assert dup_res["target_window_issues"]["has_issues"] is True
    assert dup_res["has_issues"] is True


def test_agent_reports_duplicate_brl_separately_from_remaining_change(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "mini_dup_agent.duckdb"
    _create_mini_db(db_path, "2018-04-16")
    # Baseline median is 1050.0; target week without dups is 350.0; add 1 duplicate of 50.0 -> 400.0 (diff -650.0).
    with duckdb.connect(str(db_path)) as con:
        con.execute(
            "INSERT INTO order_items "
            "SELECT i.* FROM order_items i "
            "INNER JOIN orders o ON i.order_id = o.order_id "
            "WHERE CAST(o.order_purchase_timestamp AS DATE) = DATE '2018-04-16' "
            "LIMIT 1"
        )

    fake_llm = FakeLLMClient(
        [
            LLMResponse(
                function_calls=[
                    FunctionCallRecord(
                        name="compare_periods",
                        args={"target_week": "2018-04-16"},
                    ),
                    FunctionCallRecord(
                        name="check_data",
                        args={"start_date": "2018-04-16", "end_date": "2018-04-22"},
                    ),
                ]
            ),
            LLMResponse(
                text=json.dumps(
                    {
                        "finding": "Target revenue was 400.0 (-650.0 vs median 1050.0); duplicate rows added 50.0 BRL, leaving -700.0 BRL remaining drop.",
                        "predicted_cause_type": "data_fault",
                        "top_1": {"dimension": "data_quality", "segment": "duplicate_rows"},
                        "top_3": [{"dimension": "data_quality", "segment": "duplicate_rows"}],
                        "ranked_causes": [
                            {
                                "cause_type": "data_fault",
                                "dimension": "data_quality",
                                "segment": "duplicate_rows",
                                "estimated_impact_brl": 50.0,
                                "reason": "1 duplicate order_items row added 50.0 BRL; remaining change is -700.0 BRL.",
                            }
                        ],
                        "evidence": [
                            {
                                "claim": "duplicate_revenue_brl is 50.0 out of 400.0 total target revenue.",
                                "tool": "check_data",
                                "sql": "target_window_duplicate_revenue_brl",
                            }
                        ],
                        "confidence": "high",
                        "what_cannot_be_told": "Why duplicate rows were inserted.",
                    }
                )
            ),
        ]
    )

    res = run_agent(db_path, "2018-04-16", llm_client=fake_llm)
    assert res["claim_check_passed"] is True
    assert res["attribution_summary"]["total_change_vs_baseline_brl"] == -650.0
    assert res["attribution_summary"]["attributed_impact_brl"] == 50.0
    assert res["attribution_summary"]["remaining_change_brl"] == -700.0


def test_agent_always_runs_four_baseline_detectors_in_code(tmp_path: Path) -> None:
    db_path = tmp_path / "mini_baseline_detectors.duckdb"
    _create_mini_db(db_path, "2018-04-16")

    fake_llm = FakeLLMClient(
        [
            LLMResponse(
                text=json.dumps(
                    {
                        "finding": "bed_bath_table dropped.",
                        "predicted_cause_type": "segment_drop",
                        "top_1": {"dimension": "category", "segment": "bed_bath_table"},
                        "top_3": [{"dimension": "category", "segment": "bed_bath_table"}],
                        "ranked_causes": [
                            {
                                "cause_type": "segment_drop",
                                "dimension": "category",
                                "segment": "bed_bath_table",
                                "estimated_impact_brl": -700.0,
                                "reason": "Segment flagged by scan_segments.",
                            }
                        ],
                        "evidence": [
                            {
                                "claim": "Target revenue was 350.0.",
                                "tool": "compare_periods",
                                "sql": "weekly_series",
                            }
                        ],
                        "confidence": "high",
                        "what_cannot_be_told": "",
                    }
                )
            )
        ]
    )

    res = run_agent(db_path, "2018-04-16", llm_client=fake_llm)
    assert res["tools_called"] == [
        "compare_periods",
        "check_data",
        "scan_segments",
        "check_basket_and_price",
    ]
    assert res["tool_steps_used"] == 4
    assert res["api_calls"] == 1
    assert res["claim_check_passed"] is True


def test_cautious_mode_does_not_prerun_detectors(tmp_path: Path) -> None:
    db_path = tmp_path / "mini_cautious.duckdb"
    _create_mini_db(db_path, "2018-04-16")

    fake_llm = FakeLLMClient(
        [
            LLMResponse(
                function_calls=[
                    FunctionCallRecord(
                        name="compare_periods",
                        args={"target_week": "2018-04-16"},
                    )
                ]
            ),
            LLMResponse(
                text=json.dumps(
                    {
                        "finding": "Nothing unusual",
                        "predicted_cause_type": "nothing_wrong",
                        "top_1": None,
                        "top_3": [],
                        "ranked_causes": [],
                        "evidence": [
                            {
                                "claim": "Target revenue was 350.0.",
                                "tool": "compare_periods",
                                "sql": "weekly_series",
                            }
                        ],
                        "confidence": "high",
                        "what_cannot_be_told": "",
                    }
                )
            ),
        ]
    )
    res = run_agent(db_path, "2018-04-16", llm_client=fake_llm, agent_mode="cautious")
    assert res["agent_mode"] == "cautious"
    assert res["tools_called"] == ["compare_periods"]
    assert res["tool_steps_used"] == 1
    assert res["claim_check_passed"] is True


def test_locked_split_runs_all_methods_separate_caches_and_markdown_report(
    tmp_path: Path,
) -> None:
    src_db = tmp_path / "src.duckdb"
    _create_mini_db(src_db, "2018-04-16")

    answers = [
        {
            "case_id": "locked_001",
            "split": "locked",
            "target_week": "2018-04-16",
            "scenario": "nothing_wrong",
            "causes": [],
            "revenue_delta_pct": 0.0,
        },
        {
            "case_id": "locked_002",
            "split": "locked",
            "target_week": "2018-04-16",
            "scenario": "basket_shrink",
            "causes": [{"cause_type": "basket_shrink", "segments": []}],
            "revenue_delta_pct": -5.0,
        },
    ]
    recipes = [
        {
            "case_id": "locked_001",
            "target_week": "2018-04-16",
            "mutations": [{"kind": "nothing_wrong"}],
        },
        {
            "case_id": "locked_002",
            "target_week": "2018-04-16",
            "mutations": [{"kind": "nothing_wrong"}],
        },
    ]
    answers_path = tmp_path / "locked_answers.json"
    recipes_path = tmp_path / "locked_recipes.json"
    answers_path.write_text(json.dumps(answers), encoding="utf-8")
    recipes_path.write_text(json.dumps(recipes), encoding="utf-8")

    nothing_json = json.dumps(
        {
            "finding": "Nothing unusual",
            "predicted_cause_type": "nothing_wrong",
            "top_1": None,
            "top_3": [],
            "ranked_causes": [],
            "evidence": [],
            "confidence": "high",
            "what_cannot_be_told": "",
        }
    )
    basket_json = json.dumps(
        {
            "finding": "Basket shrink detected.",
            "predicted_cause_type": "basket_shrink",
            "top_1": {"dimension": "basket", "segment": "items_per_order"},
            "top_3": [{"dimension": "basket", "segment": "items_per_order"}],
            "ranked_causes": [],
            "evidence": [],
            "confidence": "high",
            "what_cannot_be_told": "",
        }
    )

    # 2 cases x (cautious + sensitive + plain) = 6 LLM calls
    fake_llm = FakeLLMClient(
        [
            LLMResponse(text=nothing_json),
            LLMResponse(text=nothing_json),
            LLMResponse(text=nothing_json),
            LLMResponse(text=nothing_json),
            LLMResponse(text=basket_json),
            LLMResponse(text=nothing_json),
        ]
    )
    cache_dir = tmp_path / "final_cache"
    out_dir = tmp_path / "final_out"
    res = run_building_cases(
        split="locked",
        mode="all",
        cache_dir=cache_dir,
        out_dir=out_dir,
        answers_path=answers_path,
        recipes_path=recipes_path,
        src_db_path=src_db,
        llm_client=fake_llm,
    )
    assert res["split"] == "locked"
    assert res["case_count_scored"] == 2
    assert set(res["scores"].keys()) == {
        "always_pick",
        "gated",
        "detector",
        "plain_llm",
        "agent_cautious",
        "agent_sensitive",
    }
    assert (cache_dir / "agent_cautious" / "locked_001.json").exists()
    assert (cache_dir / "agent_sensitive" / "locked_001.json").exists()
    assert (cache_dir / "plain" / "locked_001.json").exists()
    assert (out_dir / "locked_results.json").exists()
    md = (out_dir / "locked_summary.md").read_text(encoding="utf-8")
    assert "## By Problem Type" in md
    assert "API Calls" in md
    assert "1/1 (100.0%)" in md

