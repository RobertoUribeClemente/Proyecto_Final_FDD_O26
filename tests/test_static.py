"""The page must work with only the files in `static/`: no build step, no CDN."""

import re
from pathlib import Path

STATIC = Path(__file__).parents[1] / "static"


def test_every_file_the_page_loads_is_in_static() -> None:
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    css = (STATIC / "style.css").read_text(encoding="utf-8")
    loaded = re.findall(r'(?:href|src)="(?!data:)([^"]+)"', html) + re.findall(r'url\("([^"]+)"\)', css)
    assert {"style.css", "app.js"} <= set(loaded)
    assert [path for path in loaded if not (STATIC / path).is_file()] == []


def test_every_module_the_script_imports_is_in_static() -> None:
    script = (STATIC / "app.js").read_text(encoding="utf-8")
    imported = re.findall(r'^import .* from "([^"]+)";$', script, flags=re.MULTILINE)
    assert "./qrcode.js" in imported
    assert [path for path in imported if not (STATIC / path).is_file()] == []


def test_every_element_the_script_uses_exists() -> None:
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    script = (STATIC / "app.js").read_text(encoding="utf-8")
    ids = set(re.findall(r'\$\("([\w-]+)"\)', script))
    assert ids and ids <= set(re.findall(r'id="([\w-]+)"', html))


def test_the_song_is_linked_with_apples_badge() -> None:
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    link = re.search(r'<a id="apple-link".*?</a>', html, flags=re.DOTALL)
    assert link and 'src="apple-music-badge.svg"' in link[0]


def test_apples_badge_and_marks_can_be_hidden_for_other_sources() -> None:
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    script = (STATIC / "app.js").read_text(encoding="utf-8")
    marks = re.search(r'<span id="apple-marks">.*?</span>', html, flags=re.DOTALL)
    assert marks and "marcas de Apple Inc." in marks[0]
    for element in ("apple-link", "apple-marks", "recording"):
        assert f'$("{element}").hidden = ' in script


def test_every_audio_source_has_its_notice() -> None:
    script = (STATIC / "app.js").read_text(encoding="utf-8")
    sources = re.search(r"const SOURCES = \{(.*?)\n\};", script, flags=re.DOTALL)
    assert sources
    assert re.findall(r"^  (\w+): \{", sources[1], flags=re.MULTILINE) == [
        "apple", "wikimedia", "mock", "off"
    ]


def test_sound_is_off_until_the_player_turns_it_on() -> None:
    """Only the sound button may start the audio: no other button, no page load."""
    script = (STATIC / "app.js").read_text(encoding="utf-8")
    assert "let soundOn = false;" in script
    assert script.count("soundOn = true") == 1
    assert script.count("turnSoundOn") == 2  # its definition and the button's listener
