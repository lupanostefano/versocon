"""The page, the scripts and the styles fit together: ids, icons, texts, contrast.

How it behaves in a browser is in test_smoke_e2e.py.
"""
import json
import re
from pathlib import Path

import pytest

STATIC = Path(__file__).resolve().parent.parent / "static"
LANGS = ("it", "en", "es", "fr", "de", "pt", "zh", "ja")
THEMES = ("pro", "light", "manga")
SCRIPTS = ("app.js", "stage.js", "tour.js", "theme.js", "i18n.js")


def _read(name: str) -> str:
    return (STATIC / name).read_text(encoding="utf-8")


def _texts(lang: str) -> dict:
    return json.loads(_read(f"i18n/{lang}.json"))


def test_ids_are_unique_and_every_script_finds_its_elements():
    ids = re.findall(r'\bid="([^"]+)"', _read("index.html"))
    assert len(ids) == len(set(ids)), sorted({i for i in ids if ids.count(i) > 1})
    for name in SCRIPTS:
        wanted = re.findall(r'(?:\$\("#|getElementById\(")([\w-]+)"\)', _read(name))
        assert not set(wanted) - set(ids), name


def test_labels_point_to_a_field():
    html = _read("index.html")
    ids = set(re.findall(r'\bid="([^"]+)"', html))
    assert not set(re.findall(r'<label[^>]*\sfor="([^"]+)"', html)) - ids


def test_every_icon_in_use_is_drawn():
    html = _read("index.html")
    drawn = set(re.findall(r'<symbol id="i-([\w-]+)"', html))
    used = set(re.findall(r'href="#i-([\w-]+)"', html))
    app = _read("app.js")
    used |= set(re.findall(r'\bicon\("([\w-]+)"\)', app))
    groups = app[app.index("const GROUPS"):]
    used |= set(re.findall(r'\["(\w+)", \[', groups[:groups.index("];")]))
    assert not used - drawn


@pytest.mark.parametrize("lang", LANGS)
def test_every_text_exists(lang):
    html, texts = _read("index.html"), _texts(lang)
    keys = set(re.findall(r'data-i18n(?:-text|-html)?="([^"]+)"', html))
    for pairs in re.findall(r'data-i18n-attr="([^"]+)"', html):
        keys |= {pair.split(":")[1].strip() for pair in pairs.split(";") if pair}
    for name in SCRIPTS:
        keys |= set(re.findall(r'(?:IC\.t|\bt)\("([a-z][\w-]*(?:\.[\w-]+)+)"', _read(name)))
    app = _read("app.js")
    tools = re.findall(r'^    "?([\w-]+)"?: \{ pane:', app, re.M)
    assert len(tools) == 18
    keys |= {f"tool.{tool}" for tool in tools} | {f"x.{tool}.p" for tool in tools}
    keys |= {f"how.{tool}" for tool in tools if tool != "pdf-edit"}
    for group in ("edit", "small", "photo", "make", "merge", "ocr", "table", "film"):
        keys |= {f"group.{group}.t", f"group.{group}.p"}
    for mode in ("edit", "sign", "redact", "pages", "doc"):
        keys.add(f"mode.{mode}")
    for stop in re.findall(r'\{ id: "(\w+)"', _read("tour.js")):
        keys.add(f"tour.{stop}.t")
        if stop not in ("pick", "modes"):   # these two show a list or the tool's own words
            keys.add(f"tour.{stop}.p")
    assert not sorted(key for key in keys if not texts.get(key))


def test_each_editor_action_has_one_place_on_the_dock():
    html, app = _read("index.html"), _read("app.js")
    select = html[html.index('<select id="edAction"'):]
    actions = re.findall(r'<option value="([a-z]+)"', select[:select.index("</select>")])
    modes = app[app.index("const ED_MODES"):]
    placed = re.findall(r'"([a-z]+)"', " ".join(re.findall(r'\["\w+", \[(.*?)\]\]', modes[:modes.index("];")])))
    assert sorted(placed) == sorted(actions)
    for lang in LANGS:
        assert not [action for action in actions if not _texts(lang).get(f"ed.t.{action}")]


# --- colours ---------------------------------------------------------------

def _tokens(theme: str) -> dict:
    css = _read("style.css")
    out: dict = {}
    for selector in (r":root", rf':root\[data-theme="{theme}"\]'):
        for body in re.findall(rf"^{selector} \{{(.*?)^\}}", css, re.S | re.M):
            out.update(re.findall(r"(--[\w-]+):\s*(#[0-9a-fA-F]{6})\s*;", body))
    return out


def _light(colour: str) -> float:
    def channel(value: int) -> float:
        part = value / 255
        return part / 12.92 if part <= 0.04045 else ((part + 0.055) / 1.055) ** 2.4
    red, green, blue = (channel(int(colour[i:i + 2], 16)) for i in (1, 3, 5))
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue


def _contrast(one: str, two: str) -> float:
    high, low = sorted((_light(one), _light(two)), reverse=True)
    return (high + 0.05) / (low + 0.05)


@pytest.mark.parametrize("theme", THEMES)
def test_text_is_readable_in_every_theme(theme):
    v = _tokens(theme)
    pairs = [(text, back) for text in ("--text", "--strong", "--mute") for back in ("--desk", "--panel", "--lift", "--field")]
    pairs += [("--on-act", "--act"), ("--on-paper", "--paper"), ("--on-paper-2", "--paper"), ("--red-t", "--panel")]
    weak = [f"{a} su {b}: {_contrast(v[a], v[b]):.2f}" for a, b in pairs if _contrast(v[a], v[b]) < 4.5]
    assert not weak
    assert _contrast(v["--edge"], v["--field"]) >= 3, "field borders"


def test_three_themes_are_offered_and_remembered():
    theme = _read("theme.js")
    assert all(f'"{name}"' in theme for name in THEMES)
    assert "versocon.theme" in theme and '"vscon:theme"' in theme
    html = _read("index.html")
    chooser = html[html.index('id="welcomeTheme"'):]
    assert re.findall(r'value="(\w+)"', chooser[:chooser.index("</select>")]) == list(THEMES)


def test_motion_stops_when_the_system_asks():
    css = _read("style.css")
    block = css[css.index("@media (prefers-reduced-motion: reduce)"):]
    assert "transition: none !important" in block and "animation-duration: .01s !important" in block


def test_keyboard_focus_is_visible():
    assert re.search(r"^:focus-visible \{ outline: 2px solid var\(--strong\)", _read("style.css"), re.M)


# --- guided tour -----------------------------------------------------------

def test_the_welcome_window_offers_the_tour_first():
    html = _read("index.html")
    button = re.search(r'<button[^>]*id="welcomeTour"[^>]*>', html).group(0)
    assert "autofocus" in button and "main" in button
    assert 'VTour.start()' in _read("app.js")
