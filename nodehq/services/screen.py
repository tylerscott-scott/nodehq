from __future__ import annotations

import io
import socket
import time
from typing import Any
import subprocess
import sys
import tempfile
import os
from pathlib import Path

from PIL import Image, ImageDraw

from nodehq.config import Settings


def get_screen_info(settings: Settings, demo: bool = False) -> dict[str, Any]:
    demo = demo or settings.demo_mode or settings.hosted_demo
    mode = "vnc" if settings.screen_vnc_url else "capture" if settings.screen_control_enabled else "disabled"
    return {
        "mode": "demo" if demo else mode,
        "vnc_url": None if demo else settings.screen_vnc_url or None,
        "vnc_label": "Demo display" if demo else settings.screen_vnc_label,
        "snapshot_url": "/api/screen/snapshot" + ("?demo=1" if demo else ""),
        "refresh_interval_ms": 3000,
        "host": "Mac Studio · Display 1" if demo else socket.gethostname(),
        "snapshot_enabled": demo or (settings.screen_control_enabled and not settings.allow_no_auth),
        "transport": "Demo snapshot" if demo else {"vnc": "VNC", "capture": "Host screen capture", "disabled": "Disabled"}[mode],
    }


def render_demo_snapshot_png(width: int = 960, height: int = 540) -> bytes:
    """Render a crisp dark engineering desktop preview PNG for box/demo mode."""
    img = Image.new("RGB", (width, height), (11, 15, 23))
    draw = ImageDraw.Draw(img)

    for x in range(0, width, 40):
        draw.line([(x, 0), (x, height)], fill=(20, 27, 40), width=1)
    for y in range(0, height, 40):
        draw.line([(0, y), (width, y)], fill=(20, 27, 40), width=1)

    draw.rectangle([(0, 0), (width, 32)], fill=(18, 24, 36))
    draw.text((16, 10), "Mac Studio  |  Tailscale Screen Bridge (Demo)  |  Display 1", fill=(214, 224, 240))
    ts_str = time.strftime("%H:%M:%S")
    draw.text((width - 96, 10), ts_str, fill=(56, 189, 248))

    draw.rounded_rectangle([(28, 56), (520, 496)], radius=12, fill=(15, 21, 33), outline=(42, 55, 78), width=2)
    draw.rectangle([(28, 56), (520, 86)], fill=(23, 31, 46))
    draw.ellipse([(42, 66), (52, 76)], fill=(10, 132, 255))
    draw.ellipse([(60, 66), (70, 76)], fill=(120, 199, 255))
    draw.ellipse([(78, 66), (88, 76)], fill=(214, 232, 248))
    draw.text((104, 65), "tmux: local-ai - llama-server :8080 --metrics", fill=(186, 200, 224))

    lines = [
        "$ llama-server -m demo-model-a-Q4_K_M.gguf --metrics",
        "[demo] Sample inference session",
        "[server] listening on 127.0.0.1:8080 (behind tailscale serve)",
        "[slot 0] prompt eval  : 486.4 tok/s (1,240 tokens)",
        "[slot 0] generation   :  40.6 tok/s (Demo)",
        "[slot 0] draft accept :  75% (1,200 / 1,600 tokens)",
        "[kv]     context      : 12,160 / 32,768 (37.1%)",
        "[health] status=ok    | 0 errors | 0 dropped frames",
    ]
    y = 106
    for idx, line in enumerate(lines):
        color = (120, 199, 255) if ("40.6" in line or "75%" in line or "status=ok" in line) else (196, 210, 232)
        if idx == 0:
            color = (56, 189, 248)
        draw.text((46, y), line, fill=color)
        y += 30

    draw.rounded_rectangle([(548, 56), (932, 264)], radius=12, fill=(15, 21, 33), outline=(42, 55, 78), width=2)
    draw.text((570, 74), "UNIFIED MEMORY & TELEMETRY (DEMO)", fill=(148, 163, 184))
    draw.text((570, 108), "40.6 tok/s  |  75% draft", fill=(120, 199, 255))
    draw.text((570, 144), "Unified RAM: 16 / 32 GB (50%)", fill=(214, 224, 240))
    draw.rectangle([(570, 170), (904, 184)], fill=(30, 41, 59))
    draw.rectangle([(570, 170), (792, 184)], fill=(56, 189, 248))
    draw.text((570, 204), "Memory Pressure: Normal (50% free)", fill=(214, 224, 240))
    draw.rectangle([(570, 230), (904, 244)], fill=(30, 41, 59))
    draw.rectangle([(570, 230), (852, 244)], fill=(120, 199, 255))

    draw.rounded_rectangle([(548, 288), (932, 496)], radius=12, fill=(15, 21, 33), outline=(42, 55, 78), width=2)
    draw.text((570, 308), "SCREEN BRIDGE STATUS", fill=(148, 163, 184))
    draw.text((570, 342), "Mode: Snapshot Stream (Demo)", fill=(226, 232, 240))
    draw.text((570, 372), "Set SCREEN_VNC_URL for live noVNC", fill=(148, 163, 184))
    draw.text((570, 402), "behind tailscale serve HTTPS.", fill=(148, 163, 184))
    draw.text((570, 444), f"Frame timestamp: {ts_str}", fill=(56, 189, 248))

    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def capture_live_screen() -> tuple[bytes, str] | None:
    """Capture the real macOS display. Returns (bytes, media_type) or None if unavailable/not permitted."""
    if sys.platform != "darwin":
        return None
    fd, path = tempfile.mkstemp(suffix=".jpg")
    os.close(fd)
    try:
        proc = subprocess.run(
            ["/usr/sbin/screencapture", "-x", "-C", "-t", "jpg", path],
            shell=False, capture_output=True, timeout=8, check=False,
        )
        if proc.returncode != 0:
            return None
        data = Path(path).read_bytes()
        if len(data) < 100 or not data.startswith(b"\xff\xd8"):
            return None
        return data, "image/jpeg"
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
        return None
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass
