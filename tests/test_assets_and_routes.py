"""Check both directions of the dashboard asset graph and the bytes served."""

from colorsys import rgb_to_hsv
from html.parser import HTMLParser
from io import BytesIO
import json
from status_palette import STATUS_RGB
import re
from urllib.parse import unquote, urljoin, urlsplit

from PIL import Image, ImageColor

from nodehq.main import STATIC_DIR
from nodehq.services.fleet import ICON_FILES
from nodehq.services.screen import render_demo_snapshot_png

ROOT = STATIC_DIR.parents[1]


class PageAssets(HTMLParser):
    def __init__(self):
        super().__init__()
        self.paths = set()
        self.icons = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "link" and "icon" in (attrs.get("rel") or "").lower().split():
            self.icons.append((attrs.get("href"), attrs.get("type")))
        for attr in ("src", "href"):
            if attrs.get(attr):
                self.paths.add(attrs[attr])
        if tag == "meta" and (attrs.get("property") or attrs.get("name")) in {
            "og:image", "og:image:secure_url", "twitter:image", "msapplication-TileImage"
        }:
            self.paths.add(attrs["content"])


def local_path(reference, base="/"):
    url = urlsplit(urljoin(base, reference))
    if url.scheme not in {"", "https", "http"} or (url.netloc and url.netloc != "nodehq.apps.grok.bot"):
        return None
    return unquote(url.path)


def asset_paths():
    page = PageAssets()
    page.feed((STATIC_DIR / "index.html").read_text())
    assert page.icons == [("/static/icon-192.png", "image/png")]
    paths = {local_path(ref) for ref in page.paths}
    # Follow local imports from the entry script, including dynamically loaded modules.
    seen = set()
    pending = [path for path in paths if path and path.endswith(".js")]
    while pending:
        path = pending.pop()
        if path in seen:
            continue
        seen.add(path)
        assert path.startswith("/static/"), path
        script = (STATIC_DIR / path.removeprefix("/static/")).read_text()
        imports = re.findall(r"""(?:\bimport\s*(?:\(\s*)?|\bfrom\s+)['"](\.{1,2}/[^'"\s]+)['"]""", script)
        literals = re.findall(r"""['"`]((?:/static/|(?:\./)?(?:devices|wallpapers)/)[^'"`$]+)['"`]""", script)
        refs = {local_path(ref, path) for ref in imports + literals}
        paths.update(refs)
        pending.extend(ref for ref in refs if ref and ref.endswith(".js"))
    css = (STATIC_DIR / "styles.css").read_text()
    for ref in re.findall(r"""url\(\s*['"]?([^'")]+?)['"]?\s*\)""", css):
        paths.add(local_path(ref, "/static/styles.css"))
    manifest = json.loads((STATIC_DIR / "manifest.webmanifest").read_text())
    paths.update(local_path(icon["src"], "/static/manifest.webmanifest") for icon in manifest["icons"])
    # User-selectable fleet icons can be returned by the API without a JS literal.
    paths.update("/static/devices/" + name for name in ICON_FILES.values())
    return paths - {None}


def test_dashboard_color_literals_are_blue_or_neutral() -> None:
    # Include hover states, gradients and optional device artwork that the
    # demo screenshots don't necessarily exercise.
    for asset in STATIC_DIR.rglob("*"):
        if asset.suffix not in {".css", ".js", ".html", ".svg"}:
            continue
        source = asset.read_text(encoding="utf-8")
        for value in re.findall(r"#(?:[\da-f]{3,4}|[\da-f]{6}|[\da-f]{8})(?![\w-])", source, re.I):
            red, green, blue = ImageColor.getrgb(value)[:3]
            assert red <= green <= blue or (red, green, blue) in STATUS_RGB, (asset.name, value)
        for channels in re.findall(r"rgba?\(\s*(\d+),\s*(\d+),\s*(\d+)", source):
            red, green, blue = map(int, channels)
            assert red <= green <= blue or (red, green, blue) in STATUS_RGB, (asset.name, channels)


def test_keyboard_access_to_scroll_regions():
    page = (STATIC_DIR / "index.html").read_text()
    for selector in ('class="deck-body"', 'id="settings-body"'):
        assert re.search(r'<div [^>]*' + selector + r'[^>]*tabindex="0"', page)
    assert 'id="cmd-list" role="group"' in page
    assert 'id="cmd-close-btn" aria-label="Close" title="Close (Esc)"' in page


def test_readme_targets():
    for target in re.findall(r"\]\(([^)\s]+)", (ROOT / "README.md").read_text()):
        url = urlsplit(target)
        if url.scheme or url.netloc or not url.path:
            continue
        file = ROOT / unquote(url.path.lstrip("/"))
        assert file.is_file() and file.stat().st_size, target


def test_bug_ledger_references_existing_checks():
    ledger = (ROOT / "docs/BUG_LEDGER.md").read_text()
    checks = re.findall(r"`(tests/[^:`]+)::([^`]+)`", ledger)
    assert checks
    for path, check in checks:
        assert check in (ROOT / path).read_text(), (path, check)


def test_assets_and_routes(client):
    paths = asset_paths()
    assert {"/static/app.js", "/static/qr.js"} <= paths
    files = {"/static/" + file.relative_to(STATIC_DIR).as_posix()
             for file in STATIC_DIR.rglob("*") if file.is_file()}
    # The page and social image are addressed through their own top-level routes.
    assert files == {p for p in paths if p.startswith("/static/")} | {"/static/index.html", "/static/og.jpg"}
    for path in sorted(paths | {"/", "/favicon.ico", "/og.jpg"}):
        name = {"/": "index.html", "/favicon.ico": "icon-192.png", "/og.jpg": "og.jpg"}.get(
            path, path.removeprefix("/static/")
        )
        file = STATIC_DIR / name
        assert file.is_file() and file.stat().st_size > 0, path
        response = client.get(path, follow_redirects=False)
        assert response.status_code == 200, path
        mime = response.headers["content-type"].split(";")[0]
        types, magic = {
            ".png": ({"image/png"}, b"\x89PNG\r\n\x1a\n"),
            ".jpg": ({"image/jpeg"}, b"\xff\xd8\xff"),
            ".svg": ({"image/svg+xml"}, b"<svg"),
            ".ico": ({"image/x-icon", "image/vnd.microsoft.icon"}, b"\0\0\1\0"),
            ".js": ({"application/javascript", "text/javascript"}, b""),
            ".css": ({"text/css"}, b""),
            ".html": ({"text/html"}, b"<!DOCTYPE html>"),
            ".webmanifest": ({"application/manifest+json", "application/json"}, b"{"),
        }[file.suffix]
        assert mime in types, (path, mime)
        assert response.content.startswith(magic), path
        assert response.content == file.read_bytes(), path


def test_dashboard_palette_only_blues_and_neutrals():
    # Cover the actual RGB channels, including translucent gradients, SVG
    # stops, JS charts, shorthand CSS and Swift values without hex comments.
    paths = [file for file in STATIC_DIR.rglob("*")
             if file.suffix in {".css", ".js", ".svg", ".html", ".webmanifest"}]
    paths.append(ROOT / "companion/macos-notch/Sources/nodehq-notch/GlacierGlassStyle.swift")
    for path in paths:
        source = path.read_text()
        colors = []
        for code in re.findall(r"#([a-f0-9]{3,4}|[a-f0-9]{6}|[a-f0-9]{8})\b", source, re.I):
            if len(code) <= 4:
                code = "".join(c * 2 for c in code)
            colors.append(bytes.fromhex(code[:6]))
        for rgb in re.findall(r"rgba?\(\s*(\d+)[,\s]+(\d+)[,\s]+(\d+)", source, re.I):
            colors.append(bytes(map(int, rgb)))
        if path.suffix == ".swift":
            swift = r"Color\(\s*red:\s*([\d.]+),\s*green:\s*([\d.]+),\s*blue:\s*([\d.]+)"
            for rgb in re.findall(swift, source):
                colors.append(bytes(round(float(channel) * 255) for channel in rgb))
            assert not re.search(r"\.(?:green|red|orange|yellow|purple|pink|teal|mint|indigo)\b", source)
        else:
            assert not re.search(r"""[:="'\s](?:green|red|orange|yellow|purple|pink|teal|lime|indigo)\s*["';,}]""",
                                 source, re.I), path
        for color in colors:
            hue, saturation, _ = rgb_to_hsv(*(channel / 255 for channel in color))
            assert tuple(color) in STATUS_RGB or saturation == 0 or 195 <= 360 * hue <= 230, (path, color.hex())
def test_dashboard_and_charts_use_blue_or_neutral_colors():
    # Include both desktop and coarse pointer rules, and all chart themes.
    files = ["styles.css", "hardware-health.css", "helper-stats.css", "app.js"]
    files.extend(path.relative_to(STATIC_DIR).as_posix() for path in STATIC_DIR.rglob("*.svg"))
    assert "devices/ai-node.svg" in files
    for name in files:
        source = (STATIC_DIR / name).read_text(encoding="utf-8")
        colors = [tuple(bytes.fromhex(rgb)) for rgb in re.findall(r"#([0-9a-f]{6})(?:[0-9a-f]{2})?\b", source, re.I)]
        colors.extend(tuple(map(int, match)) for match in
                      re.findall(r"rgba?\((\d+)[, ]+(\d+)[, ]+(\d+)", source))
        assert colors
        for red, green, blue in colors:
            assert red <= green <= blue or (red, green, blue) in STATUS_RGB, (name, red, green, blue)
def assert_blue_or_neutral(source, colors):
    import colorsys

    assert colors, source
    for color in colors:
        hue, saturation, _ = colorsys.rgb_to_hsv(*(value / 255 for value in color))
        if saturation > 0.08 and tuple(color) not in STATUS_RGB:
            assert 190 <= hue * 360 <= 235, (source, color)


def test_dashboard_palette_excludes_orange_and_purple():
    paths = [STATIC_DIR / name for name in ("styles.css", "alerts-timeline.css", "app.js")]
    for path in [*paths, *STATIC_DIR.rglob("*.svg")]:
        source = path.read_text()
        colors = set()
        for value in re.findall(r"#([a-fA-F0-9]{3,4}|[a-fA-F0-9]{6}|[a-fA-F0-9]{8})\b", source):
            if len(value) <= 4:
                value = "".join(ch * 2 for ch in value)
            colors.add(tuple(bytes.fromhex(value[:6])))
        colors.update(tuple(map(int, rgb)) for rgb in re.findall(
            r"rgba?\(\s*(\d+),\s*(\d+),\s*(\d+)", source))
        assert_blue_or_neutral(path.name, colors)


def test_generated_preview_uses_dashboard_palette():
    with Image.open(BytesIO(render_demo_snapshot_png())) as preview:
        colors = preview.convert("RGB").getcolors(maxcolors=preview.width * preview.height)
        assert_blue_or_neutral("demo snapshot", {color for _, color in colors})


def test_syntax_gate_covers_all_dashboard_scripts():
    commands = (ROOT / "scripts/test.sh").read_text().splitlines()
    for script in STATIC_DIR.glob("*.js"):
        assert f"node --check {script.relative_to(ROOT).as_posix()}" in commands


def test_companion_status_colors():
    style = (ROOT / "companion/macos-notch/Sources/nodehq-notch/GlacierGlassStyle.swift").read_text()
    for name, expected in [("Online", "10b981"), ("Idle", "f59e0b"), ("Offline", "94a3b8")]:
        match = re.search(rf"status{name} = Color\(red: ([\d.]+), green: ([\d.]+), blue: ([\d.]+)\)", style)
        assert match and bytes(round(float(c) * 255) for c in match.groups()).hex() == expected


def assert_viewer_palette(color, source):
    # Allow the sky-to-navy range and achromatic pixels (white text, shadows, QR).
    hue, saturation, _ = rgb_to_hsv(*(channel / 255 for channel in color))
    assert saturation == 0 or 195 <= hue * 360 <= 230, (source, tuple(color))


def test_theme_chart_and_device_colors_exclude_orange_and_purple():
    # Check both the optional dark themes and the SVG palettes generated in JS.
    # Accents stay blue/neutral; online green, idle/degraded amber (BUG-225/227),
    # and error red remain distinct semantic status colors.
    for path in STATIC_DIR.rglob("*"):
        if path.suffix not in {".css", ".js", ".html", ".svg", ".webmanifest"}:
            continue
        source = path.read_text()
        colors = []
        for literal in re.findall(r"#([0-9a-f]{8}|[0-9a-f]{6}|[0-9a-f]{3,4})\b", source, re.I):
            if len(literal) <= 4:
                literal = "".join(c * 2 for c in literal)
            colors.append(tuple(bytes.fromhex(literal[:6])))
        for components in re.findall(r"rgba?\(\s*(\d+)[,\s]+(\d+)[,\s]+(\d+)", source, re.I):
            colors.append(tuple(map(int, components)))
        for color in colors:
            if path.name == "viewer.css":
                assert_viewer_palette(color, path)
                continue
            if color in STATUS_RGB:
                continue
            hue, saturation, _ = rgb_to_hsv(*(channel / 255 for channel in color))
            degrees = hue * 360
            assert saturation == 0 or 195 <= degrees <= 230 or 130 <= degrees <= 180, (path, color)


def test_demo_snapshot_palette_is_blue_and_white():
    with Image.open(BytesIO(render_demo_snapshot_png())) as snapshot:
        colors = snapshot.convert("RGB").getcolors(maxcolors=snapshot.width * snapshot.height)
        assert colors
        for _, color in colors:
            assert_viewer_palette(color, "demo snapshot")
