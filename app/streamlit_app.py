"""RootCauseIQ Streamlit application entry point."""

from pathlib import Path
import sys
import streamlit as st

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.ui import inject_custom_css, render_footer
from app.views.benchmark import render_benchmark
from app.views.investigate import render_investigate
from app.views.method import render_method
from app.views.overview import render_overview
from app.views.test_it import render_test_it

PAGES = ("Overview", "Investigate", "Test it", "Benchmark", "Method")

st.set_page_config(
    page_title="RootCauseIQ — Revenue Root-Cause Analysis",
    page_icon="■",
    layout="wide",
    initial_sidebar_state="collapsed",
)

inject_custom_css()

if "active_page" not in st.session_state or st.session_state["active_page"] not in PAGES:
    st.session_state["active_page"] = "Overview"

st.markdown('<div class="rcq-brand">RootCauseIQ</div>', unsafe_allow_html=True)
st.markdown(
    '<div class="rcq-tagline">Deterministic revenue root-cause investigation with DuckDB SQL</div>',
    unsafe_allow_html=True,
)

nav_cols = st.columns(len(PAGES))
for col, page_name in zip(nav_cols, PAGES):
    is_active = st.session_state["active_page"] == page_name
    if col.button(
        page_name,
        key=f"nav_{page_name}",
        type="primary" if is_active else "secondary",
        use_container_width=True,
    ):
        st.session_state["active_page"] = page_name
        st.rerun()

st.markdown('<hr class="rcq-rule">', unsafe_allow_html=True)

active = st.session_state["active_page"]
if active == "Overview":
    render_overview()
elif active == "Investigate":
    render_investigate()
elif active == "Test it":
    render_test_it()
elif active == "Benchmark":
    render_benchmark()
else:
    render_method()

render_footer()
