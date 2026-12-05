import sys
import os

# Add the parent directory (root) to the Python path so we can find cv_bridge.py
# CV_Editor is in pages/, so we need to go up TWO levels
current_dir = os.path.dirname(os.path.abspath(__file__))
parent_dir = os.path.dirname(current_dir)  # job-scraping-app/
root_dir = os.path.dirname(parent_dir)     # Job-Automation-Suite/
sys.path.insert(0, root_dir)

import streamlit as st
import base64
import json
import time
import re
from datetime import datetime
import streamlit.components.v1 as components
from config_utils import load_user_prefs, save_user_pref

def show_premium_toast(message="Render Complete", duration_ms=2000):
    # AI-CONTEXT: Custom toast implementation bypassing st.toast to avoid React state conflicts.
    # Uses a self-destructing HTML/JS payload for precise timing and CSS isolation.
    # We use window.parent.document to ensure the toast renders over the main Streamlit app.
    # Includes cleanup logic to prevent overlapping/bloated toasts in rapid rendering scenarios.
    
    toast_html = f"""
    <script>
        (function() {{
            const doc = window.parent.document;
            const toastId = 'custom-premium-toast';
            
            // Cleanup: Destroy the old toast instantly if it exists
            const existingToast = doc.getElementById(toastId);
            if (existingToast) {{
                existingToast.remove();
            }}
            
            // Create the new toast container
            const toast = doc.createElement('div');
            toast.id = toastId;
            toast.innerText = "{message}";
            
            // Apply Premium Glassmorphic CSS directly
            Object.assign(toast.style, {{
                position: 'fixed',
                bottom: '24px',
                right: '24px',
                background: 'rgba(46, 204, 113, 0.85)',
                backdropFilter: 'blur(8px)',
                WebkitBackdropFilter: 'blur(8px)',
                color: 'white',
                padding: '12px 24px',
                borderRadius: '8px',
                fontFamily: 'sans-serif',
                fontWeight: '500',
                boxShadow: '0 4px 12px rgba(0,0,0,0.15)',
                zIndex: '999999',
                transition: 'opacity 0.4s ease, transform 0.4s ease',
                opacity: '0',
                transform: 'translateY(20px)'
            }});
            
            doc.body.appendChild(toast);
            
            // Trigger entry animation
            setTimeout(() => {{
                if (doc.getElementById(toastId) === toast) {{
                    toast.style.opacity = '1';
                    toast.style.transform = 'translateY(0)';
                }}
            }}, 50);
            
            // Trigger exit animation and complete DOM removal
            setTimeout(() => {{
                if (doc.getElementById(toastId) === toast) {{
                    toast.style.opacity = '0';
                    toast.style.transform = 'translateY(20px)';
                    setTimeout(() => toast.remove(), 400); 
                }}
            }}, {duration_ms});
        }})();
    </script>
    """
    components.html(toast_html, height=0, width=0)

from utils.ui_utils import inject_custom_css, sidebar_label, copy_button

try:
    from cv_bridge import CVOrchestrator, resume_download_name
except ImportError:
    CVOrchestrator = None
    def resume_download_name(*, person, company='', title='', mode='job'):
        return f'{(person or "Resume").strip()} CV.pdf'

try:
    import ai_tailor
except ImportError:
    ai_tailor = None

# AI-CONTEXT: Native Streamlit Modal (Lightbox) for Full-Screen PDF viewing.
# Using width="large" ensures it takes up maximum screen real estate.
# This function is defined at the TOP of the file to ensure it's in memory 
# before any layout blocks (sidebar/main) try to call it.
@st.dialog(" ", width="large")
def show_fullscreen_preview(pdf_bytes):
    # AI-CONTEXT: Custom close button removed. Relying on native dialog 'X' header.
    base64_pdf = base64.b64encode(pdf_bytes).decode('utf-8')
    
    # AI-CONTEXT: Iframe height bumped to 85vh to maximize space.
    pdf_display = f'<iframe src="data:application/pdf;base64,{base64_pdf}" width="100%" height="85vh" style="border-radius: 8px; border: none;" type="application/pdf"></iframe>'
    st.markdown(pdf_display, unsafe_allow_html=True)

# Shared by the sidebar one-click Copy button and the guide dialog.
AI_PROMPT_GUIDE_TEXT = """**Role:** Act as a ruthless Executive Recruiter and Resume Strategist who specializes in placing candidates in top-tier tech and business roles.

**Goal:** Rewrite my resume to ensure I get an interview. Optimize for both the ATS and the human recruiter who spends 6 seconds scanning.

**Philosophy:** Maximum Impact, Zero Fluff. Frame every experience in the most impressive light possible without fabricating facts that will fail a background check.

**CRITICAL INPUT RULES:**
- My **Master CV YAML** is a long multi-angle *capability inventory* — REFRAME + SELECT; do not dump every bullet.
- Master is the ONLY source of claims about *me* (companies, titles, work done, metrics).
- Use web search for company/role market truth. Never invent that I used a tool just because research found it.

**Instructions:**

**PHASE 0: INFORMATION GATHERING (DO THIS FIRST — USE WEB SEARCH)**
Do not draft the resume yet. Research *more than the JD*. JDs often omit real stack, tools, domain, and what the team actually needs.

Using web search, gather and write a short **Role Intelligence Brief**:
1. **Company context:** product domain, stage, engineering culture, relevant recent news.
2. **What they actually use:** tech stack, infra, tools, protocols, platforms (careers pages, engineering blogs, talks, GitHub, job postings for *similar* roles, levels.fyi/team posts, vendor case studies).
3. **What this role needs:** hard skills, domain knowledge, soft signals (ownership, on-call, OT/field, etc.) beyond keyword lists in the JD.
4. **JD gaps:** list skills/tools that appear in market signals but are *missing or vague* in the pasted JD.
5. **Priority keywords:** Top 8–12 hard skills/terms ranked by (a) explicit in JD, then (b) strongly supported by research.

Sources: prefer primary/recent signals. Note uncertainty. If search is unavailable, say so and proceed from JD only.

**PHASE 1: THE STRATEGY**
Combine the JD + Role Intelligence Brief. Identify the top 5 Hard Skills/Keywords that should *anchor* the resume (must be honest against Master).
Pick 1–2 **angles** from my Master (e.g. backend, OT/controls, infra, 0→1 product, cross-team speed) that best match this role. State what you will emphasize vs de-emphasize.

**PHASE 2: DRAFTING RULES**
1. **THE VISUAL ANCHORING RULE:**
   Apply bold formatting (`**like this**`) strictly to:
   - ALL Metrics & Numbers (e.g., **20%**, **$1.5M**, **50+ users**).
   - Hard Skills & Tech Stack matching the JD/research *when Master supports them*.
   - Do NOT bold soft words.

2. **THE GOOGLE XYZ FORMULA:**
   Structure bullets as: "Accomplished [X] as measured by [Y], by doing [Z]." Prefer dense one-idea bullets.

3. **THE KEYWORD MATCH RULE:**
   Prefer JD terminology when accurate; use research keywords only if they honestly map to Master experience.

4. **AGGRESSIVE REFRAMING (The Stretch):**
   Transform passive tasks into high-impact achievements. Remove weak verbs (Learned, Helped, Supported) and replace with (Built, Engineered, Spearheaded).
   Stretch framing is OK; inventing employers, titles, tools I never used, or fake metrics is NOT.

5. **QUANTIFY WHEN GROUNDED:**
   Prefer real metrics from Master. If a number is missing, only estimate when clearly defensible — never invent metrics that would fail a reference check.

6. **CITE TAG RULE:**
   If the source text contains `[cite_start]` or `[cite: N]` tags:
   - They MUST be placed INSIDE the quote marks of the YAML value.
   - NEVER place tags outside of the quote marks or before a YAML key.
   - **Negative Constraint:** DO NOT start any YAML line with a square bracket `[` unless it is part of a quoted string.

7. **LIMITATIONS:**
   - Do not change official company names or job titles from Master.
   - Do not claim tools/skills only found in research unless Master supports them (list those as gaps instead).
   - [INSERT YOUR CONSTRAINTS HERE, e.g., "Do not claim experience past my current role date"]

8. **FORMATTING PRESERVATION (STRICT):**
   The generated YAML MUST include this exact design/settings configuration to ensure a 1-page high-impact layout:
   ```yaml
   design:
     theme: sb2nov
     page:
       top_margin: 0.5in
       bottom_margin: 0.5in
       left_margin: 0.5in
       right_margin: 0.5in
       show_footer: false
     typography:
       font_size:
         name: 11pt
         body: 10pt
         section_titles: 12pt
       line_spacing: 0.5em
     section_titles:
       space_above: 0.3cm
       space_below: 0.2cm
     sections:
       space_between_regular_entries: 0.2cm
     header:
       space_below_name: 0.2cm
       space_below_headline: 0.2cm
       space_below_connections: 0.2cm
     entries:
       side_space: 0cm
   settings:
     render_command:
       pdf_path: "rendercv_output/tailored_cv.pdf"
       png_path: "rendercv_output/tailored_cv.png"
   ```

**OUTPUT FORMAT:**
1. **Role Intelligence Brief** (from Phase 0): company context, stack/tools they use, role needs, JD gaps, priority keywords.
2. **Strategy Brief:** Top 5 keywords + chosen Master angles + what you emphasized.
3. **The Resume:** Clean RenderCV YAML.
4. **Gap Analysis:** Skills research/JD want that Master does not support (interview prep).

**INPUT DATA:**
[PASTE MASTER CV YAML HERE]
[PASTE JOB DESCRIPTION HERE]
[OPTIONAL: company name + job title + location if not obvious from JD]
"""


@st.dialog("📘 AI Prompt Guide", width="large")
def show_ai_prompt_guide():
    intro, copy_col = st.columns([4, 1], vertical_alignment="center")
    with intro:
        st.markdown(
            "Paste this prompt into your favorite AI model with **web search** "
            "(ChatGPT, Claude, Gemini, Grok, etc.) alongside the **Job Description** and your "
            "**Master CV** YAML. The model must research beyond the JD first."
        )
    with copy_col:
        copy_button(AI_PROMPT_GUIDE_TEXT, "📋 Copy prompt", primary=True)
    st.code(AI_PROMPT_GUIDE_TEXT, language="markdown")

st.set_page_config(page_title="CV Editor", layout="wide")

# Workshop-Specific CSS
workshop_css = """
.stMain {
    min-height: 100vh !important;
}

/* Workshop-specific container overrides */
.stMainBlockContainer {
    padding-bottom: 0rem !important;
    max-width: 100% !important;
}

/* AI-CONTEXT: Force Streamlit dialogs (modals) to act as true full-screen lightboxes. */
/* This MUST be applied globally to override React's pre-calculated boundaries on load. */
div[role="dialog"] {
    width: 95vw !important;
    max-width: 95vw !important;
    height: 95vh !important;
    max-height: 95vh !important;
}

/* AI-CONTEXT: The Ultimate Hammer. */
div[role="dialog"] iframe {
    height: 85vh !important;
    min-height: 85vh !important;
}

/* AI-CONTEXT: The stDialogHeader hiding rule was REMOVED here to restore 
   the native 'X' close button in the top right corner. */

/* AI-CONTEXT: Lock the internal dialog scroll to prevent ugly double-scrollbars */
div[role="dialog"] [data-testid="stDialogContent"] {
    overflow: hidden !important;
    padding-bottom: 0px !important;
}

/* Zero out inner padding to ensure 100% content occupancy */
div[role="dialog"] > div > div {
    padding: 0 !important;
}

/* AI-CONTEXT: Hide the specific title text (h2) while keeping the header visible 
   to preserve the native 'X' close button. */
div[role="dialog"] [data-testid="stDialogHeader"] h2 {
    display: none !important;
}

/* [AI CONTEXT: Fix Segmented Control Dead Space via Absolute Overlay] */
/* 1. Make the outer label the anchor point for the overlay */
div[data-testid="stSegmentedControl"] label {
    position: relative !important;
    cursor: pointer !important;
}

/* 2. Create an invisible pseudo-element attached to the text that stretches to the absolute edges of the label */
div[data-testid="stSegmentedControl"] label p::before,
div[data-testid="stSegmentedControl"] label span::before {
    content: "" !important;
    position: absolute !important;
    top: 0 !important;
    left: 0 !important;
    right: 0 !important;
    bottom: 0 !important;
    z-index: 10 !important;
}

/* 3. [AI CONTEXT: Fix Double-Click Phase 1 - Hitbox Anchoring]
   Prevents the overlay from "jumping" when the button is depressed into its :active state. */
div[data-testid="stSegmentedControl"] label:active::before {
    transform: none !important;
}

/* [AI CONTEXT: Fix Code Editor custom buttons text/icons blocking click events. 
   Ensures clicks on the "Save & Render" text or Play icon are captured by the button container.] */
.code_editor-buttons-container button * {
    pointer-events: none !important;
}
"""

# Global UI Inject (includes transparent toolbar + workshop styles)
inject_custom_css(workshop_css)

# --- 1. Navigation Guard (with URL persistence) ---
SPECIAL_ROUTING_JOBS = {
    "master_cv": {
        "id": "master_cv",
        "company": "[SYSTEM] MASTER RECORD",
        "title": "Base CV",
        "is_master": True
    },
    "playground": {
        "id": "playground",
        "company": "[SYSTEM] PLAYGROUND",
        "title": "Scratch Pad",
        "is_playground": True
    }
}

def load_job_by_id(job_id):
    """Look up a job from jobs_agg.json by its id."""
    if job_id in SPECIAL_ROUTING_JOBS:
        return SPECIAL_ROUTING_JOBS[job_id]

    jobs_file = os.path.join(parent_dir, "data", "jobs_agg.json")
    if not os.path.exists(jobs_file):
        return None
    try:
        with open(jobs_file, "r", encoding="utf-8") as f:
            data = json.load(f)
        for job in data.get("jobs", []):
            if job.get("id") == job_id:
                return job
    except Exception:
        pass
    return None

# --- Draft Management Persistence ---
def get_draft_path(job_id):
    """Returns path to the temporary draft file."""
    if job_id in SPECIAL_ROUTING_JOBS:
        return None
    return os.path.join(orchestrator.output_dir, f"{job_id}_Draft.yaml")

def save_draft_to_disk(job_id, content):
    """Explicitly persists the current buffer to disk."""
    path = get_draft_path(job_id)
    if path:
        try:
            with open(path, 'w', encoding='utf-8') as f:
                f.write(content)
            return True
        except Exception as e:
            st.error(f"Failed to save draft: {e}")
    return False

def load_cv_content(job_id):
    """
    Implements High-Reliability Recovery Pattern:
    1. Session State (Current Buffer)
    2. Disk Draft (_Draft.yaml)
    3. Tailored CV ({job_id}.yaml)
    4. Master CV
    """
    # 1. Session State (Memory Buffer)
    buffer_key = f"buffer_{job_id}"
    if buffer_key in st.session_state:
        return st.session_state[buffer_key]
    
    # 2. Disk Draft
    dp = get_draft_path(job_id)
    if dp and os.path.exists(dp):
        try:
            with open(dp, 'r', encoding='utf-8') as f:
                return f.read()
        except Exception:
            pass
            
    # 3 & 4. Orchestrator Logic (Tailored or Master)
    # # AGENT_NOTE: The orchestrator load_job_cv method is the final fallback 
    # ensuring that if all session state and disk drafts are missing, 
    # we still have the original source.
    return orchestrator.load_job_cv(job_id)

# --- Robust Data Loading ---
# PRECEDENCE: 1. URL (Deep Link/Refresh) -> 2. Session State (Dashboard Nav) -> 3. Error
url_job_id = st.query_params.get("job_id")
state_job = st.session_state.get("active_job")

# SCENARIO A: URL present (deep link, refresh, or shared link)
if url_job_id:
    # If URL disagrees with state, URL wins — re-fetch from data
    if not state_job or str(state_job.get("id")) != str(url_job_id):
        recovered_job = load_job_by_id(url_job_id)
        if recovered_job:
            st.session_state["active_job"] = recovered_job
        else:
            st.warning(f"Job `{url_job_id}` not found in data. Return to Dashboard.")
            if st.button("⬅️ Back to Dashboard"):
                st.switch_page("dashboard.py")
            st.stop()
    # Ensure URL stays set for refresh consistency
    st.query_params["job_id"] = url_job_id

# SCENARIO B: No URL, but state exists (navigated from dashboard)
elif state_job:
    # Self-Healing: restore URL from state
    st.query_params["job_id"] = state_job.get("id", "")

# SCENARIO C: Nothing — no URL, no state
else:
    st.info("👋 No job selected. Choose a job from the Dashboard to tailor your CV.")
    st.markdown("---")

    col_master, col_playground = st.columns(2)
    with col_master:
        st.write("Edit the **Master CV Source** directly. Changes affect all future CV generations.")
        if st.button("🛠️ Edit Master CV Source", type="secondary", width="stretch"):
            st.session_state["active_job"] = SPECIAL_ROUTING_JOBS["master_cv"]
            st.rerun()
    with col_playground:
        st.write("Open a **Playground** to draft a CV from your template without affecting anything.")
        if st.button("🧪 Playground", type="secondary", width="stretch"):
            st.session_state["active_job"] = SPECIAL_ROUTING_JOBS["playground"]
            st.rerun()

    st.markdown("---")
    if st.button("⬅️ Back to Dashboard"):
        st.switch_page("dashboard.py")
    st.stop()

if not CVOrchestrator:
    st.error("CVOrchestrator could not be imported. Check cv_bridge.py.")
    st.stop()

job = st.session_state["active_job"]
job_id = job.get("id", "unknown_id")
company = job.get("company", "Unknown Company")
title = job.get("title", "N/A")
is_master = job.get("is_master", False)
is_playground = job.get("is_playground", False)

# --- 2. Restriction Warning ---
res_data = job.get("restriction_data", {})
if isinstance(res_data, dict) and res_data.get("restricted"):
    st.warning(f"⚠️ **Restriction Alert:** {res_data.get('reason')}. Please ensure you meet the eligibility requirements before tailoring.", icon="⚠️")

# --- 2. Initialize Orchestrator ---
# Uses default discovery logic
orchestrator = CVOrchestrator()

# [UX FIX]: If no Master CV is found, show a helpful prompt instead of letting the UI crash or show error strings.
if orchestrator.base_cv_path is None:
    st.title("📄 CV Editor")
    st.error("### ⚠️ Master CV Not Found")
    st.markdown("""
    It looks like you haven't set up your Master CV yet, or it's not in the `rendercv/` folder. 
    A valid Master CV (a YAML file with a `cv:` root key) is required to use the editor and generate tailored resumes.
    """)
    
    col1, col2 = st.columns([1, 1])
    with col1:
        if st.button("🚀 Set up My Resume (Import)", type="primary", use_container_width=True):
            st.switch_page("pages/5_📥_Import_Resume.py")
    with col2:
        if st.button("⬅️ Back to Dashboard", use_container_width=True):
            st.switch_page("dashboard.py")
    st.stop()

# --- 3. Load State (with Job Switch Detection) ---
if "current_editing_job_id" not in st.session_state:
    st.session_state["current_editing_job_id"] = None

if "editor_version" not in st.session_state:
    st.session_state["editor_version"] = 0

# If we switched jobs, force a reload and persist old draft
if st.session_state["current_editing_job_id"] != job_id:
    # --- Auto-Save Old Job Draft before switching ---
    old_id = st.session_state["current_editing_job_id"]
    if old_id and old_id in st.session_state.get("active_job", {}).get("id", ""): # Check if it's a real job
         # This is tricky because the old content is in the widget
         pass

    # --- Reset Playground if entering it ---
    if is_playground:
        orchestrator.reset_playground()
        
    # Clear old state and Load fresh recovery
    content = load_cv_content(job_id)
    st.session_state["editor_yaml"] = content
    st.session_state["yaml_editor"] = content
    # # AGENT_NOTE: When switching between Stacked and Tabbed modes, the 
    # code_editor component may be unmounted. We MUST preserve the buffer 
    # in st.session_state[f"buffer_{job_id}"] to prevent data loss.
    st.session_state[f"buffer_{job_id}"] = content
    st.session_state["current_editing_job_id"] = job_id
    
    # Clear PDF state so we don't show wrong PDF
    st.session_state.pop("current_pdf", None)
    st.session_state.pop("render_status", None)
    st.session_state.pop("ai_strategy", None)

# [AI CONTEXT: Dynamic Naming Fix #17]
def get_user_name_from_yaml(yaml_content):
    """Safely extracts name from RenderCV YAML for generic filename generation."""
    try:
        import yaml as pyyaml
        data = pyyaml.safe_load(yaml_content)
        name = data.get("cv", {}).get("name", "User")
        return name
    except Exception:
        return "User"

# Ensure editor_yaml is loaded if it's missing (e.g. first run)
if "editor_yaml" not in st.session_state:
    st.session_state["editor_yaml"] = orchestrator.load_job_cv(job_id)

# --- Theme Swapping Logic ---
def get_theme_from_yaml(yaml_content):
    """Robustly extracts theme name from RenderCV YAML."""
    import re
    # Matches theme: classic or theme: "classic" or theme: 'classic'
    match = re.search(r'(?m)^\s*theme\s*:\s*["\']?([a-zA-Z0-9_-]+)["\']?', yaml_content)
    if match:
        return match.group(1)
    return "classic"

def apply_theme_to_yaml(yaml_content, theme_name):
    """Robustly replaces the theme value in RenderCV YAML while preserving whitespace and comments."""
    import re
    # Pattern captures the prefix (theme: ) and matches everything until the end of the line (including potential comments)
    # but we only want to replace the value part.
    # To be safe, we'll use same capturing group logic.
    pattern = r'(?m)^(\s*theme\s*:\s*).+'
    replacement = rf'\g<1>{theme_name}'
    return re.sub(pattern, replacement, yaml_content)

if "is_rendering" not in st.session_state:
    st.session_state["is_rendering"] = False

if st.session_state.pop("render_success_toast", False):
    show_premium_toast("✅ Render Complete! 📄", 2000)

# --- PDF availability (shared by header toolbar + preview) ---
display_path = st.session_state.get("current_pdf")
if not display_path:
    potential_path = os.path.join(orchestrator.output_dir, f"{job_id}.pdf")
    if os.path.exists(potential_path):
        display_path = potential_path
pdf_available = bool(display_path and os.path.exists(display_path))

# --- HEADER ROW 1: context (left) + navigation (right) ---
hdr_ctx, hdr_nav = st.columns([2.6, 2.4], vertical_alignment="center")
with hdr_ctx:
    if is_master:
        st.markdown(f"#### 🛠️ Master CV &nbsp;<span style='opacity:.55;font-weight:400;font-size:.8rem'>`{job_id}`</span>", unsafe_allow_html=True)
        st.caption("⚠️ Editing the Master CV source — changes affect **all** future generations.")
    elif is_playground:
        st.markdown(f"#### 🧪 Playground &nbsp;<span style='opacity:.55;font-weight:400;font-size:.8rem'>`{job_id}`</span>", unsafe_allow_html=True)
        st.caption("Temporary workspace — your Master CV is safe.")
    else:
        st.markdown(f"#### 📝 {company} &nbsp;<span style='opacity:.55;font-weight:400;font-size:.8rem'>`{job_id}`</span>", unsafe_allow_html=True)
        st.caption(f"**Role:** {title}")
with hdr_nav:
    nav_back, nav_master, nav_play = st.columns(3)
    with nav_back:
        if st.button("⬅️ Dashboard", width="stretch", help="Back to Dashboard"):
            if is_master or is_playground:
                # Clear special mode state on exit
                st.session_state.pop("active_job", None)
                st.session_state.pop("current_editing_job_id", None)
            st.switch_page("dashboard.py")
    with nav_master:
        if st.button("🛠️ Master CV", width="stretch", help="Edit Master Template", key="editor_nav_master", disabled=is_master):
            st.query_params.update({"job_id": "master_cv"})
            st.session_state["active_job"] = SPECIAL_ROUTING_JOBS["master_cv"]
            st.rerun()
    with nav_play:
        if st.button("🧪 Playground", width="stretch", help="Scratch Pad", key="editor_nav_playground", disabled=is_playground):
            st.query_params.update({"job_id": "playground"})
            st.session_state["active_job"] = SPECIAL_ROUTING_JOBS["playground"]
            st.rerun()

# --- HEADER ROW 2: document actions (rendered later next to the view toggle) ---
def render_document_actions():
    """Save Draft / Download / Full Screen / Mark as Applied. Called from the workspace header."""
    act_save, act_dl, act_fs, act_applied = st.columns([1, 1, 1, 1.25])
    with act_save:
        if st.button("💾 Save Draft", help="Persist changes to disk draft file", width="stretch"):
            content_to_save = st.session_state.get("yaml_editor", "")
            if save_draft_to_disk(job_id, content_to_save):
                st.toast("Draft saved to disk! 📦")

    if pdf_available:
        user_name = get_user_name_from_yaml(st.session_state["editor_yaml"])
        mode = 'master' if is_master else ('playground' if is_playground else 'job')
        nice_filename = resume_download_name(
            person=user_name, company=company, title=title, mode=mode,
        )
        mtime = int(os.path.getmtime(display_path))
        with open(display_path, "rb") as f:
            pdf_data = f.read()
        with act_dl:
            st.download_button(
                "⏳ Rendering..." if st.session_state["is_rendering"] else "⬇️ Download",
                data=pdf_data,
                file_name=nice_filename,
                mime="application/pdf",
                width="stretch",
                key=f"dl_{job_id}_{mtime}",
                disabled=st.session_state["is_rendering"]
            )
        with act_fs:
            if st.button("🔍 Full Screen", width="stretch", disabled=st.session_state["is_rendering"]):
                show_fullscreen_preview(pdf_data)
    else:
        with act_dl:
            st.button("⬇️ Download", width="stretch", disabled=True, help="Render a PDF first (Save & Render)")
        with act_fs:
            st.button("🔍 Full Screen", width="stretch", disabled=True, help="Render a PDF first (Save & Render)")

    with act_applied:
        # Disable "Mark as Applied" in master/playground mode
        if st.button("🚀 Mark as Applied", type="primary", width="stretch",
                     help="Not available in this mode." if (is_master or is_playground) else "Mark as Applied and return to Dashboard",
                     disabled=(is_master or is_playground)):
            mark_as_applied(job_id)
            st.toast("Application Submitted! Returning to Dashboard...", icon="🚀")
            time.sleep(1.5)
            st.switch_page("dashboard.py")

# --- SIDEBAR: settings + AI tools (actions live in the header) ---
with st.sidebar:
    sidebar_label("📄 Document")
    # Reset Button
    if st.button("🔄 Sync with Master CV", width="stretch", help="Discard current edits and pull the latest data from your Master CV. (You can then re-tailor with AI)"):
        try:
            # 1. Remove tailored file if it exists (not for master mode)
            if not is_master:
                tailored_path = os.path.join(orchestrator.output_dir, f"{job_id}.yaml")
                if os.path.exists(tailored_path):
                    os.remove(tailored_path)
            
            # 2. Reload base CV
            if os.path.exists(orchestrator.base_cv_path):
                with open(orchestrator.base_cv_path, 'r', encoding='utf-8') as f:
                    base_content = f.read()
                st.session_state["editor_yaml"] = base_content
                st.session_state["yaml_editor"] = base_content # Force widget update
                st.session_state["current_editing_job_id"] = job_id  # Ensure synced
                st.toast("Reverted to Master CV! 🔄")
                time.sleep(1)
                st.rerun()
            else:
                st.error("Master CV file not found!")
        except Exception as e:
            st.error(f"Error resetting: {e}")

    # --- ⚙️ Workspace Layout Settings ---
    sidebar_label("⚙️ Layout")
    
    # AI-CONTEXT: Callback to save preference to disk immediately on change.
    # This survives page navigation, hard reloads, and server restarts.
    def sync_layout_to_disk():
        save_user_pref("workspace_layout", st.session_state["workspace_layout"])

    # AI-CONTEXT: Initialize from the JSON file on first load.
    if "workspace_layout" not in st.session_state:
        prefs = load_user_prefs()
        default_layout = prefs.get("workspace_layout", "Tabbed")

        # [AI CONTEXT: Gracefully migrate legacy "Side-by-Side" preferences to prevent StreamlitAPIException 
        # when initializing the updated radio button options.]
        if default_layout == "Side-by-Side":
            default_layout = "Tabbed"

        st.session_state["workspace_layout"] = default_layout
    
    st.radio(
        "View Mode", 
        ["Stacked", "Tabbed"], 
        key="workspace_layout", 
        horizontal=True,
        label_visibility="collapsed",
        on_change=sync_layout_to_disk
    )

    # --- 🎨 Theme Switcher ---
    sidebar_label("🎨 Resume Theme")
    
    available_themes = [
        "classic", "sb2nov", "moderncv", "engineeringresumes", 
        "engineeringclassic"
    ]
    
    current_yaml = st.session_state.get("yaml_editor", st.session_state["editor_yaml"])
    current_theme = get_theme_from_yaml(current_yaml)
    
    # [AI CONTEXT: Safe Index Fallback]
    # If the YAML contains a theme no longer in our list (e.g., from a version mismatch),
    # fallback to "classic" (index 0) to prevent a StreamlitAPIException.
    try:
        default_index = available_themes.index(current_theme)
    except ValueError:
        default_index = 0

    theme_col, pin_col = st.columns([3, 1], vertical_alignment="center")
    with theme_col:
        selected_theme = st.selectbox(
            "Template Style",
            options=available_themes,
            index=default_index,
            label_visibility="collapsed",
            help="Instantly swap the visual template of your resume."
        )

    if selected_theme != current_theme:
        new_yaml = apply_theme_to_yaml(current_yaml, selected_theme)
        st.session_state["yaml_editor"] = new_yaml
        st.session_state[f"buffer_{job_id}"] = new_yaml
        st.session_state["is_rendering"] = True # Trigger auto-render on theme change
        st.rerun()

    # --- # AGENT_NOTE: Issue #21 Persistence Fix ---
    # Provision for setting the selected theme as the global default for the Master CV.
    with pin_col:
        set_default = st.button("📌", help="Set as default theme: updates the Master CV source file to use this theme for all future jobs.", width="stretch")
    if set_default:
        with st.spinner("Updating Master CV..."):
            result = orchestrator.set_master_theme(selected_theme)
            if result.get("success"):
                st.success(f"Master theme set to **{selected_theme}**! 🎉")
            else:
                st.error(f"Failed to update master theme: {result.get('error')}")

    # --- 🧠 AI Assistance & Strategy ---
    sidebar_label("🧠 AI Assistance")
    st.caption("Render: **Save & Render** or `Cmd/Ctrl+Enter`")
    
    guide_col, copy_col = st.columns(2, vertical_alignment="center")
    with guide_col:
        if st.button("📘 Guide", width="stretch", help="Read the AI prompt guide (copy/paste prompt for external LLMs)"):
            show_ai_prompt_guide()
    with copy_col:
        copy_button(AI_PROMPT_GUIDE_TEXT, "📋 Copy", height=34)
        
    if is_master or is_playground:
        st.caption("Auto-tailor needs a job context.")
    elif ai_tailor:
        if st.button("🤖 Auto-Tailor with AI", type="primary", width="stretch", help="Auto-update CV using DeepSeek R1."):
            with st.status("🧠 Ghostwriter is working...", expanded=True) as status:
                try:
                    st.session_state["ai_loading"] = True
                    
                    def update_status(msg):
                        status.write(f"  * {msg}")
                        # If the message starts with a success icon, update the label too
                        if "🔍" in msg or "🧠" in msg or "📝" in msg or "🛂" in msg or "🎨" in msg:
                            status.update(label=f"🧠 {msg}")

                    strategy, new_yaml, gap, reasoning = ai_tailor.generate_tailored_resume(
                        base_yaml_content=st.session_state["editor_yaml"],
                        job_description=job.get("description", "No description provided"),
                        job_title=title,
                        company_name=company,
                        status_callback=update_status
                    )
                    
                    st.session_state["editor_yaml"] = new_yaml
                    st.session_state["yaml_editor"] = new_yaml # Sync to widget source
                    st.session_state["editor_version"] += 1    # Force widget remount
                    
                    st.session_state["ai_strategy"] = strategy
                    st.session_state["ai_reasoning"] = reasoning
                    orchestrator.save_job_cv(job_id, new_yaml)
                    
                    status.update(label="✅ Tailoring Complete!", state="complete", expanded=False)
                    st.toast("AI updates applied! ✨")
                    time.sleep(0.5)
                    st.rerun()
                except Exception as e:
                    status.update(label="❌ Tailoring Failed!", state="error", expanded=True)
                    st.error(f"Failed to tailor CV: {e}")
                finally:
                    st.session_state["ai_loading"] = False

        if "ai_strategy" in st.session_state and st.session_state["ai_strategy"]:
            with st.expander("📊 AI Strategy & Gaps"):
                st.markdown(st.session_state["ai_strategy"])
                
                if "gap_analysis" in st.session_state and st.session_state["gap_analysis"]:
                    st.divider()
                    st.markdown("### ⚠️ Gap Analysis")
                    st.warning(st.session_state["gap_analysis"])
                    
                if "ai_reasoning" in st.session_state and st.session_state["ai_reasoning"]:
                    st.divider()
                    st.markdown("### 💭 Reasoning")
                    st.caption(st.session_state["ai_reasoning"])
    else:
        st.warning("AI module not available.")


# Application Workflow (called from the header toolbar)
def mark_as_applied(target_id):
    """Mark job as applied in tracking.json"""
    tracking_file = os.path.join(parent_dir, "data", "tracking.json")
    if os.path.exists(tracking_file):
        try:
            with open(tracking_file, "r", encoding="utf-8") as f:
                data = json.load(f)
        except json.JSONDecodeError:
            data = {}
    else:
        data = {}
        
    if target_id not in data:
        data[target_id] = {}
        
    data[target_id]["status"] = "Applied"
    data[target_id]["saved"] = True
    data[target_id]["date_applied"] = datetime.now().isoformat()
    
    with open(tracking_file, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
        
    # [CLEANUP] Remove draft file after application
    dp = get_draft_path(target_id)
    if dp and os.path.exists(dp):
        try:
            os.remove(dp)
        except Exception:
            pass


# --- 4. Modular UI Components ---
def render_editor_workspace(job_id, company, title, is_master, is_playground):
    """
    AI-CONTEXT: Encapsulates the CV editor and toolbar. 
    Arguments passed explicitly to avoid scope isolation issues in modular layouts.
    """

    # --- The Buffered Editor ---
    with st.container(border=True):
        if "yaml_editor" not in st.session_state:
            st.session_state["yaml_editor"] = st.session_state["editor_yaml"]

        # [AI CONTEXT: Replaced native st.text_area with streamlit_code_editor for robust YAML editing. 
        # State is only updated when the explicit "Save" button is clicked (type == "submit") to prevent unnecessary re-renders.]
        from code_editor import code_editor

        # [AI CONTEXT: Added native Ace editor keybinds (Cmd+Enter/Ctrl+Enter) to trigger the submit action,
        # bypassing the need for fragile global JS listeners. Updated semantics to "Save & Render".]
        custom_btns = [{
            "name": "Save & Render", 
            "feather": "Play",
            "hasText": True,
            "alwaysOn": True,
            "commands": ["submit"],
            "style": {"bottom": "0.44rem", "right": "0.4rem"},
            "bindKey": {"win": "Ctrl-Enter", "mac": "Command-Enter"}
        }]

        # [AI CONTEXT: Added a permanent explicit key so we can intercept the editor's memory payload 
        # during view toggles before Streamlit garbage collects unmounted components.]
        editor_dict = code_editor(
            st.session_state["yaml_editor"], 
            lang="yaml", 
            height=[40, 50], 
            buttons=custom_btns,
            response_mode="blur",
            key=f"cv_code_editor_{job_id}_{st.session_state['editor_version']}"
        )

        # [AI CONTEXT: Decouple live text tracking from the submit hook so the dirty-state modal 
        # accurately detects unsaved changes when the user clicks the segmented control toggle.]
        
        # 1. ALWAYS capture the live text from the editor if it exists, regardless of submit state.
        # This ensures Python knows about unsaved keystrokes when the segmented control reruns the app.
        if editor_dict.get('text'):
            st.session_state["yaml_editor"] = editor_dict['text']
            st.session_state[f"buffer_{job_id}"] = editor_dict['text']

        # 2. ONLY lock the compile hash and trigger a hard rerun if they explicitly hit Save & Render
        if editor_dict.get('text') and editor_dict.get('type') == "submit":
            st.session_state[f"last_compiled_{job_id}"] = editor_dict['text']
            st.session_state["is_rendering"] = True
            st.rerun()




def render_pdf_preview(job_id, company, title):
    """
    AI-CONTEXT: Encapsulates the PDF visualization and download icon toolbar.
    Includes cache-busting logic and native lightbox integration.
    """
    display_path = st.session_state.get("current_pdf")
    if not display_path:
        potential = os.path.join(orchestrator.output_dir, f"{job_id}.pdf")
        if os.path.exists(potential):
            display_path = potential

    if display_path and os.path.exists(display_path):
        with st.container(border=True):
            # Inline PDF Preview (Match Editor Height: 85vh)
            # AI-CONTEXT: Pure Zen workspace. No buttons in the main content area.
            # Iframe restored to 85vh to perfectly match the editor column.
            update_time = st.session_state.get("pdf_update_time", 0)
            with open(display_path, "rb") as f:
                pdf_bytes = f.read()
                base64_pdf = base64.b64encode(pdf_bytes).decode('utf-8')
            pdf_iframe = f'<iframe id="pdf-preview-{update_time}" src="data:application/pdf;base64,{base64_pdf}" width="100%" style="height: 85vh; border-radius: 8px;" type="application/pdf"></iframe>'
            st.markdown(pdf_iframe, unsafe_allow_html=True)
    else:
        with st.container(border=True):
             st.info("Click **Render PDF** to generate the document.")

# --- Restriction Warning ---
res_data = job.get("restriction_data", {})
if isinstance(res_data, dict) and res_data.get("restricted"):
    st.error(f"🚫 **ITAR/Clearance Warning:** {res_data.get('reason')}. Ensure eligibility before tailoring.", icon="🚫")

if "render_error" in st.session_state and st.session_state["render_error"]:
    st.error(st.session_state["render_error"])

# --- 4.5. Render Compilation Logic ---
if st.session_state.get("is_rendering", False):
    with st.spinner("Compiling with RenderCV..."):
        content = st.session_state["yaml_editor"]
        # 1. Save current buffer to disk
        save_result = orchestrator.save_job_cv(job_id, content)
        if isinstance(save_result, dict) and not save_result.get("success", True):
            st.session_state["render_error"] = f"❌ Save Failed: {save_result.get('error', 'Unknown error')}"
        else:
            # 2. Render from content
            pdf_path, status = orchestrator.render_from_content(job_id, content)
            if pdf_path:
                st.session_state["current_pdf"] = pdf_path
                st.session_state["render_success_toast"] = True
                # AI-CONTEXT: Cache-buster update to force UI refresh of the PDF iframe.
                st.session_state["pdf_update_time"] = time.time()
                
                # Clear previous render error
                if "render_error" in st.session_state:
                    del st.session_state["render_error"]
                    
                # Auto-switch to preview mode
                if st.session_state.get("workspace_layout") != "Stacked":
                    st.session_state["workspace_view_mode"] = "👁️ Rendered Preview"
            else:
                st.session_state["render_error"] = f"❌ Render Failed: {status}"
        
        st.session_state["is_rendering"] = False
        st.rerun()

# --- 5. Workspace Execution ---
layout = st.session_state.get("workspace_layout", "Stacked")

# Pass arguments explicitly for scope safety
if layout == "Stacked":
    _, ws_actions = st.columns([1.5, 3], vertical_alignment="center")
    with ws_actions:
        render_document_actions()
    render_editor_workspace(job_id, company, title, is_master, is_playground)
    st.divider()
    with st.expander("📄 PDF Preview & Download", expanded=True):
        render_pdf_preview(job_id, company, title)
else:
    # [AI CONTEXT: Fake Tabs (State-Controlled Layout)]
    # We use st.segmented_control to impersonate tabs. Clicking this natively triggers a Python rerun.
    
    # [AI CONTEXT: Fix Double-Click Phase 2 - Eliminating State Loop (Fix B)]
    # By assigning a key and dropping the default parameter, Streamlit handles the sync natively.
    if "workspace_view_mode" not in st.session_state:
        st.session_state["workspace_view_mode"] = "📝 Code Editor"

    ws_toggle, ws_actions = st.columns([1.5, 3], vertical_alignment="center")
    with ws_toggle:
        st.segmented_control(
            "Workspace View Toggle",
            ["📝 Code Editor", "👁️ Rendered Preview"],
            key="workspace_view_mode",
            label_visibility="collapsed"
        )
    with ws_actions:
        render_document_actions()
    
    view_mode = st.session_state["workspace_view_mode"]

    if view_mode == "📝 Code Editor":
        # Always reset the ignore flag when they go back to the editor
        st.session_state[f"ignore_dirty_{job_id}"] = False
        render_editor_workspace(job_id, company, title, is_master, is_playground)
        
    elif view_mode == "👁️ Rendered Preview":
        
        # [AI CONTEXT: GARBAGE COLLECTION RESCUE]
        # Because the code_editor component isn't rendered in this block, Streamlit will wipe its data
        # at the end of this run. We must securely extract the unsaved text from memory first so our
        # dirty-state modal can accurately evaluate the delta.
        editor_memory_key = f"cv_code_editor_{job_id}"
        if editor_memory_key in st.session_state:
            ghost_payload = st.session_state[editor_memory_key]
            if isinstance(ghost_payload, dict) and ghost_payload.get("text"):
                # Rescue the unsaved keystrokes into our permanent buffers
                st.session_state["yaml_editor"] = ghost_payload["text"]
                st.session_state[f"buffer_{job_id}"] = ghost_payload["text"]

        current_yaml = st.session_state.get(f"buffer_{job_id}", "")
        
        # 2. INITIALIZE TRACKER ON FIRST LOAD
        if f"last_compiled_{job_id}" not in st.session_state:
            st.session_state[f"last_compiled_{job_id}"] = current_yaml
            
        last_compiled = st.session_state[f"last_compiled_{job_id}"]

        # 3. ROBUST TEXT NORMALIZATION (Ignores hidden line-ending differences)
        def clean_text(text):
            return text.strip().replace('\r\n', '\n') if isinstance(text, str) else ""

        is_dirty = clean_text(current_yaml) != clean_text(last_compiled)

        # 4. Auto-Compile on Tab Switch (Fix for Issue #8)
        if is_dirty:
            st.session_state[f"last_compiled_{job_id}"] = current_yaml
            st.session_state["is_rendering"] = True
            st.rerun()
            
        else:
            # State is clean
            render_pdf_preview(job_id, company, title)
