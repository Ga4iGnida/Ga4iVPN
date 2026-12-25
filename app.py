"""Ga4iVPN Dumb GUI Client (pywebview / WebView2).
COMPLETELY decoupled from sing-box, xray, configs, and supervisor!
Zero imports from core.* — pure HTTP client talking to daemon.py (127.0.0.1:17777).
While the GUI is open there is NO tray icon; minimizing/closing hides it to tray.py.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

import requests
import webview
import winsound

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"
WEB_DIR = ROOT / "web"
PREFS_FILE = Path.home() / ".ga4ivpn" / "arcade.json"
CAST = ("billy", "van", "ricardo")
SHARED_CUES = ("wrong_door", "boss", "five", "import", "shift", "sorry")
TOKEN_FILE = DATA / "api_token.txt"
SHOW_FLAG = DATA / "show_gui.flag"
QUIT_FLAG = DATA / "quit_gui.flag"
DAEMON_URL = "http://127.0.0.1:17777"
CREATION_NO_WINDOW = 0x08000000 if os.name == "nt" else 0

_SESSION = requests.Session()
_SESSION.trust_env = False


def _token() -> str:
    return TOKEN_FILE.read_text(encoding="utf-8").strip() if TOKEN_FILE.exists() else ""


def _pythonw() -> str:
    p = Path(sys.executable)
    pw = p.with_name("pythonw.exe")
    return str(pw if pw.exists() else p)


def _call(method: str, path: str, body: dict[str, Any] | None = None, timeout: float = 90.0) -> dict[str, Any]:
    headers = {"Authorization": f"Bearer {_token()}", "Content-Type": "application/json"}
    try:
        r = _SESSION.request(
            method,
            f"{DAEMON_URL}{path}",
            headers=headers,
            data=json.dumps(body).encode("utf-8") if body is not None else None,
            timeout=timeout,
        )
        return r.json()
    except Exception as exc:
        return {"ok": False, "error": f"Ядро (daemon) не отвечает ({DAEMON_URL}): {exc}"}


class GuiApi:
    def __init__(self) -> None:
        self._window: webview.Window | None = None

    def arcade_preferences(self) -> dict[str, Any]:
        try:
            source = PREFS_FILE if PREFS_FILE.exists() else DATA / "arcade.json"
            prefs = json.loads(source.read_text(encoding="utf-8"))
            if isinstance(prefs, dict):
                return prefs
        except (OSError, ValueError):
            pass
        return {}

    def arcade_save(self, fighter: int, sound: bool, linked: bool) -> bool:
        if fighter not in range(len(CAST)):
            return False
        prefs = {"fighter": fighter, "sound": bool(sound), "linked": bool(linked)}
        PREFS_FILE.parent.mkdir(parents=True, exist_ok=True)
        temp = PREFS_FILE.with_suffix(".tmp")
        temp.write_text(json.dumps(prefs), encoding="utf-8")
        temp.replace(PREFS_FILE)
        return True

    def arcade_voice(self, actor: str, cue: str) -> bool:
        if cue == "stop":
            winsound.PlaySound(None, 0)
            return True
        if cue in SHARED_CUES:
            clip = WEB_DIR / "voices" / f"{cue}.wav"
        elif actor in CAST and cue in ("select", "connect", "disconnect", "probe"):
            clip = WEB_DIR / "voices" / f"{actor}-{cue}.wav"
        else:
            return False
        if not clip.exists():
            return False
        try:
            winsound.PlaySound(str(clip), winsound.SND_FILENAME | winsound.SND_NODEFAULT | winsound.SND_ASYNC)
            return True
        except RuntimeError:
            return False

    def window_action(self, action: str) -> None:
        w = self._window
        if not w:
            return
        if action == "tray":
            w.minimize()
        elif action == "zoom":
            if str(w.native.WindowState) == "Maximized":
                w.restore()
            else:
                w.maximize()
        elif action == "resize":
            import ctypes
            from ctypes import wintypes
            user32 = ctypes.windll.user32
            user32.ReleaseCapture()
            user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
            hwnd = wintypes.HWND(w.native.Handle.ToInt64())
            user32.PostMessageW(hwnd, 0x0112, 0xF008, 0)

    def set_window(self, win: webview.Window) -> None:
        self._window = win

    def get_bootstrap(self) -> dict[str, Any]:
        return _call("GET", "/api/bootstrap", timeout=5.0)

    def get_status(self) -> dict[str, Any]:
        return _call("GET", "/api/status", timeout=3.0)

    def get_nodes(self) -> dict[str, Any]:
        return _call("GET", "/api/nodes", timeout=3.0)

    def toggle_connect(self, node_id: str | None = None) -> dict[str, Any]:
        return _call("POST", "/api/toggle", {"node_id": node_id}, timeout=20.0)

    def connect_node(self, node_id: str) -> dict[str, Any]:
        return _call("POST", "/api/connect", {"node_id": node_id}, timeout=20.0)

    def disconnect(self) -> dict[str, Any]:
        return _call("POST", "/api/disconnect", {}, timeout=10.0)

    def set_node_engine(self, node_id: str, engine: str) -> dict[str, Any]:
        return _call("POST", "/api/node/engine", {"node_id": node_id, "engine": engine}, timeout=5.0)

    def delete_node(self, node_id: str) -> dict[str, Any]:
        return _call("POST", "/api/node/delete", {"node_id": node_id}, timeout=5.0)

    def probe_all(self, full_services: bool = False, perf_check: bool = False) -> dict[str, Any]:
        return _call("POST", "/api/probe", {"node_ids": None, "full_services": full_services, "perf_check": perf_check}, timeout=120.0)

    def probe_node(self, node_id: str) -> dict[str, Any]:
        return _call("POST", "/api/probe", {"node_ids": [node_id], "full_services": True, "perf_check": True}, timeout=60.0)

    def probe_group(self, node_ids: list[str], full_services: bool = False) -> dict[str, Any]:
        return _call("POST", "/api/probe", {"node_ids": node_ids, "full_services": full_services, "perf_check": False}, timeout=120.0)

    def set_balancer_mode(self, mode: str, enabled: bool | None = None, trigger: bool = False) -> dict[str, Any]:
        body: dict[str, Any] = {"mode": mode, "trigger": bool(trigger)}
        if enabled is not None:
            body["enabled"] = bool(enabled)
        return _call("POST", "/api/balancer/mode", body, timeout=5.0)

    def run_balancer(self, connect_if_idle: bool = True) -> dict[str, Any]:
        return _call("POST", "/api/balancer/run", {"connect_if_idle": bool(connect_if_idle)}, timeout=5.0)

    def rename_group(self, old_name: str, new_name: str) -> dict[str, Any]:
        return _call("POST", "/api/group/rename", {"old_name": old_name, "new_name": new_name}, timeout=10.0)

    def delete_group(self, name: str) -> dict[str, Any]:
        return _call("POST", "/api/group/delete", {"name": name}, timeout=10.0)

    def refresh_group(self, name: str) -> dict[str, Any]:
        return _call("POST", "/api/group/refresh", {"name": name}, timeout=40.0)

    def import_input(self, raw_text: str, group_name: str = "") -> dict[str, Any]:
        return _call("POST", "/api/import", {"text": raw_text, "group": group_name}, timeout=25.0)

    def refresh_subs(self) -> dict[str, Any]:
        return _call("POST", "/api/subs/refresh", {}, timeout=40.0)

    def save_split_tun(self, data: dict[str, Any]) -> dict[str, Any]:
        return _call("POST", "/api/split-tun", data, timeout=20.0)

    def save_settings(self, data: dict[str, Any]) -> dict[str, Any]:
        return _call("POST", "/api/settings", data, timeout=5.0)

    def get_logs(self) -> list[str]:
        res = _call("GET", "/api/logs", timeout=5.0)
        return res.get("logs") or []

    def pick_exe_file(self) -> dict[str, Any]:
        if not self._window:
            return {"ok": False, "path": ""}
        res = self._window.create_file_dialog(
            webview.OPEN_DIALOG,
            allow_multiple=False,
            file_types=("Executable (*.exe)", "All files (*.*)"),
        )
        if res and len(res) > 0:
            p = str(res[0])
            return {"ok": True, "path": p, "name": Path(p).name}
        return {"ok": False, "path": ""}


def main() -> None:
    DATA.mkdir(parents=True, exist_ok=True)
    SHOW_FLAG.unlink(missing_ok=True)
    QUIT_FLAG.unlink(missing_ok=True)

    api = GuiApi()
    win = webview.create_window(
        "Ga4iVPN ♂ Dungeon Arcade",
        url=str(WEB_DIR / "index.html"),
        js_api=api,
        frameless=True,
        easy_drag=False,
        shadow=False,
        width=980,
        height=720,
        min_size=(760, 560),
        background_color="#373a40",
    )
    api.set_window(win)

    state = {"hidden": False, "quitting": False, "tray_proc": None}

    def spawn_tray() -> None:
        p = state["tray_proc"]
        if p and p.poll() is None:
            (DATA / f"retire-tray-{p.pid}.flag").unlink(missing_ok=True)
            return
        state["tray_proc"] = subprocess.Popen(
            [_pythonw(), str(ROOT / "tray.py")],
            cwd=str(ROOT),
            creationflags=CREATION_NO_WINDOW,
        )

    def retire_tray() -> None:
        proc = state["tray_proc"]
        if proc and proc.poll() is None:
            (DATA / f"retire-tray-{proc.pid}.flag").touch()

    def hide_to_tray() -> None:
        if state["quitting"] or state["hidden"]:
            return
        state["hidden"] = True
        win.hide()
        spawn_tray()

    def on_closing() -> bool:
        if state["quitting"]:
            return True
        hide_to_tray()
        return False

    def on_minimized() -> None:
        hide_to_tray()

    win.events.closing += on_closing
    win.events.minimized += on_minimized

    def flag_watcher() -> None:
        while not state["quitting"]:
            if QUIT_FLAG.exists():
                QUIT_FLAG.unlink(missing_ok=True)
                state["quitting"] = True
                retire_tray()
                win.destroy()
                break
            if SHOW_FLAG.exists():
                SHOW_FLAG.unlink(missing_ok=True)
                state["hidden"] = False
                try:
                    win.show()
                    win.restore()
                    retire_tray()
                except Exception:
                    pass
            time.sleep(0.3)

    threading.Thread(target=flag_watcher, daemon=True).start()
    icon_path = WEB_DIR / "icon.ico"
    webview.start(debug=False, icon=str(icon_path) if icon_path.exists() else None)


if __name__ == "__main__":
    main()
