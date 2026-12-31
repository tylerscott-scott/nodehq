"""Pin the same byte-mode matrices on Linux that Apple Vision reads on macOS."""

import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET

from PIL import Image
import pytest

ROOT = Path(__file__).resolve().parents[1]
GOLDEN = Path(__file__).with_name("qr_matrices.json")
CASES = [
    ["HELLO WORLD"], [""], ["https://mac-studio.example.tailnet.ts.net/"],
    ["http://100.64.10.10:8840/"], ["https://nodehq.apps.grok.bot/#device=workstation"],
    ["https://example.test/" + "ab" * 50], ["Café 東京 🌍"],
    *[["Mask verification", "M", 2, mask] for mask in range(8)],
    *[[f"Version {v} {ecc}", ecc, v, v % 8] for ecc in ("L", "M") for v in range(1, 11)],
]


@pytest.fixture(scope="module")
def symbols():
    script = r"""
    import assert from "node:assert/strict";
    import { encode, encodeMasked, toSvg, QrTooLongError } from "./nodehq/static/qr.js";
    Object.hasOwn = undefined;
    const limits = {M: [14,26,42,62,84,106,122,152,180,213], L: [17,32,53,78,106,134,154,192,230,271]};
    for (const [ecc, capacities] of Object.entries(limits)) {
      capacities.forEach((n, i) => {
        const text = "x".repeat(n);
        const opts = {ecc, maxVersion:i+1};
        assert.equal(encode(text, opts).version, i+1);
        assert.throws(() => encode(text+"x", opts), QrTooLongError);
        if (i < 9) assert.equal(encode(text+"x", {ecc}).version, i+2);
        else assert.throws(() => encode(text+"x", {ecc}), QrTooLongError);
      });
    }
    assert.equal(encode("é".repeat(8)).version, 2);
    assert.equal(encode("x", {minVersion:7}).version, 7);
    assert.throws(() => encodeMasked("x".repeat(15), "M", 1, 0), QrTooLongError);
    console.log(JSON.stringify(JSON.parse(process.argv[1]).map(args => {
      const qr = args.length === 1 ? encode(...args) : encodeMasked(...args);
      const {modules, size, version, ecc, mask, getModule} = qr;
      assert.ok(modules instanceof Uint8Array);
      assert.equal(modules.length, size * size);
      assert.equal(size, 17 + 4 * version);
      assert.equal(ecc, args[1] ?? "M");
      if (args.length > 1) assert.equal(mask, args[3]);
      for (const [row, col] of [[0,0], [0,size-7], [size-7,0]]) {
        for (let r=0; r<7; r++) for (let c=0; c<7; c++)
          assert.equal(getModule(row+r,col+c), Number(Math.max(Math.abs(r-3),Math.abs(c-3)) !== 2));
      }
      for (let i=8; i<size-8; i++) {
        assert.equal(getModule(6,i), 1-i%2);
        assert.equal(getModule(i,6), 1-i%2);
      }
      assert.equal(getModule(size-8,8), 1);
      return {version, mask, bits: modules.join(""), svg:toSvg(qr)};
    })));
    """
    return json.loads(subprocess.check_output(
        ["node", "--input-type=module", "-e", script, json.dumps(CASES)], cwd=ROOT, timeout=30
    ))


def test_qr_matrices(symbols):
    assert symbols[5]["version"] >= 7
    assert [hashlib.sha256(qr["bits"].encode()).hexdigest() for qr in symbols] == json.loads(GOLDEN.read_text())


def render_svg(qr):
    svg = ET.fromstring(qr["svg"])
    size = 17 + 4 * qr["version"]
    side = size + 8
    assert svg.attrib["viewBox"] == f"0 0 {side} {side}"
    assert svg.attrib["shape-rendering"] == "crispEdges"
    rect, path = svg
    assert rect.attrib["fill"] == "#fff" and path.attrib["fill"] == "#000"
    image = Image.new("L", (side, side), 255)
    for x, y in re.findall(r"M(\d+) (\d+)h1v1h-1z", path.attrib["d"]):
        assert 4 <= int(x) < side - 4 and 4 <= int(y) < side - 4
        image.putpixel((int(x), int(y)), 0)
    assert image.crop((4, 4, side - 4, side - 4)).tobytes() == bytes(
        0 if bit == "1" else 255 for bit in qr["bits"]
    )
    return image.resize((side * 8, side * 8), Image.Resampling.NEAREST)


@pytest.fixture(scope="module")
def rendered(symbols, tmp_path_factory):
    folder = tmp_path_factory.mktemp("qr")
    files = []
    for i, qr in enumerate(symbols):
        path = folder / f"{i}.png"
        render_svg(qr).save(path)
        files.append(path)
    return files


def test_svg_quiet_zone_and_pixels(rendered):
    assert len(rendered) == len(CASES)


def decode_with_vision(rendered, output):
    subprocess.run(
        ["swift", Path(__file__).with_name("decode_qr.swift"), output, *rendered],
        check=True, timeout=180,
    )
    return json.loads(output.read_text(encoding="utf-8"))


def test_vision_ignores_stdout_diagnostics(tmp_path, monkeypatch):
    def noisy_decoder(args, **kwargs):
        args[2].write_text('["Café", ""]', encoding="utf-8")
        return subprocess.CompletedProcess(args, 0, stdout=b"Vision diagnostic\n")

    monkeypatch.setattr(subprocess, "run", noisy_decoder)
    assert decode_with_vision([tmp_path / "a.png", tmp_path / "b.png"], tmp_path / "out.json") == ["Café", ""]


@pytest.fixture(scope="module")
def decoded(rendered):
    return decode_with_vision(rendered, rendered[0].parent / "decoded.json")


@pytest.mark.skipif(sys.platform != "darwin" or not shutil.which("swift"), reason="Apple Vision requires macOS and Swift")
def test_vision_decode(decoded):
    assert decoded == [case[0] for case in CASES]


@pytest.fixture(scope="module")
def share_urls():
    script = r"""
    import { shareUrlForDevice as share } from "./nodehq/static/qr.js";
    const origin = "https://user:password@example.test/?token=omit";
    const device = {id:"Workstation A", hostname:"mac-studio.example.tailnet.ts.net.", ip:"100.64.10.10"};
    console.log(JSON.stringify([
        share(device, {origin}),
        share({...device, hostname:"short"}, {origin}),
        share({ip:"2001:db8::1"}, {origin}),
        share({id:"node #1", hostname:"user@example.test/?token=omit", ip:"—"}, {origin}),
        share({id:"bad?token=omit", hostname:"user@example.test"}, {origin}),
        ...["demo", "serverDemo", "readOnly"].map(key => share(device, {[key]:true, origin})),
    ]));
    """
    return json.loads(subprocess.check_output(["node", "--input-type=module", "-e", script], cwd=ROOT))


def test_share_urls(share_urls):
    assert share_urls[:5] == [
        "https://example.test/#device=mac-studio", "https://example.test/#device=short",
        "https://example.test/#device=device", "https://example.test/#device=user-example",
        "https://example.test/#device=user-example",
    ]
    for url in share_urls[:5]:
        assert ":8840" not in url or url.startswith("https://example.test:8840/")
        assert "mac-studio.example.tailnet.ts.net" not in url
        assert "100.64.10.10" not in url
    for url in share_urls[5:]:
        assert re.fullmatch(r"https://nodehq\.apps\.grok\.bot/#device=[a-z0-9-]+", url)
        assert url.endswith("#device=workstation-a")
