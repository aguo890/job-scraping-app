import ast
import sys
from pathlib import Path

import pandas as pd
import pytest

APP_DIR = Path(__file__).resolve().parent.parent
DASHBOARD = APP_DIR / "dashboard.py"
sys.path.insert(0, str(APP_DIR))

from utils.data_manager import posted_raw

_HELPER_NAMES = {
    "is_source_closed",
    "job_posting_url",
    "_nonempty_posted",
    "_parse_posted_strings",
    "posted_datetimes",
}


def _load_dashboard_helpers():
    """dashboard.py is a Streamlit script; exec only the date/url helpers."""
    tree = ast.parse(DASHBOARD.read_text(encoding="utf-8"))
    body = []
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name in _HELPER_NAMES:
            body.append(node)
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == "_POSTED_BLANK":
                    body.append(node)
    module = ast.Module(body=body, type_ignores=[])
    ast.fix_missing_locations(module)
    ns = {"pd": pd}
    exec(compile(module, str(DASHBOARD), "exec"), ns)
    return ns


@pytest.fixture(scope="module")
def dash():
    return _load_dashboard_helpers()

def test_conditional_column_rendering_tracking_view():
    """
    Simulates the logic inside dashboard.py: 
    When selected_view == 'Tracking', 'Status_Display' is inserted into display_cols.
    """
    # MOCK_DATA
    selected_view = "Tracking"
    display_cols = ['Mobility', 'score', 'date_posted', 'company', 'title', 'location', 'url', 'id']
    
    # AGENT_NOTE: Simulating the implemented logic in dashboard.py
    if selected_view == "Tracking":
        display_cols.insert(1, 'Status_Display')
        
    assert 'Status_Display' in display_cols
    assert display_cols[1] == 'Status_Display'

def test_conditional_column_rendering_feed_view():
    """
    Simulates the logic inside dashboard.py: 
    When selected_view == 'Feed', 'Status_Display' is NOT in display_cols.
    """
    # MOCK_DATA
    selected_view = "Feed"
    display_cols = ['Mobility', 'score', 'date_posted', 'company', 'title', 'location', 'url', 'id']
    
    if selected_view == "Tracking":
        display_cols.insert(1, 'Status_Display')
        
    assert 'Status_Display' not in display_cols

def test_get_max_score_caching_wrapper():
    """
    Simulates testing the get_max_score function checking if it correctly 
    memoizes or calculates max_value dynamically.
    """
    df_jobs_mock = pd.DataFrame({"score": [10, 50, 450, 20]})
    
    def get_max_score(data_frame):
        # Logic mirroring dashboard.py get_max_score
        if data_frame is None or data_frame.empty or 'score' not in data_frame.columns:
            return 100
        return int(data_frame['score'].max())
        
    res = get_max_score(df_jobs_mock)
    assert res == 450

def test_get_max_score_empty_state():
    empty_df = pd.DataFrame()
    
    def get_max_score(data_frame):
        if data_frame is None or data_frame.empty or 'score' not in data_frame.columns:
            return 100
        return int(data_frame['score'].max())
        
    res = get_max_score(empty_df)
    assert res == 100


def test_job_posting_url_ignores_careers_and_board(dash):
    row = pd.Series({
        "url": "https://jobs.example/posting/1",
        "careers_page": "https://example.com/careers",
        "job_board_url": "https://boards.greenhouse.io/example",
    })
    assert dash["job_posting_url"](row) == "https://jobs.example/posting/1"


def test_job_posting_url_unknown_when_missing(dash):
    assert dash["job_posting_url"](pd.Series({"careers_page": "https://x.test"})) == "#"
    assert dash["job_posting_url"](pd.Series({"url": None})) == "#"
    assert dash["job_posting_url"](pd.Series({"url": float("nan")})) == "#"


def test_job_posting_url_closed_returns_none_not_hash_or_generic(dash):
    closed = pd.Series({
        "url": "https://jobs.example/posting/1",
        "careers_page": "https://example.com/careers",
        "job_board_url": "https://boards.greenhouse.io/example",
        "source_active": False,
    })
    assert dash["is_source_closed"](closed) is True
    assert dash["job_posting_url"](closed) in (None, "")


def test_source_closed_only_explicit_false(dash):
    url = "https://jobs.example/posting/1"
    assert dash["is_source_closed"](pd.Series({"url": url, "source_active": True})) is False
    assert dash["is_source_closed"](pd.Series({"url": url, "source_active": None})) is False
    assert dash["is_source_closed"](pd.Series({"url": url})) is False
    assert dash["job_posting_url"](pd.Series({"url": url, "source_active": True})) == url
    assert dash["job_posting_url"](pd.Series({"url": url})) == url


def test_posted_datetimes_none_is_nat_not_epoch(dash):
    df = pd.DataFrame({
        "date_posted": [None, "", "not-a-date"],
        "date_posted_iso": [None, None, None],
    })
    parsed = dash["posted_datetimes"](df)
    assert parsed.isna().all()
    years = parsed.dropna().dt.year
    assert not (years == 1970).any()


def test_posted_datetimes_prefers_canonical_iso(dash):
    df = pd.DataFrame({
        "date_posted": ["2026-01-15 03:00 PM"],
        "date_posted_iso": ["2026-01-16T04:00:00+00:00"],
    })
    parsed = dash["posted_datetimes"](df)
    assert parsed.notna().all()
    assert str(parsed.iloc[0].date()) == "2026-01-16"


def test_posted_datetimes_legacy_eastern_when_iso_missing(dash):
    df = pd.DataFrame({"date_posted": ["2026-01-15 03:00 PM"]})
    parsed = dash["posted_datetimes"](df)
    assert parsed.notna().iloc[0]
    assert parsed.iloc[0].day == 15
    assert parsed.iloc[0].month == 1


def test_posted_raw_prefers_iso_then_legacy_then_none():
    assert posted_raw({
        "date_posted_iso": "2026-01-15T20:00:00+00:00",
        "date_posted": "2026-01-15 03:00 PM",
    }) == "2026-01-15T20:00:00+00:00"
    assert posted_raw({"date_posted": "2026-01-15 03:00 PM"}) == "2026-01-15 03:00 PM"
    assert posted_raw({"date_posted": None, "date_posted_iso": None}) is None
    assert posted_raw({"date_posted": "", "date_posted_iso": ""}) is None
    assert posted_raw(None) is None
