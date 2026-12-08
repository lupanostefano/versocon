"""0.3.11 UI polish: header pills, vertical centring and small layout fixes.

Static checks on index.html / style.css / app.js. The measured visual check
(themes, languages, widths, 120 DPI) lives in the release evidence.
"""
import re
from pathlib import Path

STATIC = Path(__file__).resolve().parent.parent / "static"


def _html() -> str:
    return (STATIC / "index.html").read_text(encoding="utf-8")


def _css() -> str:
    return (STATIC / "style.css").read_text(encoding="utf-8")


def _header() -> str:
    html = _html()
    return html[html.index('<header class="masthead">'):html.index("</header>")]


def test_header_controls_are_one_pill_component():
    header = _header()
    for control in ('id="navToggle"', 'id="studioHomeButton"', 'id="themeToggle"', 'id="btnAboutHead"'):
        tag = header[header.rindex("<", 0, header.index(control)):header.index(">", header.index(control))]
        assert "hdr-pill" in tag, control
        assert "btn-ghost" not in tag and "theme-btn" not in tag, control
    assert '<label class="hdr-pill hdr-pill--select">' in header
    assert header.index('class="hdr-pill hdr-pill--select"') < header.index('id="langSel"')


def test_header_uses_line_icons_not_glyphs():
    header = _header()
    for glyph in ("🌐", "◐", "⌂"):
        assert glyph not in header, glyph
    assert header.count('class="hdr-ic') >= 6  # menu, home, globe, chevron, theme, settings
    assert "hdr-chev" in header
    css = _css()
    assert "linear-gradient(45deg, transparent 50%, var(--paper) 50%)" not in css, "old gradient chevron"
    assert ".lang-pick" not in css and ".theme-btn" not in css


def test_header_pill_geometry_is_shared():
    css = _css()
    block = css[css.index(".hdr-pill {"):css.index("}", css.index(".hdr-pill {"))]
    assert "height: 40px" in block and "padding: 0 16px 0 14px" in block and "gap: 8px" in block
    assert ".hdr-pill--icon { width: 40px; padding: 0; }" in css
    assert "width: 16px; height: 16px" in css and "stroke-width: 1.8" in css
    # Manga pills share one baseline: no per-pill tilt.
    manga = css[css.index("html:not(.theme-pro) .hdr-pill {"):]
    manga = manga[:manga.index("}")]
    assert "rotate" not in manga


def test_home_current_page_is_not_the_focus_ring():
    css = _css()
    assert 'studio-home-button[aria-current="page"] { box-shadow: inset 0 0 0 2px var(--red); }' not in css
    assert 'html.theme-pro .studio-home-button.hdr-pill[aria-current="page"]' in css


def test_shell_centres_short_content_and_scrolls_long_content():
    css = _css()
    shell = css[css.index(".shell {\n"):css.index("}", css.index(".shell {\n"))]
    assert "min-height: 100dvh" in shell and "justify-content: safe center" in shell
    assert "padding: 40px 24px;" in shell, "symmetric padding, otherwise the centring is off"
    assert "max-width: 1200px" in shell, "Manga no longer capped at 820px"
    assert "html.theme-pro .shell { max-width: 960px; padding: 32px 24px; gap: 16px; }" in css
    assert ".app-main > .foot { margin-top: auto; }" in css
    narrow = css.split("@media (max-width: 900px) {")[-1]
    assert ".shell { justify-content: flex-start; }" in narrow


def test_small_layout_fixes():
    css = _css()
    assert re.search(r"html\.theme-pro \.slider::-webkit-slider-thumb \{[^}]+\}", css)
    assert "html.theme-pro .slider::-webkit-slider-thumb,\nhtml.theme-pro .slider::-moz-range-thumb" not in css
    drawer = css.split("@media (max-width: 900px) {")[-1]
    assert "align-self: stretch;" in drawer
    assert "#tabPhotos { display: flex; flex-direction: column; gap: inherit; }" in css
    assert ".ed-head .ctlrow:has(> .ed-action-sel) { display: none; }" in css
    assert "html.theme-pro .studio-tools-heading h3 { margin: 0; }" in css
    assert "margin-inline-start: .3em" in css
    assert "font-size: clamp(28px, 6cqi, 49px)" in css
    assert ":lang(ja) .studio-intro :is(h2, p)" in css and "word-break: auto-phrase" in css


def test_tool_cards_drop_the_emoji():
    js = (STATIC / "app.js").read_text(encoding="utf-8")
    assert "title.textContent = stripEmoji(name);" in js
