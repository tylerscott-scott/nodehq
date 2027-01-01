"""Keep real device identifiers, credentials and authoring metadata out of releases."""

import hashlib
import os
from pathlib import Path
import re
import subprocess

from PIL import Image
import pytest

ROOT = Path(__file__).resolve().parents[1]
PATTERNS = {
    "home directory": r"/(?:Users|home)/[\w.~-]+",
    "tailnet": r"(?<![\w-])(?:[\w-]+\.)+ts\.net\b",
    "email": r"(?<![\w.+%-])[\w.+%-]+@(?:[\w-]+\.)+[a-z]{2,}\b",
    "private IP": r"(?<!\d)(?:192\.168|10\.\d{1,3}|172\.(?:1[6-9]|2\d|3[01])|100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7]))\.\d{1,3}\.\d{1,3}(?!\d)",
    "MAC": r"\b(?:[a-f0-9]{2}[:-]){5}[a-f0-9]{2}\b",
    "key": r"\b(?:sk-|ghp_|github_pat_|tskey-|AKIA|xox[bap]-)[a-z0-9_-]{8,}",
    "legacy name": "Tail" + "Deck",
}
RULES = {kind: re.compile(pattern, re.I) for kind, pattern in PATTERNS.items()}

# Only the named demo devices, companion fixtures and documentation examples.
SAMPLE_DNS = {
    "tailnet.ts.net", "example.tailnet.ts.net", "node.example.ts.net", "mac-studio.example.tailnet.ts.net",
    *(f"{name}.tailnet.ts.net" for name in (
        "mac-studio", "workstation-pc", "iphone-17-pro", "ipad", "mini-pc", "linux-box", "other-host", "node"
    )),
}


def placeholder(kind, value, path):
    if kind == "home directory":
        return value == "/Users/example"
    if kind == "tailnet":
        return value.lower() in SAMPLE_DNS
    if kind == "email":
        return value.lower().split("@")[-1] in {"example.com", "example.test", "example.invalid"}
    if kind == "private IP":
        # Demo fleet and the individual synthetic peers used in fleet and auth tests.
        return value.startswith("100.64.10.") or (
            path.parts[0] == "tests" and re.fullmatch(r"100\.64\.0\.(2|3|5|11|12|21|33|4[0-3]|99)", value)
        )
    if kind == "MAC":
        # Locally administered sample WoL targets and the sequential parser fixture.
        mac = value.upper().replace("-", ":")
        return mac.startswith("02:00:00:") or mac == "AA:BB:CC:DD:EE:FF"
    return False


def checkout_files():
    try:
        names = subprocess.check_output(["git", "ls-files", "-z"], cwd=ROOT, stderr=subprocess.DEVNULL)
    except (OSError, subprocess.CalledProcessError):
        excluded = {".git", ".venv", "venv", "node_modules", "proof", "__pycache__", ".pytest_cache", "build", "dist"}
        for folder, dirs, files in os.walk(ROOT):
            dirs[:] = [d for d in dirs if d not in excluded]
            for name in files:
                if name != ".git":
                    yield (Path(folder) / name).relative_to(ROOT)
    else:
        for name in names.split(b"\0"):
            if name:
                yield Path(os.fsdecode(name))


def violations(line, path):
    for kind, regex in RULES.items():
        for match in regex.finditer(line):
            if not placeholder(kind, match.group(), path):
                yield kind


@pytest.fixture(scope="module")
def tracked():
    # Git runs before the function-scoped host adapter sandbox is installed.
    return list(checkout_files())


def test_no_private_data(tracked):
    assert Path("README.md") in tracked
    failures = []
    for path in tracked:
        source = ROOT / path
        if source.is_symlink() or not source.is_file():
            continue
        data = source.read_bytes()
        if b"\0" in data:
            continue
        for number, line in enumerate(data.decode("utf-8", errors="replace").splitlines(), 1):
            failures.extend(f"{path}:{number} ({kind})" for kind in violations(line, path))
    # Don't echo potential secrets to CI.
    assert not failures, "\n".join(failures)


def test_scanner_boundaries():
    path = Path("README.md")
    for value in [
        "/Users/" + "operator", "/home/" + "operator", "real." + "tailnet.ts.net",
        "operator@" + "private.test", "aa:bb:cc:" + "01:02:03", "tail" + "deck",
        *(prefix + ".1.2" for prefix in ("192.168", "10.2", "172.16", "172.31", "100.64", "100.127")),
        *(prefix + "a" * 20 for prefix in ("sk-", "ghp_", "github_pat_", "tskey-", "AKIA", "xoxb-", "xoxa-", "xoxp-")),
    ]:
        assert list(violations(value, path)), value
    assert not list(violations("dusk-mountains.jpg 172.32.1.1 100.128.1.2", path))


def check_png(data):
    pos = 8
    while pos < len(data):
        size = int.from_bytes(data[pos:pos + 4], "big")
        kind = data[pos + 4:pos + 8]
        assert kind not in {b"tEXt", b"zTXt", b"iTXt", b"eXIf"}, kind
        pos += size + 12
    assert pos == len(data)


def check_gif(data):
    # Skip color tables and length-prefixed sub-blocks. Compressed pixels can
    # legitimately contain the same bytes as the comment extension marker.
    def palette(flags):
        return 3 * (2 << (flags & 7)) if flags & 128 else 0

    pos = 13 + palette(data[10])
    while data[pos] != 0x3B:
        if data[pos] == 0x21:
            assert data[pos + 1] not in {0xFE, 0x01}, "GIF comment or plain text"
            if data[pos + 1] == 0xFF:
                assert not data[pos + 3:pos + 14].upper().startswith((b"XMP", b"EXIF"))
            pos += 2
        else:
            assert data[pos] == 0x2C
            pos += 11 + palette(data[pos + 9])  # descriptor, local table, LZW code size
        while data[pos]:
            pos += 1 + data[pos]
        pos += 1


@pytest.mark.parametrize("path", sorted((ROOT / "docs/media").rglob("*")), ids=lambda p: p.name)
def test_media_metadata(path):
    if path.suffix.lower() not in {".png", ".gif"}:
        return
    with Image.open(path) as image:
        assert not image.getexif()
        assert not {"exif", "xmp", "comment", "XML:com.adobe.xmp"}.intersection(image.info)
    (check_png if path.suffix.lower() == ".png" else check_gif)(path.read_bytes())


def check_public_proof(text: str) -> None:
    """Scan pasted PR text and logs without printing matches or allowing fixture exceptions."""
    for number, line in enumerate(text.splitlines(), 1):
        for kind, regex in RULES.items():
            if regex.search(line):
                raise ValueError(f"Line {number} contains a possible {kind}")


def test_public_proof_rejects_private_paths() -> None:
    check_public_proof("Browser checks passed. See proof/dashboard.png")
    for prefix in ("Users", "home"):
        with pytest.raises(ValueError, match="Line 2 contains a possible home directory") as error:
            check_public_proof(f"Browser checks passed.\nSee /{prefix}/sample/proof/dashboard.png")
        assert "sample" not in str(error.value)


def test_release_exclusion_is_impersonal():
    note = next(line for line in (ROOT / "docs/RELEASE_NOTES_1.3.0.md").read_text().splitlines()
                if "#26" in line).split(". ", 1)[0] + "."
    exclusions = [line for line in (ROOT / "PROGRESS.md").read_text().splitlines() if "#26" in line]
    assert exclusions == [note]


if __name__ == "__main__":
    import sys

    try:
        check_public_proof(sys.stdin.read())
    except ValueError as error:
        sys.exit(str(error))


def test_fleet_gallery_excludes_retired_captures():
    # Reject the retired non-Demo files even if renamed. Review new pixels separately.
    retired = {
        "cbc586fc55eb9d9d0aa5a7f928363c9a4fe9d1cdbc90da03829194660970fc62",
        "c9c3fb26962ccab1a8ae354684932f4f232d426d07ed89c0e7f11d5882e06d1e",
        "307e765221fbd47c76b8e1f571f2537d4934782eb36fef83e65eff2e118ef077",
        "ed1a2dbee3a192d0e2043fd5652705e1638b0f95e9fd98dc04b0ccab211e01ed",
    }
    gallery = ROOT / "docs/media/pr-proof/v1.4-local-ai"
    captures = list(gallery.glob("*.jpg"))
    assert captures
    for path in captures:
        assert hashlib.sha256(path.read_bytes()).hexdigest() not in retired
        with Image.open(path) as image:
            assert not image.getexif()
            assert not {"xmp", "comment"}.intersection(image.info)
