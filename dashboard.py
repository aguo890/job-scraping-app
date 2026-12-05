import sys
import os

# Add the parent directory (root) to the Python path so we can find cv_bridge.py
current_dir = os.path.dirname(os.path.abspath(__file__))
parent_dir = os.path.dirname(current_dir)
sys.path.insert(0, parent_dir)

import streamlit as st
import pandas as pd
import json
import ast
from utils.ui_utils import format_status_df, inject_custom_css, sidebar_label, sidebar_lines, compact_metric_grid
from utils.viewport import dataframe_height_to_fit, viewport_height
from utils.data_manager import JobDataService


# Silence pandas downcasting warning
pd.set_option('future.no_silent_downcasting', True)

_POSTED_BLANK = frozenset({"", "none", "nat", "nan"})


def is_source_closed(row) -> bool:
    """True only for explicit False. Missing/None/True are not closed."""
    value = row.get("source_active") if hasattr(row, "get") else None
    if isinstance(value, bool):
        return value is False
    item = getattr(value, "item", None)
    if not callable(item):
        return False
    try:
        value = item()
    except Exception:
        return False
    return isinstance(value, bool) and value is False


def job_posting_url(row) -> str | None:
    """Specific posting URL, or None when closed (no '#' / generic board)."""
    if is_source_closed(row):
        return None
    url = row.get("url") if hasattr(row, "get") else None
    if url is None or (isinstance(url, float) and url != url):
        return "#"
    text = str(url).strip()
    if not text or text.lower() in _POSTED_BLANK:
        return "#"
    return text


def _nonempty_posted(series: pd.Series) -> pd.Series:
    as_str = series.astype("string")
    blank = as_str.isna() | as_str.str.strip().str.lower().isin(_POSTED_BLANK)
    return series.mask(blank)


def _parse_posted_strings(series: pd.Series) -> pd.Series:
    raw = _nonempty_posted(series)
    parsed = pd.to_datetime(raw, errors="coerce", format="ISO8601", utc=True)
    missing = parsed.isna() & raw.notna()
    if not missing.any():
        return parsed
    return parsed.fillna(pd.to_datetime(raw[missing], errors="coerce", utc=True))


def posted_datetimes(df: pd.DataFrame) -> pd.Series:
    """Canonical date_posted_iso first, then legacy date_posted. Unknown is NaT."""
    empty = pd.Series(pd.NaT, index=df.index, dtype="datetime64[ns, UTC]")
    parsed = empty
    if "date_posted_iso" in df.columns:
        parsed = _parse_posted_strings(df["date_posted_iso"])
    if "date_posted" in df.columns:
        parsed = parsed.fillna(_parse_posted_strings(df["date_posted"]))
    return parsed


try:
    from cv_bridge import CVOrchestrator
except ImportError:
    CVOrchestrator = None


# --- Configuration ---
# --- Configuration ---
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
TRACKING_FILE = os.path.join(BASE_DIR, "data", "tracking.json")
JOB_DATA_FILE = os.path.join(BASE_DIR, "data", "jobs_agg.json")

st.set_page_config(page_title="Job Hunter", layout="wide")

# Dashboard-Specific CSS (Passed to the global injector to prevent DOM clutter)
dashboard_css = """
/* Make ONLY the bottom action toolbar sticky, not every container */
[data-testid="stVerticalBlockBorderWrapper"]:has(button[key="status_selector"]),
[data-testid="stVerticalBlockBorderWrapper"]:has(button[key="ghost_status"]) {
    position: sticky;
    bottom: 20px;
    z-index: 100;
    background-color: white;
    box-shadow: 0 -5px 15px rgba(0,0,0,0.05);
    border-radius: 10px;
}
"""

# Global UI Inject (One single stMarkdownContainer for ALL styles)
inject_custom_css(dashboard_css)

from pathlib import Path
from config_utils import load_config, save_yaml_safely, FILTERING_PATH, load_user_prefs

# --- BYOA Onboarding Wizard ---
# [AI CONTEXT]: Detects new users (no CV YAML in rendercv/) and shows a guided
# "Bring Your Own Agent" wizard. Users copy engineered prompts into their own
# ChatGPT/Claude/DeepSeek, paste back the generated YAML, and we validate + save.

def is_new_user() -> bool:
    """
    Check if user has set up their Master CV yet.
    Leverages logic from CVOrchestrator to ensure consistency.
    """
    if not CVOrchestrator:
        return True
    try:
        orch = CVOrchestrator()
        return orch.base_cv_path is None
    except Exception:
        return True


@st.dialog("🚀 Welcome to Job Automation Suite!", width="large")
def onboarding_wizard():
    """BYOA Onboarding Wizard — zero API keys, zero dependencies."""
    from utils.onboarding_ui import render_wizard_ui
    render_wizard_ui(is_standalone=False)


# --- Trigger Onboarding ---
prefs = load_user_prefs()
if st.session_state.get("force_onboarding") or prefs.get("show_onboarding", True):
    onboarding_wizard()


def load_tracking():
    if os.path.exists(TRACKING_FILE):
        with open(TRACKING_FILE, 'r', encoding='utf-8') as f:
            return json.load(f)
    return {}

def save_tracking(data):
    with open(TRACKING_FILE, 'w', encoding='utf-8') as f:
        json.dump(data, f, indent=2)

# --- Main App ---

# Fetch Data Envelope via Centralized Service
# [AI CONTEXT]: Pass file mtime to handle cache invalidation for local files
data_file = getattr(JobDataService, 'JOB_DATA_FILE', JOB_DATA_FILE)
mtime = os.path.getmtime(data_file) if os.path.exists(data_file) else None
payload = JobDataService.fetch_dashboard_payload(file_mtime=mtime)
raw_data_obj = payload.get("data", pd.DataFrame())
is_mock = payload.get("is_mock", False)
df_jobs_raw = raw_data_obj.copy()

if df_jobs_raw.empty and not is_mock:
    st.warning("⚠️ No data found. Head to the Scraper page to start.")
    if st.button("🚀 Go to Scraper", width="stretch"):
        st.switch_page("pages/2_🚀_Scraper.py")
    st.stop()

# Initialize Tracking
tracking_data = JobDataService.load_tracking()
df_jobs = df_jobs_raw.copy()


# --- Merge Data ---
saved_map = {k: v.get('saved', False) for k, v in tracking_data.items()}
status_map = {k: v.get('status', 'New') for k, v in tracking_data.items()}
cv_status_map = {k: v.get('cv_status', 'Generic') for k, v in tracking_data.items()}
resume_map = {k: os.path.basename(v['cv_pdf_path']) if v.get('cv_pdf_path') else '' for k, v in tracking_data.items()}

df_jobs['Status'] = df_jobs['id'].map(status_map).fillna('New')
df_jobs['Status_Display'] = df_jobs['Status'].apply(format_status_df)
df_jobs['is_saved'] = df_jobs['id'].map(saved_map).fillna(False)
df_jobs['cv_status'] = df_jobs['id'].map(cv_status_map).fillna('Generic')
df_jobs['resume'] = df_jobs['id'].map(resume_map).fillna('')

# --- Prettify Title ---
def safe_extract_skills(tier_data):
    # If pandas loaded it as a string, evaluate it back into a dictionary
    if isinstance(tier_data, str):
        try:
            tier_data = ast.literal_eval(tier_data)
        except (ValueError, SyntaxError):
            return [] # Fail gracefully if the string is corrupt
            
    # Now that we are sure it's a dict, flatten it
    if isinstance(tier_data, dict):
        return [skill for tier in tier_data.values() for skill in tier]
        
    return []

# --- Prettify Title (Vectorized) ---
# Initialize with original title
df_jobs['display_title'] = df_jobs['title']

# 1. Prepend star if saved
if 'matched_tiers' in df_jobs.columns:
    df_jobs['Matched_Skills'] = df_jobs['matched_tiers'].apply(safe_extract_skills)
else:
    df_jobs['Matched_Skills'] = [[] for _ in range(len(df_jobs))]

# 1. Prepend star if saved
saved_mask = df_jobs['is_saved'] == True
df_jobs.loc[saved_mask, 'display_title'] = "⭐ " + df_jobs.loc[saved_mask, 'display_title']

# 2. Prepend Status Emojis
interview_mask = df_jobs['Status'] == 'Interviewing'
offer_mask = df_jobs['Status'] == 'Offer'

df_jobs.loc[interview_mask, 'display_title'] = "🎤 " + df_jobs.loc[interview_mask, 'display_title']
df_jobs.loc[offer_mask, 'display_title'] = "🎉 " + df_jobs.loc[offer_mask, 'display_title']

# Update the main title column
df_jobs['title'] = df_jobs['display_title']

# --- Sidebar: status only (actions live in the header row below) ---
with st.sidebar:
    # Calculate stats
    total_jobs = len(df_jobs)
    num_companies = df_jobs['company'].nunique()
    num_saved = int(df_jobs['is_saved'].sum())
    num_applied = len([v for v in tracking_data.values() if v.get('status') == 'Applied'])
    num_interviewing = len([v for v in tracking_data.values() if v.get('status') == 'Interviewing'])
    num_offers = len([v for v in tracking_data.values() if v.get('status') == 'Offer'])
    num_rejected = len([v for v in tracking_data.values() if v.get('status') == 'Rejected'])
    num_saved_unapplied = int((df_jobs['is_saved'] & (df_jobs['Status'] != 'Applied')).sum())
    avg_score = df_jobs['score'].mean()

    sidebar_label("📊 Quick Insights" + (" · ⚠️ mock data" if is_mock else ""))
    compact_metric_grid([
        ("Total Jobs", total_jobs), ("Companies", num_companies), ("⭐ Saved", num_saved),
        ("📝 Applied", num_applied), ("🎤 Interviewing", num_interviewing), ("🎉 Offers", num_offers),
        ("📋 To apply", num_saved_unapplied), ("❌ Rejected", num_rejected),
        ("Avg Score", f"{avg_score:.1f}"),
    ])

    dates = posted_datetimes(df_jobs).dropna()
    if not dates.empty:
        st.caption(f"📅 {dates.min().strftime('%b %d')} – {dates.max().strftime('%b %d, %Y')}")

    # --- System Status (Hardened SRE Dashboard) ---
    health = []
    app_config = load_config()
    if app_config.get('restrictions', {}).get('drop_restricted', False):
        health.append("🗑️ <b>Hard drop</b> active — restricted jobs dropped at ingest")

    data_source_origin = payload.get("source", "Local Disk")
    health.append(("🌐" if data_source_origin == "GitHub (Live)" else "📂") + f" <b>Source:</b> {data_source_origin}")

    backup_status = JobDataService.get_backup_status()
    b_msg = backup_status.get("status", "Unknown")
    b_time = backup_status.get("timestamp", "N/A")
    if b_msg == "success":
        health.append(f"💾 <b>DR Backup:</b> ✅ {b_time}")
    elif b_msg == "No Backup Found":
        health.append("💾 <b>DR Backup:</b> ⚠️ no sync detected")
    else:
        health.append(f"💾 <b>DR Backup:</b> ❌ {b_msg}")

    sidebar_label("⚙️ System Health")
    sidebar_lines(health)

    # Zero-height probe reporting window.innerHeight; used to size the jobs table to the viewport.
    browser_height = viewport_height()

# --- Header row: main view (left) + actions (right) ---
hdr_view, _, hdr_actions = st.columns([2.2, 0.2, 2.4], vertical_alignment="center")

with hdr_actions:
    act_refresh, act_master, act_play = st.columns(3)
    with act_refresh:
        if st.button("🔄 Refresh", type="primary", width="stretch", help="Force refresh data"):
            st.cache_data.clear()
            st.rerun()
    with act_master:
        if st.button("🛠️ Master CV", width="stretch", help="Edit Master Template"):
            st.query_params.update({"job_id": "master_cv"})
            st.session_state["active_job"] = {
                "id": "master_cv",
                "company": "[SYSTEM] MASTER RECORD",
                "title": "Base CV",
                "is_master": True
            }
            st.switch_page("pages/4_📝_CV_Editor.py")
    with act_play:
        if st.button("🧪 Playground", width="stretch", help="Scratch Pad"):
            st.query_params.update({"job_id": "playground"})
            st.session_state["active_job"] = {
                "id": "playground",
                "company": "[SYSTEM] PLAYGROUND",
                "title": "Scratch Pad",
                "is_playground": True
            }
            st.switch_page("pages/4_📝_CV_Editor.py")

with hdr_view:
    view_options = {
        "Feed": "🆕 Feed",
        "Shortlist": "⭐ Shortlist",
        "Tracking": "📝 Tracking",
        "All": "🗂️ All"
    }
    
    # Helper for query params compatibility
    def get_query_param(key, default):
        if hasattr(st, "query_params"):
            return st.query_params.get(key, default)
        elif hasattr(st, "experimental_get_query_params"):
            params = st.experimental_get_query_params()
            return params.get(key, [default])[0]
        return default

    def set_query_param(key, value):
        if hasattr(st, "query_params"):
            st.query_params[key] = value
        elif hasattr(st, "experimental_set_query_params"):
            st.experimental_set_query_params(**{key: value})

    # --- Robust View Persistence Logic ---
    # PRECEDENCE: 1. URL (Deep Link) -> 2. Persisted State (History) -> 3. Default
    # NOTE: Widget-bound keys (main_view_filter) are cleared by Streamlit when
    # navigating away. We use _persisted_view (non-widget) to survive page switches.
    current_url_view = get_query_param("view", None)
    persisted_view = st.session_state.get("_persisted_view", "Feed")

    if current_url_view and current_url_view in view_options:
        # Scenario A: URL present & valid (refresh or deep link) → URL is source of truth
        st.session_state.main_view_filter = current_url_view
        st.session_state._persisted_view = current_url_view
    elif persisted_view != "Feed":
        # Scenario B: URL empty, persisted state saved (navigated "Back") → restore
        set_query_param("view", persisted_view)
        st.session_state.main_view_filter = persisted_view
        st.session_state._persisted_view = persisted_view
    else:
        # Scenario C: Fresh start → default to Feed
        st.session_state.main_view_filter = "Feed"
        st.session_state._persisted_view = "Feed"
        set_query_param("view", "Feed")

    # --- Session State Init ---
    if "table_version" not in st.session_state:
        st.session_state.table_version = 0


    def update_view_param():
        view = st.session_state.main_view_filter
        st.session_state._persisted_view = view  # Persist to non-widget key
        set_query_param("view", view)

    # Use segmented_control if available (Streamlit 1.39+)
    if hasattr(st, "segmented_control"):
        selected_view = st.segmented_control(
            "Main View",
            options=list(view_options.keys()),
            format_func=lambda x: view_options[x],
            label_visibility="collapsed",
            key="main_view_filter",
            on_change=update_view_param
        )
    else:
        # Fallback for older Streamlit
        # Map string value to index for radio fallback if needed, 
        # though st.radio with key handles strings internally usually.
        # But `index` argument is integer.
        # However, if `key` is present in session_state, `index` is ignored.
        selected_view = st.radio(
            "Main View",
            options=list(view_options.keys()),
            format_func=lambda x: view_options[x],
            horizontal=True,
            label_visibility="collapsed",
            key="main_view_filter",
            on_change=update_view_param
        )

    # Contextual filters based on view
    hide_rejected = True
    hide_hidden = True
    if selected_view == "All":
        col_f1, col_f2 = st.columns(2)
        with col_f1:
            hide_rejected = st.checkbox("🚫 Hide Rejected", value=True, key="filter_hide_rejected")
        with col_f2:
            hide_hidden = st.checkbox("👻 Hide Hidden", value=True, key="filter_hide_hidden")



# --- Main Dashboard Area ---
# PURPOSELY HIDDEN (Architectural Decision) - Moving Scraper to a separate page. 
# DO NOT RE-ENABLE WITHOUT EXPLICIT USER CONSENT.
# st.title("🎯 Job Hunter Dashboard")

# Vertical space around the jobs table, so the table can be sized to fit the viewport
# (no main-area scrolling). Base = header row + search row + filters expander + caption
# (274px) + two toolbar rows + padding (208px) + the collapsed "Scoring Breakdown" expander
# shown when one job is selected (48px), measured in Streamlit 1.50 at default zoom.
# The selection-dependent part is reserved unconditionally: `height` is part of the
# dataframe's widget identity, so changing it on selection would reset the selection.
# Conditional banners add their own height below as they are rendered.
table_reserved_px = 530
if selected_view == "All":
    table_reserved_px += 46  # Hide Rejected / Hide Hidden checkbox row in the header

if is_mock:
    st.warning("⚠️ **[INTERNAL_TEST_STUB]** — Currently using generated mock data for UI testing. Scrape history unavailable.")
    st.divider()
    table_reserved_px += 90
else:
    # Check for Active Scraper
    if JobDataService.is_scraper_running():
        st.info("🚀 **Scraper In Progress:** The background engine is currently searching for new listings. Refresh in a few minutes.")
        st.divider()
        table_reserved_px += 90


# --- 🔍 PRIMARY DASHBOARD CONTROLS ---
# [AGENT_NOTE]: Elevated for top-level visibility and immediate discoverability.
cmd_col1, cmd_col2 = st.columns([2, 1])

with cmd_col1:
    # Title search (Primary Filter)
    search_query = st.text_input("🔍 Search Job Titles", key="filter_search", placeholder="e.g. intern, data, robotics...")

with cmd_col2:
    # Target Season (Primary Filter - Issue #22)
    # Defensive logic for empty stats or missing columns
    sel_seasons = []
    if 'Season_Display' in df_jobs.columns and not df_jobs['Season_Display'].isnull().all():
        all_seasons = sorted(df_jobs['Season_Display'].unique().tolist())
        if all_seasons:
            if "Other" in all_seasons:
                all_seasons.remove("Other")
                all_seasons.append("Other")
            sel_seasons = st.multiselect("Target Season", all_seasons, key="dashboard_season_filter", help="Filter by placement window (e.g. Summer 2026)")
        else:
            st.info("💡 No Seasons Found")
    else:
        st.info("💡 No Season Data")

# --- 🔍 PERSISTENT FILTERS (Architectural Refactor) ---
with st.expander("🔍 More Filters & Refinement", expanded=False):
    f_col1, f_col2, f_col3 = st.columns([1.5, 1.5, 2])
    
    with f_col1:
        # Status multi-select
        all_statuses = sorted(df_jobs['Status'].unique().tolist())
        sel_statuses = st.multiselect("Status", all_statuses, default=[], key="filter_status")
        
        # Company filter
        companies = ["All"] + sorted(df_jobs['company'].unique().tolist())
        sel_company = st.selectbox("Company", companies, key="filter_company")

    with f_col2:
        # Score filter (uses session state to survive page swap)
        @st.cache_data
        def get_max_score(score_series):
            # PATTERN: Memoization - Prevent expensive recalculation of max score
            if score_series is None or score_series.empty:
                return 100
            return int(score_series.max())
            
        max_score_found = get_max_score(df_jobs['score'])
        min_score = st.slider("Min Score", 0, max_score_found, key="filter_min_score")

    with f_col3:
        # Date and Mobility
        date_range = None
        dates = posted_datetimes(df_jobs).dropna()
        if not dates.empty:
            min_date, max_date = dates.min().date(), dates.max().date()
            date_range = st.date_input("📅 Date Range", value=(min_date, max_date), key="filter_date_range")
        
        # Mobility (Visa/ITAR)
        config = load_config()
        mobility_enabled = config.get('restrictions', {}).get('enabled', False)
        selected_mobility = [] 
        if mobility_enabled:
            mobility_options = {"🟢 Friendly": "FRIENDLY", "🟡 Neutral": "NEUTRAL", "🔴 Restricted": "RESTRICTED"}
            selected_labels = st.multiselect("Mobility", options=list(mobility_options.keys()), default=["🟢 Friendly", "🟡 Neutral"], key="filter_mobility")
            selected_mobility = [mobility_options[lb] for lb in selected_labels]


    # Reset Button for Convenience
    if st.button("🔄 Clear All Filters"):
        for key in ["filter_status", "filter_company", "filter_min_score", "filter_search", "filter_date_range", "filter_mobility", "dashboard_season_filter"]:
            if key in st.session_state: del st.session_state[key]
        st.rerun()


# --- Apply Filters ---
filtered_df = df_jobs.copy()

# 0. Mobility Column Injection (Defensive & Conditional)
if mobility_enabled and 'restriction_data' in filtered_df.columns:
    def get_mobility_display(x):
        if not isinstance(x, dict):
            return "🟡 Neutral"
        if x.get('restricted', False):
            return "🔴 Restricted"
        if x.get('friendly', False):
            return "🟢 Friendly"
        return "🟡 Neutral"
    
    filtered_df['Mobility'] = filtered_df['restriction_data'].apply(get_mobility_display)
    
    # Apply Filtering Logic (Stable Mapping)
    if selected_mobility:
        # Check against the raw enum in restriction_data for stability
        filtered_df = filtered_df[filtered_df['restriction_data'].apply(
            lambda x: x.get('mobility_status', 'NEUTRAL') if isinstance(x, dict) else 'NEUTRAL'
        ).isin(selected_mobility)]
elif 'Mobility' in filtered_df.columns:
    filtered_df = filtered_df.drop(columns=['Mobility'])

# 1. VIEW LOGIC (The Core "Inbox Zero" Flow)
if selected_view == "Feed":
    # Feed = New AND Not Saved AND Not Rejected AND Not Hidden
    # "Inbox Zero" - as soon as you save or apply, it leaves the feed.
    # Ghost-job gating (2026-12-05): employer-unlisted postings never surface here.
    filtered_df = filtered_df[
        (filtered_df['Status'] == 'New') & 
        (filtered_df['is_saved'] == False) &
        (filtered_df['Status'] != 'Rejected') &
        (filtered_df['Status'] != 'Hidden') &
        (~filtered_df.apply(is_source_closed, axis=1))
    ]

elif selected_view == "Shortlist":
    # Shortlist = Saved AND Not Applied/Interviewing/Offer
    # We want to see what we saved but haven't acted on yet.
    # We generaly exclude 'Rejected' here unless explicitly desired, but standard flow implies Shortlist is for "To Apply"
    # Ghost-job gating (2026-12-05): employer-unlisted postings never surface here.
    active_statuses = ['New', 'Saved'] 
    filtered_df = filtered_df[
        (filtered_df['is_saved'] == True) & 
        (filtered_df['Status'].isin(active_statuses)) &
        (~filtered_df.apply(is_source_closed, axis=1))
    ]

elif selected_view == "Tracking":
    # Tracking = Applied, Interviewing, Offer
    tracking_statuses = ['Applied', 'Interviewing', 'Offer']
    filtered_df = filtered_df[filtered_df['Status'].isin(tracking_statuses) & (filtered_df['Status'] != 'Hidden')]

elif selected_view == "All":
    # All = Everything (optionally hide rejected/hidden)
    if hide_rejected:
        filtered_df = filtered_df[filtered_df['Status'] != 'Rejected']
    if hide_hidden:
        filtered_df = filtered_df[filtered_df['Status'] != 'Hidden']


# 2. Refine Filters (Company, Score, etc. apply on top of the View)

# Score filter
filtered_df = filtered_df[filtered_df['score'] >= min_score]

# Company filter
if sel_company != "All":
    filtered_df = filtered_df[filtered_df['company'] == sel_company]

# Status multi-select (allows further drilling down within a view)
if sel_statuses:
    filtered_df = filtered_df[filtered_df['Status'].isin(sel_statuses)]

# Title search
if search_query:
    filtered_df = filtered_df[filtered_df['title'].str.contains(search_query, case=False, na=False)]

# Season filter
if sel_seasons:
    filtered_df = filtered_df[filtered_df['Season_Display'].isin(sel_seasons)]

# Date range filter
if date_range is not None:
    dates_parsed = posted_datetimes(filtered_df)
    if isinstance(date_range, tuple) and len(date_range) == 2:
        start_date, end_date = date_range
        mask = (dates_parsed.dt.date >= start_date) & (dates_parsed.dt.date <= end_date)
        filtered_df = filtered_df[mask | dates_parsed.isna()]

# Sort: Score first (highest match at top), then Status priority, then Saved
status_priority = {"Offer": 5, "Interviewing": 4, "Applied": 3, "New": 1, "Rejected": 0, "Hidden": -1}
filtered_df['status_prio'] = filtered_df['Status'].map(status_priority).fillna(1)
filtered_df = filtered_df.sort_values(by=["score", "status_prio", "is_saved", "date_posted"], ascending=[False, False, False, False]).reset_index(drop=True)


# --- TABLE ---
st.caption(f"Showing **{len(filtered_df)}** of {len(df_jobs)} jobs")

display_cols = ['url', 'score', 'title', 'company', 'location', 'date_posted', 'Matched_Skills', 'Mobility', 'id']

# AGENT_NOTE: Only show the user stages/status in the Tracking view to prevent clutter in the general Feed
if selected_view == "Tracking":
    display_cols.insert(1, 'Status_Display')

final_cols = [c for c in display_cols if c in filtered_df.columns]

event = st.dataframe(
    filtered_df[final_cols],
    on_select="rerun",
    selection_mode=["multi-row", "single-cell"],
    key=f"job_dashboard_table_{st.session_state.table_version}",
    column_config={
        "Mobility": st.column_config.TextColumn("🛂 Status", width="small", help="🟢 Friendly | 🟡 Neutral | 🔴 Restricted"),
        "url": st.column_config.LinkColumn("Link", display_text="Link"),
        # [REFACTORED]: Issue #20 - Progress Bar Scaling (Clamped dynamically)
        "score": st.column_config.ProgressColumn("Score", format="%d", min_value=0, max_value=max_score_found),
        "Matched_Skills": st.column_config.ListColumn("Matched Skills", width="medium"),
        "Status_Display": st.column_config.TextColumn("Stage"),
        "id": None
    },
    width="stretch",
    hide_index=True,
    height=dataframe_height_to_fit(table_reserved_px, browser_height)
)

# --- FOOTER ---
# --- FOOTER ---
# PURPOSELY HIDDEN (Architectural Decision) - Moving Scraper to a separate page. 
# DO NOT RE-ENABLE WITHOUT EXPLICIT USER CONSENT.
# st.caption("Job Tracker v2026.4.3 | Architecture by [DEEPMIND_ANTIGRAVITY]")




# --- ACTION TOOLBAR ---
# Extract selected row from either row selection OR cell click
selected_indices = []
if event.selection:
    if event.selection.rows:
        selected_indices = event.selection.rows
    elif event.selection.cells:
        # Cell click — extract the row index from the cell tuple (row, col)
        selected_indices = list(set(cell[0] for cell in event.selection.cells))

if selected_indices:
    # [FIX] Filter out indices that are no longer valid for the current filtered dataframe
    valid_indices = [i for i in selected_indices if i < len(filtered_df)]
    
    if valid_indices:
        num_selected = len(valid_indices)
        selected_ids = filtered_df.iloc[valid_indices]['id'].tolist()
        # Update selected_indices to only valid ones for downstream use if needed, 
        # though downstream mostly uses selected_ids.
        selected_indices = valid_indices 
    else:
        num_selected = 0
        selected_ids = []

    # THE SLEEK TOOLBAR (No extra st.write separator)
    with st.container(border=True):
        col1, col_save, col_hide, col3, col4 = st.columns([1, 1.2, 1.2, 1.5, 1.2], vertical_alignment="center")

        with col1:
            st.markdown(f"**{num_selected}** Selected")

        with col_save:
            if st.button("⭐ Save", width="stretch", help="Toggle Save"):
                for job_id in selected_ids:
                    if job_id not in tracking_data: tracking_data[job_id] = {}
                    current = tracking_data[job_id].get('saved', False)
                    tracking_data[job_id]['saved'] = not current
                JobDataService.save_tracking_atomically(tracking_data)
                st.session_state.table_version += 1
                st.rerun()


        with col_hide:
            if st.button("🚫 Hide", width="stretch", help="Hide from Feed"):
                for job_id in selected_ids:
                    if job_id not in tracking_data: tracking_data[job_id] = {}
                    tracking_data[job_id]['status'] = 'Hidden'
                    tracking_data[job_id]['saved'] = False # Usually if hiding, we don't want it saved
                JobDataService.save_tracking_atomically(tracking_data)
                st.session_state.table_version += 1
                st.rerun()


        with col3:
            new_status = st.selectbox(
                "Status",
                ["Applied", "Interviewing", "Offer", "Rejected", "New", "Hidden"],
                label_visibility="collapsed",
                key="status_selector"
            )

        with col4:
            if st.button("Update Status", type="primary", width="stretch"):
                for job_id in selected_ids:
                    if job_id not in tracking_data: tracking_data[job_id] = {}
                    tracking_data[job_id]['status'] = new_status
                    if new_status in ["Applied", "Interviewing", "Offer"]:
                        tracking_data[job_id]['saved'] = True
                    
                    # [CLEANUP] If job is moved to terminal state, remove drafts
                    if new_status in ["Applied", "Rejected", "Hidden"]:
                        JobDataService.cleanup_job_drafts(job_id)
                
                JobDataService.save_tracking_atomically(tracking_data)
                
                # Clear selection after action
                st.session_state.table_version += 1
                st.rerun()


    # --- CV Editor / Resume Navigation & Restriction Audit ---
    if num_selected == 1:
        selected_job_row = filtered_df.iloc[selected_indices[0]]
        
        # Restriction Audit Trail
        res_data = selected_job_row.get('restriction_data', {})
        if isinstance(res_data, dict) and res_data.get('restricted'):
            st.error(f"🚫 **Restricted Role:** {res_data.get('reason')}", icon="🚫")
        resume_file = selected_job_row.get('resume', '')
        has_resume = bool(resume_file)

        with st.container(border=True):
            col_cv1, col_cv2 = st.columns([3, 1], vertical_alignment="center")
            with col_cv1:
                company_name = selected_job_row.get('company', 'Unknown')
                job_title = selected_job_row.get('title', 'Unknown')
                display_url = job_posting_url(selected_job_row)
                closed = is_source_closed(selected_job_row)
                label = f"{company_name} — {job_title}"
                if display_url:
                    label = f"[{label}]({display_url})"
                if has_resume:
                    st.markdown(f"📄 **Resume**: `{resume_file}`  |  {label}")
                else:
                    st.markdown(f"📝 **No Resume Yet** |  {label}")
                if closed:
                    st.caption("No longer listed by employer")
            with col_cv2:
                btn_label = "📄 View Resume" if has_resume else "📝 Create Resume"
                if st.button(btn_label, type="primary", width="stretch"):
                    st.session_state["active_job"] = selected_job_row.to_dict()
                    st.switch_page("pages/4_📝_CV_Editor.py")
        
        # [AI CONTEXT: Scoring Transparency Breakdown]
        # Displays exactly which keywords triggered the scoring engine for each tier.
        matched_tiers = selected_job_row.get('matched_tiers', {})
        if isinstance(matched_tiers, dict) and any(matched_tiers.values()):
            with st.expander("🛠️ Scoring Breakdown", expanded=False):
                t_cols = st.columns(3)
                hints = {"tier1": "Foundation (+10)", "tier2": "Signal (+20)", "tier3": "Niche (+50)"}
                for i, tier in enumerate(["tier1", "tier2", "tier3"]):
                    with t_cols[i]:
                        st.markdown(f"**{hints[tier]}**")
                        skills = matched_tiers.get(tier, [])
                        if skills:
                            for s in skills: st.caption(f"• {s}")
                        else:
                            st.caption("No matches")
    else:
        with st.container(border=True):
            col_cv1, col_cv2 = st.columns([3, 1], vertical_alignment="center")
            with col_cv1:
                st.markdown("<span style='color:#bbb'>⚠️ Select only **1** job to view or create a resume</span>", unsafe_allow_html=True)
            with col_cv2:
                st.button("📝 Create Resume", type="primary", width="stretch", disabled=True, key="multi_cv")

else:
    # Empty-state: ghost versions of both toolbar rows (No extra st.write)
    with st.container(border=True):
        col1, col_save, col_hide, col3, col4 = st.columns([1, 1.2, 1.2, 1.5, 1.2], vertical_alignment="center")
        with col1:
            st.markdown("<span style='color:#bbb'>**0** Selected</span>", unsafe_allow_html=True)
        with col_save:
            st.button("⭐ Save", width="stretch", disabled=True, key="ghost_save")
        with col_hide:
            st.button("🚫 Hide", width="stretch", disabled=True, key="ghost_hide")
        with col3:
            st.selectbox("Status", ["Applied", "Interviewing", "Offer", "Rejected", "New", "Hidden"],
                         label_visibility="collapsed", disabled=True, key="ghost_status")
        with col4:
            st.button("Update Status", type="primary", width="stretch", disabled=True, key="ghost_update")

    with st.container(border=True):
        col_cv1, col_cv2 = st.columns([3, 1], vertical_alignment="center")
        with col_cv1:
            st.markdown("<span style='color:#bbb'>📝 Select a job to view or create a resume</span>", unsafe_allow_html=True)
        with col_cv2:
            st.button("📝 Create Resume", type="primary", width="stretch", disabled=True, key="ghost_cv")
