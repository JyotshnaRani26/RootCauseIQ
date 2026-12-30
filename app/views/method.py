"""Method page: revenue definition, anomaly detection rules, and data licence."""

import streamlit as st

from src.config import (
    ANALYSIS_END,
    ANALYSIS_START,
    BASKET_PCT_CHANGE_THRESHOLD,
    BASKET_SCORE_THRESHOLD,
    MAD_SCALE,
    PCT_CHANGE_THRESHOLD,
    PRICE_MIN_CATEGORY_ITEMS,
    PRICE_PCT_CHANGE_THRESHOLD,
    PRICE_SCORE_THRESHOLD,
    ROBUST_SCORE_THRESHOLD,
    ROLLING_WINDOW,
    SEGMENT_MIN_ACTIVE_WEEKS,
    SEGMENT_MIN_MEDIAN_REVENUE,
    SEGMENT_PCT_CHANGE_THRESHOLD,
    SEGMENT_SCORE_THRESHOLD,
)


def render_method() -> None:
    st.title("Method & Data Licence")
    st.markdown(
        "Every number in RootCauseIQ is computed deterministically in Python and DuckDB SQL. "
        "When an LLM is enabled, it only selects follow-up tools and explains verified tool outputs."
    )

    st.markdown(
        f"""
        <div class="rcq-panel">
            <h3 style="margin-top:0;">1. How Revenue Is Defined</h3>
            <ul style="margin-bottom:0;line-height:1.6;">
                <li><strong>Analysis window:</strong> Full Monday–Sunday weeks from <code>{ANALYSIS_START}</code> through <code>{ANALYSIS_END}</code>.</li>
                <li><strong>Order-level grain:</strong> Order items are aggregated to each order before joining customers so multi-item or multi-payment orders are never double-counted.</li>
                <li><strong>Included revenue:</strong> Sum of item prices in Brazilian Reais (BRL).</li>
                <li><strong>Exclusions:</strong> Freight charges are excluded, and orders with status <code>canceled</code> or <code>unavailable</code> (or zero items) are excluded.</li>
            </ul>
        </div>
        """,
        unsafe_allow_html=True,
    )

    st.markdown(
        f"""
        <div class="rcq-panel">
            <h3 style="margin-top:0;">2. How Unusual Weeks &amp; Causes Are Judged</h3>
            <ul style="margin-bottom:0;line-height:1.6;">
                <li><strong>Rolling baseline:</strong> Each target week is compared against the prior {ROLLING_WINDOW} full weeks.</li>
                <li><strong>Robust score:</strong> <code>(target - median) / ({MAD_SCALE} * MAD)</code>.</li>
                <li><strong>Overall week flag:</strong> Flagged unusual only when both <code>|robust_score| &gt;= {ROBUST_SCORE_THRESHOLD}</code> and <code>|pct_diff_vs_median| &gt;= {PCT_CHANGE_THRESHOLD:.1f}%</code>.</li>
                <li><strong>Order vs AOV split:</strong> Symmetric midpoint (Shapley) decomposition splits total revenue change vs the 8-week mean into exact order-volume and order-value effects with zero residual.</li>
                <li><strong>Segment scan:</strong> Flags category, customer state, or seller share shifts when prior 8-week median revenue &gt;= R$ {SEGMENT_MIN_MEDIAN_REVENUE:,.2f}, active weeks &gt;= {SEGMENT_MIN_ACTIVE_WEEKS}, <code>|share_robust_score| &gt;= {SEGMENT_SCORE_THRESHOLD}</code>, and <code>|share_pct_diff| &gt;= {SEGMENT_PCT_CHANGE_THRESHOLD:.0f}%</code>.</li>
                <li><strong>Basket &amp; unit price:</strong> Flags items-per-order shifts (<code>|score| &gt;= {BASKET_SCORE_THRESHOLD}</code>, <code>|pct| &gt;= {BASKET_PCT_CHANGE_THRESHOLD:.1f}%</code>) and category unit-price shifts (median items &gt;= {PRICE_MIN_CATEGORY_ITEMS}, <code>|score| &gt;= {PRICE_SCORE_THRESHOLD}</code>, <code>|pct| &gt;= {PRICE_PCT_CHANGE_THRESHOLD:.0f}%</code>).</li>
                <li><strong>Data quality:</strong> Checks for missing calendar days and duplicate keys or rows.</li>
            </ul>
        </div>
        """,
        unsafe_allow_html=True,
    )

    st.markdown(
        """
        <div class="rcq-panel">
            <h3 style="margin-top:0;">3. Dataset Credit &amp; Licence</h3>
            <ul style="margin-bottom:0;line-height:1.6;">
                <li><strong>Dataset:</strong> Brazilian E-Commerce Public Dataset by Olist (Kaggle).</li>
                <li><strong>Licence:</strong> Creative Commons Attribution-NonCommercial-ShareAlike 4.0 International (<strong>CC BY-NC-SA 4.0</strong>).</li>
                <li><strong>Compact app database:</strong> <code>data/app_olist.duckdb</code> omits geolocation and review text to stay under 50 MB while producing identical revenue tool results.</li>
            </ul>
        </div>
        """,
        unsafe_allow_html=True,
    )
