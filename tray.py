"""Ga4iVPN Dumb Tray Microservice.
Spawned ONLY when the GUI window is minimized/hidden.
Knows NOTHING about sing-box, xray, configs, or split-tun.
"""
from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Any

import pystray
import requests
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"
TOKEN_FILE = DATA / "api_token.txt"
SHOW_FLAG = DATA / "show_gui.flag"
QUIT_FLAG = DATA / "quit_gui.flag"
TRAY_BASE_ICON = ROOT / "web" / "tray_base.png"
DAEMON_URL = "http://127.0.0.1:17777"

_SESSION = requests.Session()
_SESSION.trust_env = False


def _token() -> str:
    return TOKEN_FILE.read_text(encoding="utf-8").strip() if TOKEN_FILE.exists() else ""


def _req(method: str, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
    headers = {"Authorization": f"Bearer {_token()}", "Content-Type": "application/json"}
    try:
        r = _SESSION.request(
            method,
            f"{DAEMON_URL}{path}",
            headers=headers,
            data=json.dumps(body).encode("utf-8") if body is not None else None,
            timeout=5,
        )
        return r.json()
    except Exception:
        return {"ok": False}


def _make_icon(connected: bool, daemon_up: bool) -> Image.Image:
    size = 64
    if TRAY_BASE_ICON.exists():
        img = Image.open(TRAY_BASE_ICON).convert("RGBA").resize((size, size), Image.Resampling.NEAREST)
    else:
        img = Image.new("RGBA", (size, size), (20, 23, 25, 255))
    d = ImageDraw.Draw(img)
    if not daemon_up:
        led = (130, 134, 140, 255)
    elif connected:
        led = (153, 220, 161, 255)
    else:
        led = (255, 191, 89, 255)
    # Crisp circular status indicator tucked in bottom-right corner
    d.ellipse((44, 44, 63, 63), fill=(20, 23, 25, 255))
    d.ellipse((47, 47, 60, 60), fill=led)
    if connected and daemon_up:
        d.ellipse((50, 50, 54, 54), fill=(224, 250, 227, 255))
    return img


def main() -> None:
    DATA.mkdir(parents=True, exist_ok=True)
    stop_evt = threading.Event()

    def open_gui(icon: Any = None, item: Any = None) -> None:
        SHOW_FLAG.write_text("1", encoding="utf-8")
        stop_evt.set()
        if icon:
            icon.stop()

    def toggle_vpn(icon: Any = None, item: Any = None) -> None:
        threading.Thread(target=lambda: _req("POST", "/api/toggle", {}), daemon=True).start()

    def quit_all(icon: Any = None, item: Any = None) -> None:
        _req("POST", "/api/shutdown", {})
        QUIT_FLAG.write_text("1", encoding="utf-8")
        stop_evt.set()
        if icon:
            icon.stop()

    icon = pystray.Icon(
        "Ga4iVPN-Tray",
        _make_icon(False, False),
        "Ga4iVPN",
        menu=pystray.Menu(
            pystray.MenuItem("Открыть GUI", open_gui, default=True),
            pystray.MenuItem("Включить / Выключить VPN", toggle_vpn),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Выход (выключить VPN)", quit_all),
        ),
    )

    def poll_loop() -> None:
        last_state: tuple[bool, bool, str] | None = None
        while not stop_evt.is_set():
            res = _req("GET", "/api/status")
            up = bool(res.get("ok"))
            st = res.get("status") or {}
            conn = bool(st.get("connected"))
            name = str(st.get("node_name") or "")
            cur = (up, conn, name)
            if cur != last_state:
                last_state = cur
                icon.icon = _make_icon(conn, up)
                icon.title = f"Ga4iVPN — {'ON: ' + name if conn else ('OFF' if up else 'Ядро OFF')}"
            stop_evt.wait(2.0)

    threading.Thread(target=poll_loop, daemon=True).start()
    retire = DATA / f"retire-tray-{os.getpid()}.flag"

    def check_retirement() -> None:
        while not stop_evt.wait(.2):
            if retire.exists():
                stop_evt.set()
                icon.stop()
                return

    threading.Thread(target=check_retirement, daemon=True).start()
    try:
        icon.run()
    finally:
        retire.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
