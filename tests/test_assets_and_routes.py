"""Check both directions of the dashboard asset graph and the bytes served."""

from html.parser import HTMLParser
from io import BytesIO
import json
import re
from urllib.parse import unquote, urljoin, urlsplit

from PIL import Image

from nodehq.main import STATIC_DIR
from nodehq.services.fleet import ICON_FILES
from nodehq.services.screen import render_demo_snapshot_png

ROOT = STATIC_DIR.parents[1]


class PageAssets(HTMLParser):
    def __init__(self):
        super().__init__()
        self.paths = set()

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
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


def assert_blue_or_neutral(source, colors):
    import colorsys

    assert colors, source
    for color in colors:
        hue, saturation, _ = colorsys.rgb_to_hsv(*(value / 255 for value in color))
        if saturation > 0.08:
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
