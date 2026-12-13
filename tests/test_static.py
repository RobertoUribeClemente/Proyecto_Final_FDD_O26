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
