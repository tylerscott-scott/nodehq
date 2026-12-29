"""Live QR links stay on the active NodeHQ origin and deep-link to a device."""

import json
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def live_share_urls():
    script = r"""
    import { shareUrlForDevice as share } from "./nodehq/static/qr.js";
    const origin = "https://mac-studio.example.tailnet.ts.net:8840";
    console.log(JSON.stringify([
      share({id:"node-1", name:"workstation", hostname:"mac-studio.example.tailnet.ts.net", ip:"100.64.10.10"}, {origin}),
      share({id:"node-2", name:"laptop", hostname:"node.example.ts.net", ip:"100.64.10.11"}, {origin}),
      share({id:"node-3", name:"desktop", hostname:"desktop", ip:"192.0.2.10"}, {origin}),
      share({id:"Workstation A", hostname:"mac-studio.example.tailnet.ts.net", ip:"100.64.10.10"}, {demo:true, origin}),
    ]));
    """
    return json.loads(subprocess.check_output(["node", "--input-type=module", "-e", script], cwd=ROOT, text=True))


def test_live_qr_keeps_serve_port_and_uses_nodehq_device_fragment(live_share_urls):
    origin = "https://mac-studio.example.tailnet.ts.net:8840"
    urls = live_share_urls
    assert urls[0] == origin + "/#device=mac-studio"
    assert urls[1] == origin + "/#device=node"
    assert urls[2] == origin + "/#device=desktop"
    assert all(url.startswith(origin + "/#device=") for url in urls[:3])
    assert "192.0.2.10" not in urls[2]
    assert urls[3] == "https://nodehq.apps.grok.bot/#device=workstation-a"


def test_device_hash_focus_is_wired():
    app = (ROOT / "nodehq/static/app.js").read_text()
    assert "function focusDeviceFromHash()" in app
    assert "function resolveDeviceForHash(" in app
    assert "hashchange" in app
    assert "device-deeplink" in app
    assert ".device-deeplink" in (ROOT / "nodehq/static/styles.css").read_text()


def test_ambiguous_hostname_qr_links_use_stable_id_and_prioritize_id_resolution():
    script = r"""
    import assert from "node:assert/strict";
    import fs from "node:fs";
    import { liveDeviceSlug, shareUrlForDevice } from "./nodehq/static/qr.js";

    const origin = "https://mac-studio.example.tailnet.ts.net:8840";
    const localhostPeers = [
      { id: "device-aaa111", name: "iPhone", hostname: "localhost" },
      { id: "device-bbb222", name: "iPad", hostname: "localhost" },
    ];
    assert.equal(
      shareUrlForDevice(localhostPeers[0], { origin, devices: localhostPeers }),
      origin + "/#device=device-aaa111",
    );
    assert.equal(
      shareUrlForDevice(localhostPeers[1], { origin, devices: localhostPeers }),
      origin + "/#device=device-bbb222",
    );
    // Even without passing the full device list, generic "localhost" uses the stable ID.
    assert.equal(liveDeviceSlug(localhostPeers[1]), "device-bbb222");

    // Duplicate short DNS labels across distinct hosts also disambiguate via stable ID.
    const dupLab = [
      { id: "lab.home", name: "Home Lab", hostname: "lab.home" },
      { id: "lab.work", name: "Work Lab", hostname: "lab.work" },
    ];
    assert.equal(
      shareUrlForDevice(dupLab[0], { origin, devices: dupLab }),
      origin + "/#device=lab-home",
    );
    assert.equal(
      shareUrlForDevice(dupLab[1], { origin, devices: dupLab }),
      origin + "/#device=lab-work",
    );

    // Extract and test resolveDeviceForHash from app.js so exact ID wins before hostname/name slugs.
    const appSrc = fs.readFileSync("./nodehq/static/app.js", "utf8");
    const start = appSrc.indexOf("function slugifyFragment(");
    const end = appSrc.indexOf("let lastFocusedDeviceHash");
    assert.ok(start >= 0 && end > start);
    const resolveDeviceForHash = new Function(
      "liveDeviceSlug",
      appSrc.slice(start, end) + "\nreturn resolveDeviceForHash;",
    )(liveDeviceSlug);

    assert.equal(resolveDeviceForHash(localhostPeers, "device-bbb222")?.id, "device-bbb222");
    assert.equal(resolveDeviceForHash(dupLab, "lab-work")?.id, "lab.work");
    const nameCollidesWithId = [
      { id: "device-aaa111", name: "device-bbb222", hostname: "first" },
      { id: "device-bbb222", name: "Second", hostname: "second" },
    ];
    assert.equal(resolveDeviceForHash(nameCollidesWithId, "device-bbb222")?.id, "device-bbb222");
    """
    subprocess.run(["node", "--input-type=module", "-e", script], cwd=ROOT, check=True)
