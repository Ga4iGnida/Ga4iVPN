"""Start local services and verify that the desktop window appears."""
import ctypes
from ctypes import wintypes as wt
import logging
import json
from pathlib import Path
import shutil
import socket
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

if __name__ == "__main__" and Path(__file__).resolve().with_name(".git").exists():
    os.environ.setdefault("GA4I_DEV", "1")

from core.platform import get_current_user_sid, harden_data_dir
from core.rpc import DAEMON_URL, api_request, get_or_create_token
from core.store import DATA_DIR, DEV_MODE, DAEMON_PORT, PROBE_PORT, rotate_log

ROOT = Path(__file__).resolve().parent
LOGS = DATA_DIR / "logs"
http = urllib.request.build_opener(urllib.request.ProxyHandler({}))
ui = ctypes.WinDLL("user32")
title = "Ga4iVPN DEV · Proxy" if DEV_MODE else "Ga4iVPN ♂ Dungeon Arcade"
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


def _spawn_service(name):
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
    return proc, log


def _wait_service(proc, log, name, ready):
    deadline = time.monotonic() + 15.0
    while time.monotonic() < deadline:
        if ready(proc.pid):
            return proc
        if proc.poll() is not None:
            break
        time.sleep(.05)
    if proc.poll() is None:
        proc.terminate()
    raise RuntimeError(f"Не удалось запустить {name}. Журнал: {log}")


def health(port, service=None):
    # Closed loopback ports take ~2s to reject on Windows; probe TCP briefly first.
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.15):
            pass
    except OSError:
        return False
    try:
        with http.open(f"http://127.0.0.1:{port}/health", timeout=4 if port == PROBE_PORT else 2) as response:
            data = json.load(response)
            return bool(data.get("ok")) and (service is None or data.get("service") == service)
    except (OSError, ValueError):
        return False


def start_services(*, ensure_probe: bool = True):
    if not DEV_MODE and not ctypes.windll.shell32.IsUserAnAdmin():
        raise PermissionError("Для запуска службы VPN нужны права администратора.")
    if ensure_probe and not health(PROBE_PORT, "ga4ivpn-probe"):
        _wait_service(*_spawn_service("probe_service"), "probe_service", lambda pid: health(PROBE_PORT, "ga4ivpn-probe"))
    daemon_up = health(DAEMON_PORT, "ga4ivpn-daemon")
    if daemon_up:
        boot = api_request(DAEMON_URL, "GET", "/api/bootstrap", timeout=4)
        if not boot.get("ok"):
            err = str(boot.get("error") or "")
            if err == "unauthorized":
                raise RuntimeError("Демон занят другой копией Ga4iVPN. Закройте её через трей («Выход») и повторите запуск.")
            raise RuntimeError(f"Запущенная служба VPN вернула ошибку ({err or 'нет ответа'}). Завершите её и повторите запуск.")
        if not DEV_MODE and boot.get("is_admin") is False and (boot.get("status") or {}).get("connected") is False:
            if api_request(DAEMON_URL, "POST", "/api/shutdown", timeout=3).get("ok"):
                for _ in range(40):
                    time.sleep(.1)
                    if not health(DAEMON_PORT, "ga4ivpn-daemon"):
                        daemon_up = False
                        break
    if not daemon_up:
        _wait_service(*_spawn_service("daemon"), "daemon", lambda pid: health(DAEMON_PORT, "ga4ivpn-daemon"))
        daemon_up = True

    if not daemon_up:
        raise RuntimeError("Служба VPN не отвечает.")


def request_services(*, wait_for_autostart_daemon: bool = False):
    # Probe microservice never creates TUN; boot it concurrently with daemon startup.
    probe_up = health(PROBE_PORT, "ga4ivpn-probe")
    started_probe = _spawn_service("probe_service") if not probe_up else None

    def cleanup_probe():
        if started_probe and started_probe[0].poll() is None:
            try:
                started_probe[0].terminate()
                started_probe[0].wait(timeout=3)
            except Exception:
                started_probe[0].kill()

    def finish_probe():
        if started_probe:
            _wait_service(*started_probe, "probe_service", lambda pid: health(PROBE_PORT, "ga4ivpn-probe"))

    if DEV_MODE or ctypes.windll.shell32.IsUserAnAdmin():
        try:
            start_services(ensure_probe=False)
            finish_probe()
        except Exception:
            cleanup_probe()
            raise
        return True
    daemon_up = health(DAEMON_PORT, "ga4ivpn-daemon")
    # When started via Windows autostart (--minimized), give the ONLOGON elevated task a few seconds
    # to bring up daemon.py so the user gets zero UAC prompts on login.
    if wait_for_autostart_daemon and not daemon_up:
        for _ in range(30):
            daemon_up = health(DAEMON_PORT, "ga4ivpn-daemon")
            if daemon_up:
                break
            time.sleep(0.2)
    # An existing elevated daemon already has the required TUN rights.
    if daemon_up:
        status = api_request(DAEMON_URL, "GET", "/api/status", timeout=4)
        if status.get("error") == "unauthorized":
            cleanup_probe()
            raise RuntimeError("Уже работает другая копия Ga4iVPN. Откройте её через значок в трее.")
        if status.get("ok") and status.get("status", {}).get("is_admin"):
            finish_probe()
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

    elevated_args = [str(ROOT / "launcher.py"), "--services", "--no-probe", "--data-dir", str(DATA_DIR)]
    if "--post-update" in sys.argv:
        elevated_args.append("--quiet-errors")
    user_sid = get_current_user_sid()
    if user_sid:
        elevated_args.extend(["--user-sid", user_sid])
    info = ExecuteInfo(cbSize=ctypes.sizeof(ExecuteInfo), fMask=0x40, lpVerb="runas",
                       lpFile=sys.executable, lpDirectory=str(ROOT), nShow=0,
                       lpParameters=subprocess.list2cmdline(elevated_args))
    shell = ctypes.WinDLL("shell32", use_last_error=True)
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
    finish_probe()
    return True


SKATHI_EXE = ROOT / "skathi/dist" / ("dev/Ga4iVPN-Dev.exe" if DEV_MODE else "release/Ga4iVPN.exe")


def gui_environment(data: Path, *, minimized: bool = False):
    token = (data / "api_token.txt").read_text(encoding="utf-8").strip()
    if not token:
        raise RuntimeError("Пустой токен API")
    env = dict(os.environ, GA4I_TOKEN=token)
    env["GA4I_DEV"] = "1" if DEV_MODE else "0"
    if minimized:
        env["GA4I_MINIMIZED"] = "1"
    return env


def _watch_client(pid: int) -> None:
    try:
        api_request(DAEMON_URL, "POST", "/api/client/watch", {"pid": int(pid)}, timeout=2)
    except Exception:
        logging.warning("Could not register GUI PID %s with daemon", pid)


def show_gui(minimized: bool = False):
    existing = find_gui()
    if existing:
        handle, pid = existing
        _watch_client(pid)
        if minimized:
            return
        logging.info("Restoring PID %s", pid)
        ui.ShowWindowAsync(wt.HWND(handle), 9)
        ui.ShowWindowAsync(wt.HWND(handle), 5)
    elif SKATHI_EXE.exists():
        logging.info("Starting Skathi client: %s (minimized=%s)", SKATHI_EXE, minimized)
        proc = subprocess.Popen([str(SKATHI_EXE)], cwd=SKATHI_EXE.parent, env=gui_environment(DATA_DIR, minimized=minimized))
        _watch_client(proc.pid)
        if minimized:
            return
        pid = proc.pid
        handle = None
        deadline = time.monotonic() + 15.0
        while time.monotonic() < deadline:
            found = find_gui(pid, visible=True)
            if found:
                handle, pid = found
                ui.SetForegroundWindow(wt.HWND(handle))
                logging.info("Confirmed visible GUI PID %s HWND %s", pid, handle)
                return proc
            if proc.poll() is not None:
                break
            time.sleep(.05)
        if not handle:
            if proc.poll() is None:
                proc.terminate()
            raise RuntimeError("Окно Skathi Ga4iVPN не открылось.")
    else:
        raise RuntimeError("Отсутствует Ga4iVPN.exe. Распакуйте весь архив или соберите Skathi.")
    for _ in range(50):
        time.sleep(.05)
        if find_gui(pid, visible=True):
            ui.SetForegroundWindow(wt.HWND(handle))
            logging.info("Confirmed visible GUI PID %s HWND %s", pid, handle)
            return
    raise RuntimeError("Окно Ga4iVPN не отвечает. Подробности в data/logs/launcher.log.")


def ensure_dev_gui():
    sources = [
        *(ROOT / "skathi/src").rglob("*"),
        *(ROOT / "web").rglob("*"),
        ROOT / "skathi/sk.config.json",
        ROOT / "skathi/build-dev.mjs",
        ROOT / "skathi/sync.mjs",
        ROOT / "skathi/package.json",
    ]
    latest = max((p.stat().st_mtime for p in sources if p.is_file()), default=0)
    if SKATHI_EXE.is_file() and SKATHI_EXE.stat().st_mtime + 1 >= latest:
        return
    bun = shutil.which("bun")
    if not bun:
        raise RuntimeError("Не найден bun для сборки DEV-клиента (bun run build:dev в skathi)")
    logging.info("Rebuilding stale or missing DEV client...")
    proc = subprocess.run([bun, "run", "build:dev"], cwd=ROOT / "skathi",
                          capture_output=True, text=True, encoding="utf-8", errors="replace",
                          creationflags=subprocess.CREATE_NO_WINDOW)
    if proc.returncode != 0 or not SKATHI_EXE.is_file():
        tail = (proc.stderr or proc.stdout or "").strip()[-400:]
        raise RuntimeError(f"Ошибка сборки DEV-клиента: {tail}")


if __name__ == "__main__":
    LOGS.mkdir(parents=True, exist_ok=True)
    rotate_log(LOGS / "launcher.log", max_bytes=1_000_000, backups=2)
    logging.basicConfig(filename=LOGS / "launcher.log", encoding="utf-8", level=logging.INFO,
                        format="%(asctime)s %(process)d %(message)s")
    post_update = "--post-update" in sys.argv[1:]
    gui = None
    own_services = False
    try:
        if "--services" in sys.argv[1:]:
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            start_services(ensure_probe="--no-probe" not in sys.argv[1:])
        else:
            if DEV_MODE:
                ensure_dev_gui()
            from core.store import Store, verify_binaries
            verify_binaries()
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            if not harden_data_dir(DATA_DIR):
                raise RuntimeError(f"Не удалось ограничить права доступа (ACL) для {DATA_DIR}.")
            Store().check_profile()
            get_or_create_token()
            minimized = "--minimized" in sys.argv[1:]
            if post_update and (find_gui() or health(DAEMON_PORT)):
                raise RuntimeError("Обнаружена работающая копия Ga4iVPN")
            if request_services(wait_for_autostart_daemon=minimized):
                own_services = post_update
                gui = show_gui(minimized=minimized)
                if post_update:
                    expected = sys.argv[sys.argv.index("--post-update") + 1]
                    for _ in range(3):
                        time.sleep(.65)
                        boot = api_request(DAEMON_URL, "GET", "/api/bootstrap", timeout=4)
                        if (not gui or gui.poll() is not None or not find_gui(gui.pid, visible=True)
                                or not boot.get("ok") or boot.get("version") != expected
                                or not health(PROBE_PORT, "ga4ivpn-probe")):
                            raise RuntimeError("Проверка окна или служб после обновления не пройдена")
                    logging.info("Update health check passed: %s", expected)
            elif post_update:
                raise RuntimeError("Запуск отменён")
    except Exception as exc:
        logging.exception("Launch failed")
        if post_update:
            if own_services:
                api_request(DAEMON_URL, "POST", "/api/shutdown", {}, timeout=5)
            if gui and gui.poll() is None:
                gui.terminate()
                gui.wait(timeout=5)
            for _ in range(40):
                if not health(DAEMON_PORT) and not health(PROBE_PORT):
                    break
                time.sleep(.2)
        elif "--quiet-errors" not in sys.argv:
            ui.MessageBoxW(None, str(exc), "Ga4iVPN", 16)
        raise

