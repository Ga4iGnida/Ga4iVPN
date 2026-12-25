"""Operating-system integration for the network services."""
import ctypes
import json
import os
import re
import subprocess
from pathlib import Path

from .store import DEPS_DIR

IGNORE_IFACE_RE = re.compile(
    r"loopback|sing-?box|ga4ivpn|wintun|tailscale|radmin|zerotier|hamachi|vethernet|wsl|docker|(?<![a-z])u?(tun|tap)(?![a-z])",
    re.I,
)

CREATION_NO_WINDOW = 0x08000000 if os.name == "nt" else 0


def is_admin() -> bool:
    if os.name != "nt":
        return True
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def stop_orphan(old_pid: int) -> None:
    if os.name == "nt" and 0 < old_pid <= 0xffffffff:
        # A recorded PID may now belong to an unrelated process.
        # Check the image and act on the same handle to avoid PID reuse.
        from ctypes import wintypes as wt
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.restype = wt.HANDLE
        handle = wt.HANDLE(kernel.OpenProcess(0x1000 | 0x0001, False, wt.DWORD(old_pid)))
        if handle:
            try:
                image = ctypes.create_unicode_buffer(32768)
                size = wt.DWORD(len(image))
                if kernel.QueryFullProcessImageNameW(handle, 0, image, ctypes.byref(size)):
                    actual = Path(image.value).resolve()
                    allowed = {(DEPS_DIR / "sing-box.exe").resolve(), (DEPS_DIR / "xray.exe").resolve()}
                    if actual in allowed:
                        kernel.TerminateProcess(handle, 1)
            finally:
                kernel.CloseHandle(handle)


def harden_data_dir(path: Path) -> bool:
    """Restrict Windows data/ ACL to SYSTEM, Administrators, and current user."""
    if os.name != "nt" or not path.exists():
        return True
    try:
        raw = subprocess.check_output(
            ["whoami", "/user", "/fo", "csv", "/nh"],
            text=True,
            timeout=4,
            creationflags=CREATION_NO_WINDOW,
        ).strip()
        parts = [p.strip().strip('"') for p in raw.split(",")]
        if len(parts) < 2 or not parts[1].startswith("S-1-"):
            return False
        sid = parts[1]
        proc = subprocess.run(
            [
                "icacls",
                str(path),
                "/inheritance:r",
                "/grant:r",
                "*S-1-5-18:(OI)(CI)F",
                "*S-1-5-32-544:(OI)(CI)F",
                f"*{sid}:(OI)(CI)F",
            ],
            capture_output=True,
            timeout=6,
            creationflags=CREATION_NO_WINDOW,
        )
        return proc.returncode == 0
    except Exception:
        return False


def detect_interface() -> dict[str, str]:
    """Detect real physical IPv4 interface alias & IP to bypass any active TUN."""
    fallback = {"alias": "", "ip": "", "gateway": ""}
    if os.name != "nt":
        return fallback
    ps = r"""
$routes = Get-NetRoute -DestinationPrefix '0.0.0.0/0' -ErrorAction SilentlyContinue | Sort-Object { $_.RouteMetric + $_.InterfaceMetric }
$ips = Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue
$out = @()
foreach ($r in $routes) {
  $ip = ($ips | Where-Object { $_.InterfaceIndex -eq $r.InterfaceIndex } | Select-Object -First 1).IPAddress
  if ($ip) {
    $out += [PSCustomObject]@{ alias=$r.InterfaceAlias; ip=$ip; gateway=$r.NextHop; metric=($r.RouteMetric + $r.InterfaceMetric) }
  }
}
$out | ConvertTo-Json -Compress
"""
    try:
        raw = subprocess.check_output(
            [str(Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"),
             "-NoProfile", "-NonInteractive", "-Command", ps],
            text=True,
            timeout=6,
            creationflags=CREATION_NO_WINDOW,
        ).strip()
        if not raw:
            return fallback
        data = json.loads(raw)
        if isinstance(data, dict):
            data = [data]
        for row in data:
            alias = str(row.get("alias", ""))
            if not IGNORE_IFACE_RE.search(alias):
                return {"alias": alias, "ip": str(row.get("ip", "")), "gateway": str(row.get("gateway", ""))}
    except Exception:
        pass
    return fallback


_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
_RUN_NAME = "Ga4iVPN"


def get_autostart() -> bool:
    if os.name != "nt":
        return False
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY, 0, winreg.KEY_READ) as key:
            val, _ = winreg.QueryValueEx(key, _RUN_NAME)
            return bool(str(val).strip())
    except OSError:
        return False


def set_autostart(enabled: bool, command: str) -> bool:
    if os.name != "nt":
        return False
    import winreg
    try:
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, _RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
            if enabled:
                winreg.SetValueEx(key, _RUN_NAME, 0, winreg.REG_SZ, command)
            else:
                try:
                    winreg.DeleteValue(key, _RUN_NAME)
                except FileNotFoundError:
                    pass
        return True
    except OSError:
        return False
