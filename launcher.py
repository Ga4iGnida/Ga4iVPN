"""Start local services and verify that the desktop window appears."""
import ctypes
from ctypes import wintypes as wt
import logging
import json
from pathlib import Path
import subprocess
import sys
import time
import os
import urllib.request

# Apply --data-dir / --user-sid BEFORE importing core.store so elevated UAC child shares the user's DATA_DIR.
if "--data-dir" in sys.argv:
    _idx = sys.argv.index("--data-dir")
    if _idx + 1 < len(sys.argv) and sys.argv[_idx + 1].strip():
        os.environ["GA4I_DATA_DIR"] = sys.argv[_idx + 1].strip()
if "--user-sid" in sys.argv:
    _idx = sys.argv.index("--user-sid")
    if _idx + 1 < len(sys.argv) and sys.argv[_idx + 1].strip():
        os.environ["GA4I_USER_SID"] = sys.argv[_idx + 1].strip()

from core.platform import get_current_user_sid, harden_data_dir
from core.rpc import DAEMON_URL, api_request, get_or_create_token
from core.store import DATA_DIR, rotate_log

ROOT = Path(__file__).resolve().parent
LOGS = DATA_DIR / "logs"
http = urllib.request.build_opener(urllib.request.ProxyHandler({}))
ui = ctypes.WinDLL("user32")
title = "Ga4iVPN ♂ Dungeon Arcade"
enum_proc = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)


def find_gui(pid=None, visible=False):
    """Only restore the actual desktop window."""
    matches = []

    @enum_proc
    def visit(handle, _):
        hwnd = wt.HWND(handle)
        buf = ctypes.create_unicode_buffer(256)
        ui.GetWindowTextW(hwnd, buf, len(buf))
        if buf.value != title:
            return True
        ui.GetClassNameW(hwnd, buf, len(buf))
        if buf.value != "Zed::Window" and not pid:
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
    rotate_log(log, max_bytes=512_000, backups=1)
    env = dict(os.environ, GA4I_DATA_DIR=str(DATA_DIR))
    with log.open("ab") as out:
        proc = subprocess.Popen(
            [sys.executable, "-u", str(ROOT / (name + ".py"))],
            cwd=ROOT, stdin=subprocess.DEVNULL, stdout=out, stderr=out,
            env=env,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
    for _ in range(100):
        if ready(proc.pid):
            return proc
        if proc.poll() is not None:
            break
        time.sleep(.15)
    if proc.poll() is None:
        proc.terminate()
    raise RuntimeError(f"Не удалось запустить {name}. Журнал: {log}")


def health(port, service=None):
    try:
        with http.open(f"http://127.0.0.1:{port}/health", timeout=4 if port == 17778 else 2) as response:
            data = json.load(response)
            return bool(data.get("ok")) and (service is None or data.get("service") == service)
    except (OSError, ValueError):
        return False


def start_services():
    if not ctypes.windll.shell32.IsUserAnAdmin():
        raise PermissionError("Для запуска службы VPN нужны права администратора.")
    if not health(17778, "ga4ivpn-probe"):
        launch("probe_service", lambda pid: health(17778, "ga4ivpn-probe"))
    if health(17777, "ga4ivpn-daemon"):
        boot = api_request(DAEMON_URL, "GET", "/api/bootstrap", timeout=4)
        if not boot.get("ok"):
            err = str(boot.get("error") or "")
            if err == "unauthorized":
                raise RuntimeError("Демон занят другой копией Ga4iVPN. Закройте её через трей («Выход») и повторите запуск.")
            raise RuntimeError(f"Запущенная служба VPN вернула ошибку ({err or 'нет ответа'}). Завершите её и повторите запуск.")
        if boot.get("is_admin") is False and (boot.get("status") or {}).get("connected") is False:
            if api_request(DAEMON_URL, "POST", "/api/shutdown", timeout=3).get("ok"):
                for _ in range(40):
                    time.sleep(.15)
                    if not health(17777, "ga4ivpn-daemon"):
                        break
    if not health(17777, "ga4ivpn-daemon"):
        launch("daemon", lambda pid: health(17777, "ga4ivpn-daemon"))

    if not health(17777, "ga4ivpn-daemon"):
        raise RuntimeError("Служба VPN не отвечает.")


def request_services(*, wait_for_autostart_daemon: bool = False):
    # Probe microservice never creates TUN, so keep it at user integrity level.
    started_probe = None
    if not health(17778, "ga4ivpn-probe"):
        started_probe = launch("probe_service", lambda pid: health(17778, "ga4ivpn-probe"))
    if ctypes.windll.shell32.IsUserAnAdmin():
        start_services()
        return True
    # When started via Windows autostart (--minimized), give the ONLOGON elevated task a few seconds
    # to bring up daemon.py so the user gets zero UAC prompts on login.
    if wait_for_autostart_daemon and not health(17777, "ga4ivpn-daemon"):
        for _ in range(30):
            if health(17777, "ga4ivpn-daemon"):
                break
            time.sleep(0.2)
    # An existing elevated daemon already has the required TUN rights.
    if health(17777, "ga4ivpn-daemon") and health(17778, "ga4ivpn-probe"):
        status = api_request(DAEMON_URL, "GET", "/api/status", timeout=4)
        if status.get("ok") and status.get("status", {}).get("is_admin"):
            logging.info("Reusing elevated daemon")
            return True
    logging.info("Requesting elevation")
    # Elevate the service launcher only. Keep the client and imported links at user level.
    class ExecuteInfo(ctypes.Structure):
        _fields_ = [
            ("cbSize", wt.DWORD), ("fMask", wt.ULONG), ("hwnd", wt.HWND),
            ("lpVerb", wt.LPCWSTR), ("lpFile", wt.LPCWSTR), ("lpParameters", wt.LPCWSTR),
            ("lpDirectory", wt.LPCWSTR), ("nShow", ctypes.c_int), ("hInstApp", wt.HINSTANCE),
            ("lpIDList", wt.LPVOID), ("lpClass", wt.LPCWSTR), ("hkeyClass", wt.HKEY),
            ("dwHotKey", wt.DWORD), ("hIcon", wt.HANDLE), ("hProcess", wt.HANDLE),
        ]

    elevated_args = [str(ROOT / "launcher.py"), "--services", "--data-dir", str(DATA_DIR)]
    user_sid = get_current_user_sid()
    if user_sid:
        elevated_args.extend(["--user-sid", user_sid])
    info = ExecuteInfo(cbSize=ctypes.sizeof(ExecuteInfo), fMask=0x40, lpVerb="runas",
                       lpFile=sys.executable, lpDirectory=str(ROOT), nShow=0,
                       lpParameters=subprocess.list2cmdline(elevated_args))
    shell = ctypes.WinDLL("shell32", use_last_error=True)
    def cleanup_probe():
        if started_probe and started_probe.poll() is None:
            try:
                started_probe.terminate()
                started_probe.wait(timeout=3)
            except Exception:
                started_probe.kill()

    if not shell.ShellExecuteExW(ctypes.byref(info)):
        error = ctypes.get_last_error()
        cleanup_probe()
        if error == 1223:
            return False
        raise ctypes.WinError(error)
    process = wt.HANDLE(info.hProcess)
    try:
        kernel = ctypes.windll.kernel32
        if kernel.WaitForSingleObject(process, 120000) != 0:
            cleanup_probe()
            raise RuntimeError("Службы не запустились за 120 секунд.")
        code = wt.DWORD()
        if not kernel.GetExitCodeProcess(process, ctypes.byref(code)) or code.value:
            cleanup_probe()
            raise RuntimeError("Ошибка запуска служб. Проверьте data/logs/launcher.log.")
    finally:
        ctypes.windll.kernel32.CloseHandle(process)
    return True


SKATHI_EXE = ROOT / "skathi" / "dist" / "release" / "Ga4iVPN.exe"


def gui_environment(data: Path, *, minimized: bool = False):
    token = (data / "api_token.txt").read_text(encoding="utf-8").strip()
    if not token:
        raise RuntimeError("Пустой токен API")
    env = dict(os.environ, GA4I_TOKEN=token)
    if minimized:
        env["GA4I_MINIMIZED"] = "1"
    return env


def show_gui(minimized: bool = False):
    existing = find_gui()
    if existing:
        if minimized:
            return
        handle, pid = existing
        logging.info("Restoring PID %s", pid)
        ui.ShowWindowAsync(wt.HWND(handle), 9)
        ui.ShowWindowAsync(wt.HWND(handle), 5)
    elif SKATHI_EXE.exists():
        logging.info("Starting Skathi client: %s (minimized=%s)", SKATHI_EXE, minimized)
        proc = subprocess.Popen([str(SKATHI_EXE)], cwd=SKATHI_EXE.parent, env=gui_environment(DATA_DIR, minimized=minimized))
        if minimized:
            return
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
            if proc.poll() is None:
                proc.terminate()
            raise RuntimeError("Окно Skathi Ga4iVPN не открылось.")
    else:
        raise RuntimeError("Отсутствует Ga4iVPN.exe. Распакуйте весь архив или соберите Skathi.")
    for _ in range(50):
        time.sleep(.1)
        if find_gui(pid, visible=True):
            ui.SetForegroundWindow(wt.HWND(handle))
            logging.info("Confirmed visible GUI PID %s HWND %s", pid, handle)
            return
    raise RuntimeError("Окно Ga4iVPN не отвечает. Подробности в data/logs/launcher.log.")


if __name__ == "__main__":
    LOGS.mkdir(parents=True, exist_ok=True)
    rotate_log(LOGS / "launcher.log", max_bytes=1_000_000, backups=2)
    logging.basicConfig(filename=LOGS / "launcher.log", encoding="utf-8", level=logging.INFO,
                        format="%(asctime)s %(process)d %(message)s")
    try:
        if "--services" in sys.argv[1:]:
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            start_services()
        else:
            from core.store import verify_binaries
            verify_binaries()
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            if not harden_data_dir(DATA_DIR):
                raise RuntimeError(f"Не удалось ограничить права доступа (ACL) для {DATA_DIR}.")
            get_or_create_token()
            minimized = "--minimized" in sys.argv[1:]
            if request_services(wait_for_autostart_daemon=minimized):
                show_gui(minimized=minimized)
    except Exception as exc:
        logging.exception("Launch failed")
        ui.MessageBoxW(None, str(exc), "Ga4iVPN", 16)
        raise

