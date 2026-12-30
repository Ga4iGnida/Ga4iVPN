from __future__ import annotations

import concurrent.futures
import copy
import hashlib
import json
import math
import os
import secrets
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

from .profile_defaults import CORE_FILES as CORE_FILES
from .profile_defaults import COUNTRY_PRESETS as COUNTRY_PRESETS
from .profile_defaults import DEFAULT_SERVICES as DEFAULT_SERVICES
from .profile_defaults import POE_PROCESSES as POE_PROCESSES
from .profile_defaults import SPLIT_PRESETS as SPLIT_PRESETS
from .profile_defaults import build_defaults
from .profile_defaults import default_split_tun as default_split_tun
from .profile_migration import merge_profile
from .profile_validation import normalize_split_tun, validate_settings

ROOT_DIR = Path(__file__).resolve().parent.parent
DEV_MODE = (ROOT_DIR / ".git").exists() and os.environ.get("GA4I_DEV") == "1"
DAEMON_PORT, PROBE_PORT = (18777, 18778) if DEV_MODE else (17777, 17778)
DEV_SETTINGS = dict(local_socks_port=11808, local_mixed_port=11809,
                    clash_api_listen="127.0.0.1:19091", tun_interface="ga4i-dev",
                    kill_switch=False, auto_connect=False)


def _resolve_data_dir() -> Path:
    if DEV_MODE:
        return ROOT_DIR / "data-dev"
    override = os.environ.get("GA4I_DATA_DIR", "").strip()
    if override:
        p = Path(override)
        if p.is_absolute() and not p.is_symlink() and not (hasattr(p, "is_junction") and p.is_junction()):
            return p
    if os.name == "nt":
        pf = os.environ.get("ProgramFiles")
        local = os.environ.get("LOCALAPPDATA")
        if pf and local:
            try:
                if ROOT_DIR.resolve().is_relative_to(Path(pf).resolve()):
                    return Path(local) / "Ga4iVPN" / "data"
            except OSError:
                pass
    return ROOT_DIR / "data"


DATA_DIR = _resolve_data_dir()
RUNTIME_DIR = DATA_DIR / "runtime"
LOGS_DIR = DATA_DIR / "logs"

SETTINGS_FILE = DATA_DIR / "settings.json"
NODES_FILE = DATA_DIR / "nodes.json"
SUBS_FILE = DATA_DIR / "subscriptions.json"
SPLIT_TUN_FILE = DATA_DIR / "split-tun.json"
STATE_FILE = DATA_DIR / "state.json"

DEPS_DIR = ROOT_DIR / "deps"
BINARIES = {
    "sing-box.exe": "221a7ecb4e3caa723f77976ed4e085d625f54d776d1425492aeef4a90cb814d6",
    "libcronet.dll": "605af9efeb8daeab3926f6c3f34e0f075edf31645e2952be2e2a5dca13a97fc2",
    "xray.exe": "ae822a90c80378365c4656b6606b3f226d36aa7cd4c1255c37fb8f031fcab3eb",
    "wintun.dll": "e5da8447dc2c320edc0fc52fa01885c103de8c118481f683643cacc3220dafce",
    "geoip.dat": "0e5380f9386523be10408024796895cf020c723f5983beb16776ea6db697ed6a",
    "geosite.dat": "4abb2103fb786456108124e82271ea99ca6f9dd109937f33e7181da614f295ba",
}


def _verify_one_binary(name: str, digest: str) -> None:
    path = DEPS_DIR / name
    if path.is_symlink() or (hasattr(path, "is_junction") and path.is_junction()) or not path.is_file():
        raise RuntimeError(f"Файл не найден или является ссылкой: {path}")
    with path.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != digest:
            raise RuntimeError(f"Контрольная сумма {name} не совпадает. Распакуйте официальный архив заново.")


def verify_binaries() -> None:
    if DEPS_DIR.is_symlink() or (hasattr(DEPS_DIR, "is_junction") and DEPS_DIR.is_junction()):
        raise RuntimeError(f"Каталог зависимостей является ссылкой: {DEPS_DIR}")
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as ex:
        futs = [ex.submit(_verify_one_binary, name, digest) for name, digest in BINARIES.items()]
        for fut in futs:
            fut.result()


def default_settings() -> dict[str, Any]:
    return build_defaults(DEPS_DIR, DEV_SETTINGS if DEV_MODE else {})


def _validate_settings_patch(cur: dict, data: dict) -> dict:
    return validate_settings(cur, data, default_settings, DEV_SETTINGS if DEV_MODE else {})


def ensure_dirs() -> None:
    for d in (DATA_DIR, RUNTIME_DIR, LOGS_DIR):
        d.mkdir(parents=True, exist_ok=True)


def rotate_log(path: Path, max_bytes: int = 1_000_000, backups: int = 2) -> None:
    try:
        if not path.exists() or path.stat().st_size < max_bytes:
            return
        for i in range(backups, 0, -1):
            src = path if i == 1 else path.with_name(f"{path.name}.{i - 1}")
            dst = path.with_name(f"{path.name}.{i}")
            if src.exists():
                os.replace(src, dst)
    except OSError:
        return


_STORE_LOCK = threading.RLock()
_JSON_CACHE: dict[Path, tuple[int, int, int, Any]] = {}


class ProfileError(ValueError):
    """Do not replace an unreadable user profile with an empty default."""

    def __init__(self, path: Path, reason: str = ""):
        detail = f" {reason}." if reason else ""
        super().__init__(f"Проверьте файл {path}.{detail} Исходный файл оставлен на месте. "
                         "Исправьте его или восстановите из резервной копии профиля.")


def _invalid_constant(value: str) -> None:
    raise ValueError(f"Недопустимое значение JSON: {value}")


def _finite_float(value: str) -> float:
    number = float(value)
    if not math.isfinite(number):
        _invalid_constant(value)
    return number


def _check_json_tree(value: Any, depth: int = 0) -> None:
    # json.loads can decode much deeper inputs than deepcopy (the profile cache).
    if depth > 128:
        raise ValueError("Слишком много уровней вложенности JSON")
    if isinstance(value, dict):
        for key, item in value.items():
            if isinstance(key, str):
                key.encode("utf-8")
            _check_json_tree(item, depth + 1)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _check_json_tree(item, depth + 1)
    elif isinstance(value, str):
        # A valid escaped UTF-16 pair is already a single character after loads.
        value.encode("utf-8")


def parse_json(text: str) -> Any:
    data = json.loads(text, parse_constant=_invalid_constant, parse_float=_finite_float)
    _check_json_tree(data)
    return data


def _read_json(path: Path, default: Any) -> Any:
    st = path.stat()
    sig = (st.st_mtime_ns, st.st_size, st.st_ino)
    cached = _JSON_CACHE.get(path)
    if cached is not None and cached[:3] == sig:
        return copy.deepcopy(cached[3])
    with path.open(encoding="utf-8-sig") as fh:
        # Another service can atomically replace a file between stat and open.
        st = os.fstat(fh.fileno())
        parsed = parse_json(fh.read())
    if not isinstance(parsed, type(default)):
        raise ProfileError(path)
    _JSON_CACHE[path] = (st.st_mtime_ns, st.st_size, st.st_ino, copy.deepcopy(parsed))
    return parsed


def load_json(path: Path, default: Any) -> Any:
    with _STORE_LOCK:
        ensure_dirs()
        for attempt in range(3):
            try:
                return _read_json(path, default)
            except FileNotFoundError:
                _JSON_CACHE.pop(path, None)
                try:
                    save_json(path, default, create=True)
                except FileExistsError:
                    return _read_json(path, default)
                return copy.deepcopy(default)
            except PermissionError:
                # A transient sharing violation is not corrupt JSON.
                if attempt == 2:
                    raise
                time.sleep(.05)
            except (ValueError, RecursionError) as exc:
                _JSON_CACHE.pop(path, None)
                if path not in (STATE_FILE, DATA_DIR / "arcade.json"):
                    raise ProfileError(path) from exc
                # Only regenerate transient history and cosmetic preferences.
                backup = path.with_name(f"{path.name}.corrupt-{time.time_ns()}")
                os.replace(path, backup)
                try:
                    with (LOGS_DIR / "ga4ivpn.log").open("a", encoding="utf-8") as lf:
                        lf.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] Corrupt JSON {path.name}; saved as {backup.name}\n")
                except OSError:
                    pass
                save_json(path, default)
                return copy.deepcopy(default)


def save_json(path: Path, data: Any, *, create: bool = False) -> None:
    with _STORE_LOCK:
        _check_json_tree(data)
        ensure_dirs()
        fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
        tmp = Path(tmp_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(data, fh, ensure_ascii=False, indent=2, allow_nan=False)
                fh.flush()
                os.fsync(fh.fileno())
                written = os.fstat(fh.fileno())
            for attempt in range(3):
                try:
                    if create and os.name == "nt":
                        os.rename(tmp, path)  # Windows refuses to replace a simultaneous first write.
                    elif create:
                        os.link(tmp, path)
                        tmp.unlink()
                    else:
                        os.replace(tmp, path)
                    break
                except PermissionError:
                    if attempt == 2:
                        raise
                    time.sleep(0.05)
            try:
                st = path.stat()
                if written.st_ino == st.st_ino:
                    _JSON_CACHE[path] = (st.st_mtime_ns, st.st_size, st.st_ino, copy.deepcopy(data))
                else:
                    _JSON_CACHE.pop(path, None)
            except OSError:
                _JSON_CACHE.pop(path, None)
        except Exception:
            tmp.unlink(missing_ok=True)
            raise


def _records(path: Path, key: str, records: Any) -> list[dict[str, Any]]:
    if not isinstance(records, list):
        raise ProfileError(path)
    for row in records:
        if not isinstance(row, dict) or not isinstance(row.get(key), str) or not row[key]:
            raise ProfileError(path)
    return records


class Store:
    def __init__(self) -> None:
        ensure_dirs()
        self.lock = _STORE_LOCK
        self._catalog_backup = DATA_DIR / ".catalog-rollback.json"

    def check_profile(self) -> None:
        """Check shapes before any connection. Leave invalid user data in place."""
        self.get_settings()
        self.get_split_tun()
        if not self._catalog_backup.exists():
            self.get_nodes()
            self.get_subs()

    def initialize_profile(self) -> None:
        """Run once in the daemon, after acquiring its exclusive socket."""
        with self.lock:
            self._recover_catalog()
            self.check_profile()
            settings = load_json(SETTINGS_FILE, default_settings())
            if not settings.get("clash_api_secret"):
                # Legacy partial profiles must not change the secret on every read.
                settings["clash_api_secret"] = secrets.token_hex(16)
                save_json(SETTINGS_FILE, settings)

    def _finish_catalog(self) -> None:
        self._catalog_backup.unlink()
        _JSON_CACHE.pop(self._catalog_backup, None)

    def _recover_catalog(self) -> None:
        if not self._catalog_backup.exists():
            return
        old = load_json(self._catalog_backup, {})
        nodes = _records(self._catalog_backup, "id", old.get("nodes"))
        subs = _records(self._catalog_backup, "url", old.get("subs"))
        try:
            rules = self.normalize_split_tun(old["split_tun"]) if "split_tun" in old else None
        except ValueError as exc:
            raise ProfileError(self._catalog_backup) from exc
        save_json(NODES_FILE, nodes)
        save_json(SUBS_FILE, subs)
        if rules is not None:
            save_json(SPLIT_TUN_FILE, rules)
        self._finish_catalog()

    def save_catalog(self, nodes: list[dict[str, Any]], subs: list[dict[str, Any]],
                     *, split_tun: dict[str, Any] | None = None) -> None:
        """Commit a subscription refresh or client import, even across a crash."""
        with self.lock:
            if self._catalog_backup.exists():
                raise RuntimeError("Незавершённое обновление подписок. Перезапустите клиент для восстановления.")
            _records(NODES_FILE, "id", nodes)
            _records(SUBS_FILE, "url", subs)
            old = {"nodes": self.get_nodes(), "subs": self.get_subs()}
            writes = []
            if nodes != old["nodes"]:
                writes.append((NODES_FILE, nodes))
            if subs != old["subs"]:
                writes.append((SUBS_FILE, subs))
            if split_tun is not None:
                rules = self.normalize_split_tun(split_tun)
                previous = self.get_split_tun()
                if rules != previous:
                    old["split_tun"] = previous
                    writes.append((SPLIT_TUN_FILE, rules))
            if len(writes) < 2:
                for path, data in writes:
                    save_json(path, data)
                return
            save_json(self._catalog_backup, old)
            try:
                for path, data in writes:
                    save_json(path, data)
                self._finish_catalog()
            except Exception:
                self._recover_catalog()
                raise

    def get_prefs(self) -> dict[str, Any]:
        prefs = load_json(
            DATA_DIR / "arcade.json",
            {"fighter": 0, "linked": True, "sound": True, "compact": False, "volume": 100, "intro_seen": False},
        )
        if type(prefs.get("fighter")) is not int or prefs["fighter"] not in range(4):
            prefs["fighter"] = 0
        for key in ("linked", "sound", "compact", "intro_seen"):
            if type(prefs.get(key)) is not bool:
                prefs[key] = key in ("linked", "sound")
        vol = prefs.get("volume", 100)
        prefs["volume"] = vol if type(vol) is int and 0 <= vol <= 100 else 100
        return prefs

    def save_prefs(self, prefs: dict[str, Any]) -> None:
        fighter = prefs.get("fighter")
        compact = prefs.get("compact", False)
        volume = prefs.get("volume", 100)
        intro_seen = prefs.get("intro_seen", False)
        if (
            type(fighter) is not int or fighter not in range(4)
            or type(compact) is not bool or type(intro_seen) is not bool
            or type(volume) is not int or not (0 <= volume <= 100)
            or any(type(prefs.get(key)) is not bool for key in ("linked", "sound"))
        ):
            raise ValueError("Неверные настройки бойца")
        save_json(
            DATA_DIR / "arcade.json",
            {
                "fighter": fighter,
                "sound": prefs["sound"],
                "linked": prefs["linked"],
                "compact": compact,
                "volume": volume,
                "intro_seen": intro_seen,
            },
        )

    def get_settings(self) -> dict[str, Any]:
        base = default_settings()
        cur = load_json(SETTINGS_FILE, base)
        try:
            return merge_profile(base, cur, default_settings, DEV_SETTINGS if DEV_MODE else {})
        except ValueError as exc:
            raise ProfileError(SETTINGS_FILE, str(exc)) from exc

    def save_settings(self, data: dict[str, Any]) -> dict[str, Any]:
        with self.lock:
            cur = self.get_settings()
            updated = _validate_settings_patch(dict(cur), data)
            if updated != cur:
                save_json(SETTINGS_FILE, updated)
            return updated

    def get_nodes(self) -> list[dict[str, Any]]:
        return _records(NODES_FILE, "id", load_json(NODES_FILE, []))

    def save_nodes(self, nodes: list[dict[str, Any]]) -> None:
        with self.lock:
            if self._catalog_backup.exists():
                raise ProfileError(self._catalog_backup)
            save_json(NODES_FILE, _records(NODES_FILE, "id", nodes))

    def get_subs(self) -> list[dict[str, Any]]:
        return _records(SUBS_FILE, "url", load_json(SUBS_FILE, []))

    def save_subs(self, subs: list[dict[str, Any]]) -> None:
        with self.lock:
            if self._catalog_backup.exists():
                raise ProfileError(self._catalog_backup)
            save_json(SUBS_FILE, _records(SUBS_FILE, "url", subs))

    def get_split_tun(self) -> dict[str, Any]:
        try:
            return self.normalize_split_tun(load_json(SPLIT_TUN_FILE, default_split_tun()))
        except ValueError as exc:
            raise ProfileError(SPLIT_TUN_FILE) from exc

    normalize_split_tun = staticmethod(normalize_split_tun)

    def save_split_tun(self, data: dict[str, Any]) -> dict[str, Any]:
        cur = self.normalize_split_tun(data)
        with self.lock:
            if self._catalog_backup.exists():
                raise ProfileError(self._catalog_backup)
            save_json(SPLIT_TUN_FILE, cur)
        return cur

    def get_state(self) -> dict[str, Any]:
        return load_json(
            STATE_FILE,
            {
                "selected_node_id": None,
                "active_engine": None,
                "connected": False,
                "last_probe": {},
            },
        )

    def save_state(self, state: dict[str, Any]) -> None:
        save_json(STATE_FILE, state)
