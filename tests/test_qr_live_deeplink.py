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
    const origin = "https://tylers-mac-studio.tail2e9096.ts.net:8840";
    console.log(JSON.stringify([
      share({id:"nv2rjtbdr821cntrl", name:"Tyler's Mac Studio", hostname:"tylers-mac-studio.tail2e9096.ts.net", ip:"100.122.74.80"}, {origin}),
      share({id:"ntxvwhgpvs11cntrl", name:"Dell Tower", hostname:"tyler-aaa-dell.tail2e9096.ts.net", ip:"100.79.192.14"}, {origin}),
      share({id:"alienware-r7", name:"Alienware PC", hostname:"Alienware-PC", ip:"192.168.4.27"}, {origin}),
      share({id:"Workstation A", hostname:"mac-studio.example.tailnet.ts.net", ip:"100.64.10.10"}, {demo:true, origin}),
    ]));
    """
    return json.loads(subprocess.check_output(["node", "--input-type=module", "-e", script], cwd=ROOT, text=True))


def test_live_qr_keeps_serve_port_and_uses_nodehq_device_fragment(live_share_urls):
    origin = "https://tylers-mac-studio.tail2e9096.ts.net:8840"
    urls = live_share_urls
    assert urls[0] == origin + "/#device=tylers-mac-studio"
    assert urls[1] == origin + "/#device=tyler-aaa-dell"
    assert urls[2] == origin + "/#device=alienware-pc"
    assert all(url.startswith(origin + "/#device=") for url in urls[:3])
    assert "192.168.4.27" not in urls[2]
    assert urls[3] == "https://nodehq.apps.grok.bot/#device=workstation-a"


def test_device_hash_focus_is_wired():
    app = (ROOT / "nodehq/static/app.js").read_text()
    assert "function focusDeviceFromHash()" in app
    assert "hashchange" in app
    assert "device-deeplink" in app
    assert ".device-deeplink" in (ROOT / "nodehq/static/styles.css").read_text()
