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


@pytest.fixture(scope="module")
def ambiguous_qr_resolution():
    script = r"""
    import fs from "node:fs";
    import { liveDeviceSlug, shareUrlForDevice } from "./nodehq/static/qr.js";

    const origin = "https://mac-studio.example.tailnet.ts.net:8840";
    const localhostPeers = [
      { id: "device-aaa111", name: "iPhone", hostname: "localhost" },
      { id: "device-bbb222", name: "iPad", hostname: "localhost" },
    ];
    const dupLab = [
      { id: "lab.home", name: "Home Lab", hostname: "lab.home" },
      { id: "lab.work", name: "Work Lab", hostname: "lab.work" },
    ];
    const nameCollidesWithId = [
      { id: "device-aaa111", name: "device-bbb222", hostname: "first" },
      { id: "device-bbb222", name: "Second", hostname: "second" },
    ];

    // Extract and test resolveDeviceForHash from app.js so exact ID wins before hostname/name slugs.
    const appSrc = fs.readFileSync("./nodehq/static/app.js", "utf8");
    const start = appSrc.indexOf("function slugifyFragment(");
    const end = appSrc.indexOf("let lastFocusedDeviceHash");
    if (start < 0 || end <= start) {
      throw new Error("Could not locate resolveDeviceForHash in app.js");
    }
    const resolveDeviceForHash = new Function(
      "liveDeviceSlug",
      appSrc.slice(start, end) + "\nreturn resolveDeviceForHash;",
    )(liveDeviceSlug);

    console.log(JSON.stringify({
      localhost0: shareUrlForDevice(localhostPeers[0], { origin, devices: localhostPeers }),
      localhost1: shareUrlForDevice(localhostPeers[1], { origin, devices: localhostPeers }),
      localhost1SoloSlug: liveDeviceSlug(localhostPeers[1]),
      dupLab0: shareUrlForDevice(dupLab[0], { origin, devices: dupLab }),
      dupLab1: shareUrlForDevice(dupLab[1], { origin, devices: dupLab }),
      resolvedLocalhost1: resolveDeviceForHash(localhostPeers, "device-bbb222")?.id ?? null,
      resolvedDupLab1: resolveDeviceForHash(dupLab, "lab-work")?.id ?? null,
      resolvedCollision: resolveDeviceForHash(nameCollidesWithId, "device-bbb222")?.id ?? null,
    }));
    """
    return json.loads(subprocess.check_output(["node", "--input-type=module", "-e", script], cwd=ROOT, text=True, timeout=30))


def test_ambiguous_hostname_qr_links_use_stable_id_and_prioritize_id_resolution(ambiguous_qr_resolution):
    origin = "https://mac-studio.example.tailnet.ts.net:8840"
    assert ambiguous_qr_resolution == {
        "localhost0": origin + "/#device=device-aaa111",
        "localhost1": origin + "/#device=device-bbb222",
        "localhost1SoloSlug": "device-bbb222",
        "dupLab0": origin + "/#device=lab-home",
        "dupLab1": origin + "/#device=lab-work",
        "resolvedLocalhost1": "device-bbb222",
        "resolvedDupLab1": "lab.work",
        "resolvedCollision": "device-bbb222",
    }
