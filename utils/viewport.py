"""Viewport-aware sizing helpers.

Streamlit has no API for the browser window size, so `viewport_height()` mounts a zero-height
no-build component (utils/viewport_probe/index.html) that posts `window.innerHeight` back.
The first run returns None (value arrives on the next rerun); callers must handle that.
"""
import os

import streamlit as st
import streamlit.components.v1 as components

_PROBE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "viewport_probe")
_probe = components.declare_component("viewport_probe", path=_PROBE_DIR)

# st.dataframe geometry (Streamlit 1.50 defaults): column header row + data rows + border.
DF_HEADER_PX = 35
DF_ROW_PX = 35
DF_BORDER_PX = 2


def viewport_height(key: str = "viewport_height"):
    """Return the browser window's innerHeight in px, or None until the probe reports."""
    value = _probe(key=key, default=None)
    if isinstance(value, (int, float)) and value > 0:
        st.session_state["_viewport_height"] = int(value)
    return st.session_state.get("_viewport_height")


def dataframe_height_to_fit(reserved_px: int, vh=None, *, min_rows: int = 3, max_rows: int = 40, fallback_rows: int = 12) -> int:
    """
    Pixel height for st.dataframe so that the table plus `reserved_px` of surrounding chrome
    fits the viewport without scrolling. Snaps to whole rows so no half-row is cut off.
    Pass `vh` from an earlier `viewport_height()` call to control where the probe is mounted;
    otherwise the probe is mounted here (it occupies one zero-height element slot).
    """
    if vh is None:
        vh = viewport_height()
    if vh is None:
        rows = fallback_rows
    else:
        rows = (vh - reserved_px - DF_HEADER_PX - DF_BORDER_PX) // DF_ROW_PX
        rows = max(min_rows, min(max_rows, rows))
    return DF_HEADER_PX + rows * DF_ROW_PX + DF_BORDER_PX
