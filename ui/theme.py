"""LedgerGuard "Treasury" theme: navy sidebar, white cards, royal-blue accent.

Fonts: Manrope (headings, numbers in metrics), Source Sans 3 (text), Roboto Mono (ids, amounts, code).
Base colours live in .streamlit/config.toml; this file adds what config.toml cannot do (fonts, sidebar, cards).
Selectors use Streamlit's data-testid attributes (stable since 1.3x). Unknown selectors are simply ignored, so a
Streamlit upgrade can at worst lose a detail of the styling, never break a page.
"""
from __future__ import annotations

import streamlit as st

NAVY = "#0B1F3A"
BLUE = "#2F5BD3"
INK = "#0F1B2D"
MUTED = "#56657A"
PAGE = "#F4F6FA"

# tier / severity / verification badges (HTML; render with unsafe_allow_html=True)
_BADGE = ('<span style="display:inline-block;padding:2px 10px;border-radius:6px;font-weight:600;font-size:0.85rem;'
          'background:{bg};color:{fg}">{text}</span>')
TIER_STYLE = {"auto": ("#E2F3EA", "#0D5C3A", "● Auto"),
              "review": ("#FDF0D9", "#8A4600", "◆ Review"),
              "escalate": ("#FCE7E5", "#A11B0F", "▲ Escalate")}


def badge(text: str, bg: str, fg: str) -> str:
    return _BADGE.format(text=text, bg=bg, fg=fg)


def tier_badge(tier: str | None) -> str:
    s = TIER_STYLE.get(tier or "")
    return badge(s[2], s[0], s[1]) if s else "-"


CSS = f"""
<style>
@import url('https://fonts.googleapis.com/css2?family=Manrope:wght@600;700;800&family=Source+Sans+3:wght@400;500;600;700&family=Roboto+Mono:wght@400;500&display=swap');

html, body, [data-testid="stAppViewContainer"], [data-testid="stMarkdownContainer"], .stTextInput, .stSelectbox,
button, input, textarea, select, label {{
    font-family: 'Source Sans 3', 'Segoe UI', sans-serif;
}}
[data-testid="stAppViewContainer"] {{ background: {PAGE}; }}
[data-testid="stHeader"] {{ background: transparent; }}
.block-container {{ padding-top: 2.2rem; max-width: 1280px; }}

/* headings */
h1, h2, h3, h4, [data-testid="stHeading"] * {{
    font-family: 'Manrope', sans-serif !important; color: {INK}; letter-spacing: -0.01em;
}}
h1 {{ font-weight: 800 !important; }}
h2, h3 {{ font-weight: 700 !important; }}
code, pre, [data-testid="stCode"] * {{ font-family: 'Roboto Mono', monospace !important; }}
code {{ color: {INK}; background: #E9EDF5; border-radius: 4px; }}

/* sidebar: navy */
[data-testid="stSidebar"] {{ background: {NAVY}; }}
[data-testid="stSidebar"] * {{ color: #D7E0EE; }}
[data-testid="stSidebar"] h1, [data-testid="stSidebar"] h2, [data-testid="stSidebar"] h3 {{ color: #FFFFFF !important; }}
[data-testid="stSidebarNav"] a, [data-testid="stSidebarNavLink"] {{ border-radius: 8px; }}
[data-testid="stSidebarNav"] a:hover, [data-testid="stSidebarNavLink"]:hover {{ background: #12294B; }}
[data-testid="stSidebarNav"] a[aria-current="page"], [data-testid="stSidebarNavLink"][aria-current="page"] {{
    background: #FFFFFF;
}}
[data-testid="stSidebarNav"] a[aria-current="page"] *, [data-testid="stSidebarNavLink"][aria-current="page"] * {{
    color: {NAVY} !important; font-weight: 600;
}}
[data-testid="stSidebar"] input {{ background: #12294B !important; color: #FFFFFF !important; border-color: #2B4166 !important; }}
[data-testid="stSidebar"] [data-baseweb="input"] {{ background: #12294B; border-color: #2B4166; }}
[data-testid="stSidebar"] [data-testid="stSidebarHeader"] {{ padding-bottom: 0; }}
.lg-brand {{ display: flex; align-items: center; gap: 10px; margin: 4px 0 6px; }}
.lg-brand .lg-mark {{ width: 34px; height: 34px; border-radius: 8px; background: {BLUE};
    display: flex; align-items: center; justify-content: center; flex: none; }}
.lg-brand .lg-name {{ font-family: 'Manrope', sans-serif; font-weight: 800; font-size: 1.1rem; color: #FFFFFF !important; }}
.lg-brand .lg-name-dark {{ font-family: 'Manrope', sans-serif; font-weight: 800; font-size: 1.3rem; color: {INK}; }}
.lg-brand .lg-sub-dark {{ font-size: 0.8rem; color: {MUTED}; }}
.lg-brand .lg-sub {{ font-size: 0.78rem; color: #A9B8D0 !important; }}

/* metric cards */
[data-testid="stMetric"] {{
    background: #FFFFFF; border-radius: 10px; padding: 14px 16px; box-shadow: 0 1px 2px rgba(15,27,45,0.08);
}}
[data-testid="stMetricLabel"] * {{ color: {MUTED} !important; font-size: 0.85rem; }}
[data-testid="stMetricValue"] {{ font-family: 'Manrope', sans-serif; font-weight: 700; color: {INK}; }}

/* buttons */
.stButton button, .stDownloadButton button, [data-testid="stFormSubmitButton"] button,
[data-testid="stBaseButton-secondary"], [data-testid="stBaseButton-primary"] {{
    border-radius: 8px; font-weight: 600;
}}
[data-testid="stBaseButton-primary"], .stButton button[kind="primary"], [data-testid="stFormSubmitButton"] button[kind="primaryFormSubmit"] {{
    background: {BLUE}; border-color: {BLUE}; color: #FFFFFF;
}}

/* page links as cards (main area only) */
[data-testid="stMain"] [data-testid="stPageLink"] a, section.main [data-testid="stPageLink"] a {{
    background: #FFFFFF; border-radius: 10px; padding: 14px 16px; box-shadow: 0 1px 2px rgba(15,27,45,0.08);
    font-weight: 600;
}}
[data-testid="stMain"] [data-testid="stPageLink"] a:hover {{ box-shadow: 0 2px 8px rgba(15,27,45,0.14); }}

/* cards: forms, bordered containers, expanders, tables */
[data-testid="stForm"], [data-testid="stExpander"] details, [data-testid="stVerticalBlockBorderWrapper"]:has(> div > [data-testid="stVerticalBlock"]) {{
    background: #FFFFFF; border-radius: 10px;
}}
[data-testid="stForm"] {{ border: 1px solid #E1E6EF; }}
[data-testid="stExpander"] details {{ border: 1px solid #E1E6EF; }}
[data-testid="stDataFrame"], [data-testid="stTable"] {{
    background: #FFFFFF; border-radius: 10px; box-shadow: 0 1px 2px rgba(15,27,45,0.08); padding: 4px;
}}
[data-testid="stFileUploaderDropzone"] {{ background: #FFFFFF; border: 1.5px dashed #9FB2D9; border-radius: 10px; }}

/* tabs */
[data-baseweb="tab-list"] button[aria-selected="true"] p {{ color: {BLUE}; font-weight: 700; }}
[data-baseweb="tab-highlight"] {{ background-color: {BLUE}; }}

/* captions / muted */
[data-testid="stCaptionContainer"], .stCaption {{ color: {MUTED}; }}
</style>
"""

BRAND = f"""
<div class="lg-brand">
  <div class="lg-mark"><svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="#FFFFFF" stroke-width="2"
       aria-hidden="true"><path d="M12 2l8 3v6c0 5-3.5 9-8 11-4.5-2-8-6-8-11V5z"/><path d="M8.5 12l2.5 2.5 4.5-5"/></svg></div>
  <div><div class="lg-name">LedgerGuard</div><div class="lg-sub">Invoice &amp; contract reconciliation</div></div>
</div>
"""


def apply() -> None:
    st.markdown(CSS, unsafe_allow_html=True)
