import json

import streamlit as st
import streamlit.components.v1 as components


def copy_button(text: str, label: str = "📋 Copy", *, key: str = "", primary: bool = False, height: int = 40):
    """
    One-click copy-to-clipboard button. Streamlit has no clipboard API, so this renders a small
    HTML component whose button writes `text` via navigator.clipboard (execCommand fallback).
    Styled to match Streamlit's dark theme buttons; shows a transient "Copied!" state.
    """
    primary_color = st.get_option("theme.primaryColor") or "#6200EA"
    bg = primary_color if primary else "transparent"
    border = primary_color if primary else "rgba(250,250,250,0.2)"
    payload = json.dumps(text)
    lbl = json.dumps(label)
    components.html(
        f"""
        <style>
          html, body {{ margin: 0; padding: 0; background: transparent; overflow: hidden; }}
          button {{
            width: 100%; height: 2rem; padding: 0 0.6rem; box-sizing: border-box;
            font: 600 0.85rem "Source Sans Pro", "Source Sans", sans-serif; color: #fafafa;
            background: {bg}; border: 1px solid {border}; border-radius: 0.5rem; cursor: pointer;
            white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
            transition: all 0.2s ease-in-out;
          }}
          button:hover {{ border-color: {primary_color}; color: {"#fafafa" if primary else primary_color}; }}
          button.done {{ border-color: #21c354; color: #21c354; background: transparent; }}
        </style>
        <button id="cp" title="Copy to clipboard">{label}</button>
        <script>
          const TEXT = {payload}, LABEL = {lbl};
          const btn = document.getElementById("cp");
          function fallbackCopy() {{
            const ta = document.createElement("textarea");
            ta.value = TEXT; ta.style.position = "fixed"; ta.style.opacity = "0";
            document.body.appendChild(ta); ta.focus(); ta.select();
            let ok = false; try {{ ok = document.execCommand("copy"); }} catch (e) {{}}
            document.body.removeChild(ta); return ok;
          }}
          function done(ok) {{
            btn.textContent = ok ? "✅ Copied!" : "⚠️ Copy failed";
            btn.classList.toggle("done", ok);
            setTimeout(() => {{ btn.textContent = LABEL; btn.classList.remove("done"); }}, 1600);
          }}
          btn.addEventListener("click", () => {{
            if (navigator.clipboard && navigator.clipboard.writeText) {{
              navigator.clipboard.writeText(TEXT).then(() => done(true)).catch(() => done(fallbackCopy()));
            }} else {{ done(fallbackCopy()); }}
          }});
        </script>
        """,
        height=height,
    )


def render_status(status_string):
    """
    Returns a simple, clean markdown string for statuses 
    without relying on HTML injections.
    """
    status_map = {
        "Applied": "🟢 **Applied**",
        "Interviewing": "🎤 **Interviewing**",
        "Offer": "🎉 **Offer**",
        "Rejected": "🔴 **Rejected**",
        "New": "⚪ **New**",
        "Hidden": "👻 **Hidden**",
        "Saved": "⭐ **Saved**"
    }
    
    # Default to grey dot if status is unknown
    formatted_status = status_map.get(status_string, "⚪ **Unknown**")
    return formatted_status

def format_status_df(status):
    """Simple emoji mapper for dataframe cells"""
    status_emoji_map = {
        "Applied": "🟢 Applied",
        "Interviewing": "🎤 Interviewing",
        "Offer": "🎉 Offer",
        "Rejected": "🔴 Rejected",
        "New": "⚪ New",
        "Hidden": "👻 Hidden",
        "Saved": "⭐ Saved"
    }
    return status_emoji_map.get(status, "⚪ " + str(status))

def inject_custom_css(extra_css: str = ""):
    """
    Injects base UI styling and optional page-specific CSS in a single DOM element.
    This prevents 'ghost' markdown containers from cluttering the layout.
    """
    base_css = """
        /* Standardize transparent toolbar and premium feel */
        header[data-testid="stHeader"], .stAppToolbar {
            background-color: transparent !important;
            background: transparent !important;
            border-bottom: none !important;
        }
        
        /* Reduce main container padding for a cleaner UI */
        .stMainBlockContainer {
            padding-top: 1.5rem !important;
            padding-left: 2rem !important;
            padding-right: 2rem !important;
            padding-bottom: 2rem !important;
        }

        /* Standardize button transitions (No ghost containers) */
        .stButton > button {
            transition: all 0.2s ease-in-out !important;
        }
        .stButton > button:hover {
            transform: translateY(-2px);
            box-shadow: 0 4px 8px rgba(0,0,0,0.1);
        }

        /* --- Compact sidebar: status/settings only; actions live in page headers --- */
        section[data-testid="stSidebar"] [data-testid="stSidebarUserContent"] { padding-top: 0.5rem; padding-bottom: 1rem; }
        section[data-testid="stSidebar"] [data-testid="stVerticalBlock"] { gap: 0.45rem; }
        section[data-testid="stSidebar"] hr { margin: 0.4rem 0; }
        section[data-testid="stSidebar"] [data-testid="stCaptionContainer"] p { font-size: 0.78rem; }
        section[data-testid="stSidebar"] [data-testid="stMetric"] { padding: 0; }
        section[data-testid="stSidebar"] [data-testid="stMetricLabel"] { overflow: visible; }
        section[data-testid="stSidebar"] [data-testid="stMetricLabel"] p,
        section[data-testid="stSidebar"] [data-testid="stMetricLabel"] div {
            font-size: 0.7rem; white-space: normal; text-overflow: clip; overflow: visible; line-height: 1.15;
        }
        section[data-testid="stSidebar"] [data-testid="stMetricValue"] { font-size: 1.3rem; line-height: 1.2; }
        section[data-testid="stSidebar"] [data-testid="stButtonGroup"] { flex-wrap: nowrap; }
        section[data-testid="stSidebar"] [data-testid="stButtonGroup"] button {
            padding: 0.1rem 0.35rem; font-size: 0.74rem; min-height: 1.75rem;
        }
        section[data-testid="stSidebar"] [data-testid="stCheckbox"] label p { font-size: 0.8rem; }
        section[data-testid="stSidebar"] .stButton > button { padding: 0.2rem 0.6rem; min-height: 2rem; font-size: 0.85rem; }
        section[data-testid="stSidebar"] [data-testid="stSelectbox"] > div > div { min-height: 2rem; }
        /* stMarkdownContainer has margin-bottom:-16px (expects a trailing <p>); raw <div> HTML must add it back */
        .sb-label, .sb-lines { margin-bottom: 16px; }
        .sb-label { font-size: 0.72rem; font-weight: 700; letter-spacing: 0.06em; text-transform: uppercase;
                    opacity: 0.7; padding: 0.45rem 0 0 0; line-height: 1.2; }
        .sb-lines { font-size: 0.78rem; opacity: 0.85; line-height: 1.6; }
    """
    
    # Combine and wrap in a single style tag to prevent DOM clutter
    final_html = f"<style>{base_css}\n{extra_css}</style>"
    st.markdown(final_html, unsafe_allow_html=True)


def sidebar_label(text: str):
    """Small uppercase section label for the compact sidebar (replaces st.header/subheader there)."""
    st.markdown(f'<div class="sb-label">{text}</div>', unsafe_allow_html=True)


def sidebar_lines(lines):
    """Dense multi-line status block (one short line per item) for the compact sidebar."""
    st.markdown('<div class="sb-lines">' + "<br>".join(lines) + "</div>", unsafe_allow_html=True)


def compact_metric_grid(items, ncols: int = 3):
    """Borderless grid of small st.metric cells. `items` is a list of (label, value[, help]) tuples."""
    for i in range(0, len(items), ncols):
        cols = st.columns(ncols)
        for col, item in zip(cols, items[i:i + ncols]):
            label, value = item[0], item[1]
            col.metric(label, value, help=item[2] if len(item) > 2 else None)
