"""Start local services and verify that the desktop window appears."""
import ctypes
from ctypes import wintypes as wt
import logging
import json
from pathlib import Path
import subprocess
import sys
import time
from tempfile import NamedTemporaryFile
import urllib.request

ROOT = Path(__file__).resolve().parent
LOGS = ROOT / "data" / "logs"
http = urllib.request.build_opener(urllib.request.ProxyHandler({}))
ui = ctypes.WinDLL("user32")
title = "Ga4iVPN ♂ Dungeon Arcade"
enum_proc = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)


def find_gui(pid=None, visible=False):
    """Explorer and WebView2 can expose proxy windows with identical titles."""
    matches = []

    @enum_proc
    def visit(handle, _):
        hwnd = wt.HWND(handle)
        buf = ctypes.create_unicode_buffer(256)
        ui.GetWindowTextW(hwnd, buf, len(buf))
        if buf.value != title:
            return True
        ui.GetClassNameW(hwnd, buf, len(buf))
        if buf.value != "Zed::Window" and not buf.value.startswith("WindowsForms10.Window."):
            return True
        owner = wt.DWORD()
        ui.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if pid and owner.value != pid:
            return True
        if visible and (not ui.IsWindowVisible(hwnd) or ui.IsIconic(hwnd) or ui.IsHungAppWindow(hwnd)):
            return True
        matches.append((handle, owner.value))
        return False

    ui.EnumWindows(visit, 0)
    return matches[0] if matches else None


def launch(name, ready):
    log = LOGS / (name + "-startup.log")
    with log.open("ab") as out:
        proc = subprocess.Popen(
            [sys.executable, "-u", str(ROOT / (name + ".py"))],
            cwd=ROOT, stdin=subprocess.DEVNULL, stdout=out, stderr=out,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
    for _ in range(100):
        if ready(proc.pid):
            return
        if proc.poll() is not None:
            break
        time.sleep(.15)
    raise RuntimeError(f"Не удалось запустить {name}. Журнал: {log}")


def health(port):
    try:
        with http.open(f"http://127.0.0.1:{port}/health", timeout=4 if port == 17778 else 2) as response:
            return json.load(response).get("ok")
    except (OSError, ValueError):
        return False


def start_services():
    if not ctypes.windll.shell32.IsUserAnAdmin():
        raise PermissionError("Для запуска службы VPN нужны права администратора.")
    if not health(17778):
        launch("probe_service", lambda pid: health(17778))
    if health(17777):
        import app
        boot = app.GuiApi().get_bootstrap()
        if boot.get("ok") and boot.get("is_admin") is False and boot["status"].get("connected") is False:
            if app._call("POST", "/api/shutdown", timeout=3).get("ok"):
                for _ in range(40):
                    time.sleep(.15)
                    if not health(17777):
                        break
    if not health(17777):
        launch("daemon", lambda pid: health(17777))

    if not health(17777):
        raise RuntimeError("Служба VPN не отвечает.")


def request_services():
    # Probe microservice never creates TUN, so keep it at user integrity level.
    if not health(17778):
        launch("probe_service", lambda pid: health(17778))
    if ctypes.windll.shell32.IsUserAnAdmin():
        start_services()
        return True
    # An existing elevated daemon already has the required TUN rights.
    if health(17777) and health(17778):
        import app
        status = app.GuiApi().get_status()
        if status.get("ok") and status.get("status", {}).get("is_admin"):
            logging.info("Reusing elevated daemon")
            return True
    logging.info("Requesting elevation")
    # Elevate the service launcher only. Keep WebView and imported links at user level.
    import os
    env = dict(os.environ, GA4I_PY=sys.executable, GA4I_ROOT=str(ROOT),
               GA4I_ARGS=subprocess.list2cmdline([str(ROOT / "launcher.py"), "--services"]))
    script = """
    $ErrorActionPreference = 'Stop'
    try {
        $p = Start-Process -FilePath $env:GA4I_PY -WorkingDirectory $env:GA4I_ROOT -ArgumentList $env:GA4I_ARGS -WindowStyle Hidden -Verb RunAs -PassThru
        $p.WaitForExit()
        exit $p.ExitCode
    } catch {
        $e = $_.Exception
        while ($e) {
            if ($e.NativeErrorCode -eq 1223) { exit 1223 }
            $e = $e.InnerException
        }
        throw
    }
    """
    ps = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    result = subprocess.run([str(ps), "-NoProfile", "-NonInteractive", "-Command", script],
                            env=env, creationflags=subprocess.CREATE_NO_WINDOW)
    if result.returncode == 1223:
        return False
    if result.returncode:
        raise RuntimeError("Не удалось запустить службы с правами администратора. Проверьте запрос Windows и журналы в data/logs.")
    return True


SKATHI_EXE = ROOT / "skathi" / "dist" / "release" / "Ga4iVPN.exe"


def prepare_skathi(data: Path, client_dir: Path) -> None:
    """Expose only the GUI files to Skathi, independent of the install path."""
    client_dir.mkdir(parents=True, exist_ok=True)
    prefs = client_dir / "arcade.json"
    legacy = data / "arcade.json"
    if legacy.exists() and not prefs.exists():
        prefs.write_bytes(legacy.read_bytes())
    token = (data / "api_token.txt").read_text(encoding="utf-8").strip()
    if not token:
        raise RuntimeError("Пустой токен API")
    with NamedTemporaryFile(dir=client_dir, delete=False) as tmp:
        tmp.write(token.encode("utf-8"))
    Path(tmp.name).replace(client_dir / "api_token.txt")


def show_gui():
    existing = find_gui()
    if existing:
        handle, pid = existing
        logging.info("Restoring PID %s", pid)
        (ROOT / "data" / "show_gui.flag").write_text("1")
        ui.ShowWindowAsync(wt.HWND(handle), 9)
        ui.ShowWindowAsync(wt.HWND(handle), 5)
    elif SKATHI_EXE.exists():
        prepare_skathi(ROOT / "data", Path.home() / ".ga4ivpn")
        logging.info("Starting Skathi client: %s", SKATHI_EXE)
        proc = subprocess.Popen([str(SKATHI_EXE)], cwd=SKATHI_EXE.parent)
        pid = proc.pid
        handle = None
        for _ in range(100):
            found = find_gui(pid, visible=True)
            if found:
                handle, pid = found
                break
            if proc.poll() is not None:
                break
            time.sleep(.15)
        if not handle:
            raise RuntimeError("Окно Skathi Ga4iVPN не открылось.")
    else:
        logging.info("Starting legacy pywebview client")
        launch("app", lambda pid: find_gui(pid, visible=True))
        existing = find_gui(visible=True)
        if not existing:
            raise RuntimeError("Окно приложения закрылось при запуске.")
        handle, pid = existing
    for _ in range(50):
        time.sleep(.1)
        if find_gui(pid, visible=True):
            ui.SetForegroundWindow(wt.HWND(handle))
            logging.info("Confirmed visible GUI PID %s HWND %s", pid, handle)
            return
    raise RuntimeError("Окно Ga4iVPN не отвечает. Подробности в data/logs/launcher.log.")


if __name__ == "__main__":
    LOGS.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(filename=LOGS / "launcher.log", encoding="utf-8", level=logging.INFO,
                        format="%(asctime)s %(process)d %(message)s")
    try:
        if sys.argv[1:] == ["--services"]:
            start_services()
        elif request_services():
            show_gui()
    except Exception as exc:
        logging.exception("Launch failed")
        ui.MessageBoxW(None, str(exc), "Ga4iVPN", 16)
        raise

