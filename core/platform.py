"""Operating-system integration for the network services."""
import ctypes
import ipaddress
import json
import os
import re
import socket
import struct
import subprocess
import time
from pathlib import Path

from .store import DEPS_DIR

IGNORE_IFACE_RE = re.compile(
    r"loopback|sing-?box|ga4ivpn|wintun|tailscale|radmin|zerotier|hamachi|vethernet|wsl|docker|(?<![a-z])u?(tun|tap)(?![a-z])",
    re.I,
)

CREATION_NO_WINDOW = 0x08000000 if os.name == "nt" else 0
CREATE_NEW_PROCESS_GROUP = 0x00000200 if os.name == "nt" else 0
_JOB_HANDLE = None


def _game_label(exe: str, pid: int) -> str:
    # Both Steam editions may use PathOfExileSteam.exe. Only trust a known
    # window title if its owner matches this process. Never log arbitrary titles.
    if not exe.casefold().startswith("pathofexile"):
        return exe
    from ctypes import wintypes as wt
    try:
        user = ctypes.WinDLL("user32", use_last_error=True)
        user.FindWindowW.argtypes = [wt.LPCWSTR, wt.LPCWSTR]
        user.FindWindowW.restype = wt.HWND
        user.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
        for title in ("Path of Exile 2", "Path of Exile"):
            hwnd = user.FindWindowW(None, title)
            owner = wt.DWORD()
            if hwnd and user.GetWindowThreadProcessId(hwnd, ctypes.byref(owner)) and owner.value == pid:
                return f"{title} ({exe})"
    except OSError:
        pass
    return exe


def running_game(names: list[str], *, display: bool = False) -> str | None:
    """Match Windows process basenames without opening handles to individual games."""
    if os.name != "nt" or not names:
        return None
    from ctypes import wintypes as wt

    class Entry(ctypes.Structure):
        _fields_ = [
            ("size", wt.DWORD), ("usage", wt.DWORD), ("pid", wt.DWORD),
            ("heap", ctypes.c_size_t), ("module", wt.DWORD), ("threads", wt.DWORD),
            ("parent", wt.DWORD), ("priority", wt.LONG), ("flags", wt.DWORD),
            ("exe", wt.WCHAR * 260),
        ]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateToolhelp32Snapshot.argtypes = [wt.DWORD, wt.DWORD]
    kernel.CreateToolhelp32Snapshot.restype = wt.HANDLE
    kernel.CloseHandle.argtypes = [wt.HANDLE]
    first, following = kernel.Process32FirstW, kernel.Process32NextW
    first.argtypes = following.argtypes = [wt.HANDLE, ctypes.POINTER(Entry)]
    wanted = {name.casefold() for name in names}
    snapshot = kernel.CreateToolhelp32Snapshot(2, 0)  # TH32CS_SNAPPROCESS
    if snapshot == wt.HANDLE(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        entry = Entry()
        entry.size = ctypes.sizeof(entry)
        read = first
        while read(snapshot, ctypes.byref(entry)):
            if entry.exe.casefold() in wanted:
                return _game_label(entry.exe, entry.pid) if display else entry.exe
            read = following
        error = ctypes.get_last_error()
        if error != 18:  # ERROR_NO_MORE_FILES
            raise ctypes.WinError(error)
        return None
    finally:
        kernel.CloseHandle(snapshot)


def is_admin() -> bool:
    if os.name != "nt":
        return True
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def query_unbiased_time_sec() -> float:
    """Return monotonic time in seconds excluding Windows sleep/hibernation."""
    if os.name == "nt":
        try:
            ticks = ctypes.c_uint64(0)
            if ctypes.windll.kernel32.QueryUnbiasedInterruptTime(ctypes.byref(ticks)):
                return ticks.value / 10_000_000.0
        except Exception:
            pass
    return time.monotonic()


def _get_kill_on_close_job():
    """Create a process-lifetime Windows Job Object that kills child cores if this process exits."""
    global _JOB_HANDLE
    if os.name != "nt":
        return None
    if _JOB_HANDLE:
        return _JOB_HANDLE
    try:
        from ctypes import wintypes as wt

        class _BasicLimit(ctypes.Structure):
            _fields_ = [
                ("PerProcessUserTimeLimit", ctypes.c_int64),
                ("PerJobUserTimeLimit", ctypes.c_int64),
                ("LimitFlags", wt.DWORD),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", wt.DWORD),
                ("Affinity", ctypes.c_size_t),
                ("PriorityClass", wt.DWORD),
                ("SchedulingClass", wt.DWORD),
            ]

        class _IoCounters(ctypes.Structure):
            _fields_ = [
                ("ReadOperationCount", ctypes.c_uint64),
                ("WriteOperationCount", ctypes.c_uint64),
                ("OtherOperationCount", ctypes.c_uint64),
                ("ReadTransferCount", ctypes.c_uint64),
                ("WriteTransferCount", ctypes.c_uint64),
                ("OtherTransferCount", ctypes.c_uint64),
            ]

        class _ExtLimit(ctypes.Structure):
            _fields_ = [
                ("BasicLimitInformation", _BasicLimit),
                ("IoInfo", _IoCounters),
                ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t),
            ]

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.CreateJobObjectW.argtypes = [wt.LPVOID, wt.LPCWSTR]
        kernel.CreateJobObjectW.restype = wt.HANDLE
        kernel.SetInformationJobObject.argtypes = [wt.HANDLE, ctypes.c_int, wt.LPVOID, wt.DWORD]
        kernel.SetInformationJobObject.restype = wt.BOOL

        job = kernel.CreateJobObjectW(None, None)
        if not job:
            return None
        info = _ExtLimit()
        info.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not kernel.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info)):
            kernel.CloseHandle(job)
            return None
        _JOB_HANDLE = job
        return _JOB_HANDLE
    except Exception:
        return None


def assign_pid_to_job(pid: int) -> bool:
    """Attach a child process PID to the kill-on-close Job Object (safe no-op on mocks/non-Windows)."""
    if os.name != "nt" or not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return False
    job = _get_kill_on_close_job()
    if not job:
        return False
    try:
        from ctypes import wintypes as wt
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
        kernel.OpenProcess.restype = wt.HANDLE
        kernel.AssignProcessToJobObject.argtypes = [wt.HANDLE, wt.HANDLE]
        kernel.AssignProcessToJobObject.restype = wt.BOOL
        kernel.CloseHandle.argtypes = [wt.HANDLE]
        handle = kernel.OpenProcess(0x0100 | 0x0001, False, wt.DWORD(pid))
        if not handle:
            return False
        try:
            return bool(kernel.AssignProcessToJobObject(job, handle))
        finally:
            kernel.CloseHandle(handle)
    except Exception:
        return False


def stop_process_cleanly(proc: subprocess.Popen | None, timeout: float = 3.5) -> None:
    """Try graceful console break when available, then terminate/kill."""
    if not proc:
        return
    try:
        if proc.poll() is not None:
            return
        if os.name == "nt" and isinstance(proc.pid, int) and proc.pid > 0:
            try:
                if ctypes.windll.kernel32.GenerateConsoleCtrlEvent(1, proc.pid):
                    proc.wait(timeout=min(2.5, timeout))
                    return
            except Exception:
                pass
        proc.terminate()
        proc.wait(timeout=timeout)
    except Exception:
        try:
            proc.kill()
            proc.wait(timeout=1.5)
        except Exception:
            pass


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


_USER_SID_RE = re.compile(r"^S-1-5-21-(?:\d+-){3}\d+$")


def get_current_user_sid() -> str:
    if os.name != "nt":
        return ""
    try:
        raw = subprocess.check_output(
            ["whoami", "/user", "/fo", "csv", "/nh"],
            text=True,
            timeout=4,
            creationflags=CREATION_NO_WINDOW,
        ).strip()
        parts = [p.strip().strip('"') for p in raw.split(",")]
        if len(parts) >= 2 and parts[1].startswith("S-1-"):
            return parts[1]
    except Exception:
        pass
    return ""


def harden_data_dir(path: Path) -> bool:
    """Restrict Windows data/ ACL to SYSTEM, Administrators, and current/launching user."""
    if os.name != "nt" or not path.exists():
        return True
    try:
        sid = get_current_user_sid()
        if not sid:
            return False
        grants = [
            "*S-1-5-18:(OI)(CI)F",
            "*S-1-5-32-544:(OI)(CI)F",
            f"*{sid}:(OI)(CI)F",
        ]
        extra_sid = os.environ.get("GA4I_USER_SID", "").strip()
        if extra_sid and extra_sid != sid and _USER_SID_RE.match(extra_sid):
            grants.append(f"*{extra_sid}:(OI)(CI)F")
        proc = subprocess.run(
            ["icacls", str(path), "/inheritance:r", "/grant:r", *grants],
            capture_output=True,
            timeout=6,
            creationflags=CREATION_NO_WINDOW,
        )
        return proc.returncode == 0
    except Exception:
        return False


def _detect_interface_winapi() -> dict[str, str] | None:
    """Fast, Unicode-safe physical IPv4 interface detection via iphlpapi.dll (zero subprocesses)."""
    from ctypes import wintypes as wt

    class _MibIpForwardRow(ctypes.Structure):
        _fields_ = [
            ("dwForwardDest", wt.DWORD),
            ("dwForwardMask", wt.DWORD),
            ("dwForwardPolicy", wt.DWORD),
            ("dwForwardNextHop", wt.DWORD),
            ("dwForwardIfIndex", wt.DWORD),
            ("dwForwardType", wt.DWORD),
            ("dwForwardProto", wt.DWORD),
            ("dwForwardAge", wt.DWORD),
            ("dwForwardNextHopAS", wt.DWORD),
            ("dwForwardMetric1", wt.DWORD),
            ("dwForwardMetric2", wt.DWORD),
            ("dwForwardMetric3", wt.DWORD),
            ("dwForwardMetric4", wt.DWORD),
            ("dwForwardMetric5", wt.DWORD),
        ]

    class _MibIpAddrRow(ctypes.Structure):
        _fields_ = [
            ("dwAddr", wt.DWORD),
            ("dwIndex", wt.DWORD),
            ("dwMask", wt.DWORD),
            ("dwBCastAddr", wt.DWORD),
            ("dwReasmSize", wt.DWORD),
            ("unused1", wt.WORD),
            ("wType", wt.WORD),
        ]

    iphlp = ctypes.WinDLL("iphlpapi", use_last_error=True)
    iphlp.GetIpForwardTable.argtypes = [wt.LPVOID, ctypes.POINTER(wt.ULONG), wt.BOOL]
    iphlp.GetIpForwardTable.restype = wt.DWORD
    iphlp.GetIpAddrTable.argtypes = [wt.LPVOID, ctypes.POINTER(wt.ULONG), wt.BOOL]
    iphlp.GetIpAddrTable.restype = wt.DWORD
    iphlp.ConvertInterfaceIndexToLuid.argtypes = [wt.ULONG, ctypes.POINTER(ctypes.c_uint64)]
    iphlp.ConvertInterfaceIndexToLuid.restype = wt.DWORD
    iphlp.ConvertInterfaceLuidToAlias.argtypes = [ctypes.POINTER(ctypes.c_uint64), wt.LPWSTR, ctypes.c_size_t]
    iphlp.ConvertInterfaceLuidToAlias.restype = wt.DWORD

    # 1. Read IPv4 addresses by InterfaceIndex
    addr_size = wt.ULONG(0)
    rc = iphlp.GetIpAddrTable(None, ctypes.byref(addr_size), False)
    if rc not in (0, 122) or addr_size.value < 4:  # 122 = ERROR_INSUFFICIENT_BUFFER
        return None
    addr_buf = ctypes.create_string_buffer(addr_size.value)
    if iphlp.GetIpAddrTable(addr_buf, ctypes.byref(addr_size), False) != 0:
        return None
    num_addrs = struct.unpack_from("<I", addr_buf, 0)[0]
    row_addr_sz = ctypes.sizeof(_MibIpAddrRow)
    ip_by_idx: dict[int, str] = {}
    for i in range(num_addrs):
        off = 4 + i * row_addr_sz
        if off + row_addr_sz > addr_size.value:
            break
        row = _MibIpAddrRow.from_buffer_copy(addr_buf, off)
        ip = socket.inet_ntoa(struct.pack("<I", row.dwAddr))
        if ip.startswith(("127.", "0.", "169.254.")):
            continue
        ip_by_idx.setdefault(int(row.dwIndex), ip)

    # 2. Read IPv4 default routes (0.0.0.0/0) sorted by metric
    fwd_size = wt.ULONG(0)
    rc = iphlp.GetIpForwardTable(None, ctypes.byref(fwd_size), True)
    if rc not in (0, 122) or fwd_size.value < 4:
        return None
    fwd_buf = ctypes.create_string_buffer(fwd_size.value)
    if iphlp.GetIpForwardTable(fwd_buf, ctypes.byref(fwd_size), True) != 0:
        return None
    num_fwd = struct.unpack_from("<I", fwd_buf, 0)[0]
    row_fwd_sz = ctypes.sizeof(_MibIpForwardRow)
    candidates: list[tuple[int, int, str]] = []
    for i in range(num_fwd):
        off = 4 + i * row_fwd_sz
        if off + row_fwd_sz > fwd_size.value:
            break
        row = _MibIpForwardRow.from_buffer_copy(fwd_buf, off)
        if row.dwForwardDest == 0 and row.dwForwardMask == 0:
            gw = socket.inet_ntoa(struct.pack("<I", row.dwForwardNextHop))
            candidates.append((int(row.dwForwardMetric1), int(row.dwForwardIfIndex), gw))
    candidates.sort(key=lambda item: item[0])

    # 3. Resolve exact Unicode interface alias and skip virtual/TUN adapters
    for _, idx, gw in candidates:
        ip = ip_by_idx.get(idx)
        if not ip:
            continue
        luid = ctypes.c_uint64(0)
        if iphlp.ConvertInterfaceIndexToLuid(wt.ULONG(idx), ctypes.byref(luid)) != 0:
            continue
        alias_buf = ctypes.create_unicode_buffer(257)
        if iphlp.ConvertInterfaceLuidToAlias(ctypes.byref(luid), alias_buf, 257) != 0:
            continue
        alias = alias_buf.value
        if alias and not IGNORE_IFACE_RE.search(alias):
            return {"alias": alias, "ip": ip, "gateway": gw}
    return {"alias": "", "ip": "", "gateway": ""}


def detect_interface() -> dict[str, str]:
    """Detect real physical IPv4 interface alias & IP to bypass any active TUN."""
    fallback = {"alias": "", "ip": "", "gateway": ""}
    if os.name != "nt":
        return fallback
    try:
        res = _detect_interface_winapi()
        if res is not None:
            return res
    except Exception:
        pass
    # UTF-8 PowerShell fallback only if iphlpapi call unexpectedly fails.
    ps = r"""
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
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
            encoding="utf-8",
            errors="replace",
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


_TEREDO_NET = ipaddress.IPv6Network("2001::/32")
_SIXTOFOUR_NET = ipaddress.IPv6Network("2002::/16")


def has_public_ipv6() -> bool:
    """Return True if a non-virtual physical interface has a global IPv6 address and ::/0 route."""
    if os.name != "nt":
        return True
    ps = (
        "[Console]::OutputEncoding=[System.Text.Encoding]::UTF8;"
        "$r=Get-NetRoute -AddressFamily IPv6 -DestinationPrefix '::/0' -ErrorAction SilentlyContinue;"
        "$idx=@($r|%{$_.InterfaceIndex});"
        "if(!$idx.Count){exit};"
        "@(Get-NetIPAddress -AddressFamily IPv6 -AddressState Preferred -ErrorAction SilentlyContinue"
        "|?{$_.InterfaceIndex -in $idx}|%{@{alias=$_.InterfaceAlias;ip=$_.IPAddress}})|ConvertTo-Json -Compress"
    )
    try:
        raw = subprocess.check_output(
            [str(Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"),
             "-NoProfile", "-NonInteractive", "-Command", ps],
            encoding="utf-8",
            errors="replace",
            timeout=6,
            creationflags=CREATION_NO_WINDOW,
        ).strip()
        if not raw:
            return False
        data = json.loads(raw)
        if isinstance(data, dict):
            data = [data]
        for row in data:
            alias = str(row.get("alias", ""))
            if not alias or IGNORE_IFACE_RE.search(alias) or "teredo" in alias.lower() or "isatap" in alias.lower() or "6to4" in alias.lower():
                continue
            ip_str = str(row.get("ip", "")).split("%", 1)[0].strip()
            try:
                addr = ipaddress.IPv6Address(ip_str)
            except ValueError:
                continue
            if addr.is_global and addr not in _TEREDO_NET and addr not in _SIXTOFOUR_NET:
                return True
    except Exception:
        pass
    return False


_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
_RUN_NAME = "Ga4iVPN"
_TASK_NAME = "Ga4iVPN-Services"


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


def set_autostart(enabled: bool, command: str, *, service_command: str | None = None) -> bool:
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
    except OSError:
        return False

    # Best-effort elevated ONLOGON task for daemon so Windows login needs zero UAC prompts.
    try:
        if enabled and service_command and is_admin():
            subprocess.run(
                ["schtasks", "/Create", "/F", "/TN", _TASK_NAME, "/SC", "ONLOGON", "/RL", "HIGHEST", "/TR", service_command],
                capture_output=True,
                timeout=8,
                creationflags=CREATION_NO_WINDOW,
            )
        elif not enabled:
            subprocess.run(
                ["schtasks", "/Delete", "/F", "/TN", _TASK_NAME],
                capture_output=True,
                timeout=6,
                creationflags=CREATION_NO_WINDOW,
            )
    except Exception:
        pass
    return True


def open_in_explorer(path: Path) -> bool:
    """Open Windows Explorer selecting the given file or folder."""
    if os.name != "nt":
        return False
    try:
        resolved = path.resolve()
        arg = f"/select,{resolved}" if resolved.is_file() else str(resolved)
        subprocess.Popen(["explorer.exe", arg])
        return True
    except Exception:
        return False
