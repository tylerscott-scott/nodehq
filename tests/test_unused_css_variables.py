"""Custom properties defined in the dashboard stylesheet must be used somewhere."""

from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "nodehq" / "static"


def test_css_custom_properties_are_used():
    css_files = sorted(STATIC.rglob("*.css"))
    css = "\n".join(re.sub(r"/\*.*?\*/", "", path.read_text(), flags=re.S) for path in css_files)
    markup = "\n".join(path.read_text() for path in sorted(STATIC.rglob("*.html")))
    script = "\n".join(path.read_text() for path in sorted(STATIC.rglob("*.js")))
    defined = set(re.findall(r"(--[\w-]+)\s*:", css + markup))
    # var(--x) in CSS, HTML or JS, or getPropertyValue/setProperty("--x") in JS.
    referenced = set(re.findall(r"var\(\s*(--[\w-]+)", css + markup + script))
    referenced |= set(re.findall(r"[gs]etProperty\(\s*[\"'](--[\w-]+)", script))
    unused = sorted(defined - referenced)
    assert unused == [], "CSS custom properties nothing uses: " + ", ".join(unused)
