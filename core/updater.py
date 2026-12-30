"""Windows update worker. Runs outside the destination using the new ZIP's Python."""
from __future__ import annotations

import argparse
import ctypes
import hashlib
import json
import logging
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

CONFIG = "skathi/sk.config.json"
GUI = "skathi/dist/release/Ga4iVPN.exe"
REQUIRED = {CONFIG, GUI, "skathi/dist/release/icu.skpk", "runtime/pythonw.exe",
            "runtime/python.exe", "launcher.py", "daemon.py", "core/updater.py",
            "core/updates.py", "core/store.py", "core/rpc.py", "core/supervisor.py",
            "probe_service.py", "deps/sing-box.exe", "deps/xray.exe", "start.bat"}
MODULAR_RUNTIME = {
    "core/balancing.py", "core/engine_runtime.py", "core/session_status.py", "core/watchdog.py",
    "core/catalog_actions.py", "core/profiles.py", "core/probe_history.py",
    "core/uri_fields.py", "core/uri_vless_vmess.py", "core/uri_trojan_ss.py", "core/uri_quic.py",
    "core/outbound_import.py", "core/session_switch.py", "core/profile_defaults.py",
    "core/profile_validation.py", "core/profile_migration.py",
}
PROFILE_FILES = ("settings.json", "nodes.json", "subscriptions.json", "split-tun.json",
                 "arcade.json", "state.json", ".catalog-rollback.json")
SOURCE = Path(__file__).resolve().parents[1]


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def version(root):
    value = json.loads((root / CONFIG).read_text("utf-8"))["version"]
    if not re.fullmatch(r"\d+\.\d+\.\d+", value):
        raise ValueError("Некорректная версия")
    return value


def checked(root, name):
    parts = name.split("/")
    if parts[0].lower() in {"data", "data-dev", ".git"}:
        raise ValueError(name)
    path = root
    for part in parts:
        if not part or part.endswith((" ", ".")) or "\\" in part or ":" in part or getattr(os.path, "isreserved", lambda x: Path(x).is_reserved())(part):
            raise ValueError(name)
        path /= part
        if path.is_symlink() or path.is_junction():
            raise ValueError(f"Ссылка в пути: {path}")
    return path


def verify_release(root):
    def unique_files(entries):
        names = {name.casefold() for name, _ in entries}
        if "manifest.json" in names or len(names) != len(entries):
            raise ValueError("Повторяющийся файл в манифесте")
        return dict(entries)

    manifest = checked(root, "manifest.json")
    files = json.loads(manifest.read_text("utf-8"), object_pairs_hook=unique_files)
    if not isinstance(files, dict) or not REQUIRED.issubset(files):
        raise ValueError("Неполный комплект обновления")
    for name, expected in files.items():
        if not isinstance(expected, str) or not re.fullmatch(r"[a-f0-9]{64}", expected):
            raise ValueError(f"Некорректная контрольная сумма: {name}")
        if digest(checked(root, name)) != expected:
            raise ValueError(f"Контрольная сумма не совпала: {name}")
    # Rollback also verifies pre-split archives against their original layout.
    if tuple(map(int, version(root).split("."))) >= (2, 14, 1) and not MODULAR_RUNTIME.issubset(files):
        raise ValueError("Неполный комплект модулей обновления")
    files["manifest.json"] = digest(manifest)
    return files


def replace(src, dst, expected):
    dst.parent.mkdir(exist_ok=True, parents=True)
    fd, name = tempfile.mkstemp(dir=dst.parent, prefix=".ga4i-")
    os.close(fd)
    tmp = Path(name)
    try:
        shutil.copyfile(src, tmp)
        if digest(tmp) != expected:
            raise OSError(f"Ошибка копирования {dst}")
        for attempt in range(20):
            try:
                os.replace(tmp, dst)
                break
            except PermissionError:
                if attempt == 19:
                    raise
                time.sleep(.25)
    finally:
        tmp.unlink(missing_ok=True)


def report(message):
    logging.info(message)
    if sys.stdout:
        try:
            print(message, flush=True)
        except (OSError, ValueError):
            # A closed console or a legacy Windows code page must not abort a transaction.
            pass


def shortcuts(dst, backup, mode):
    # Only existing shortcuts owned by this installation. Preserve arguments and working directory.
    script = r"""
$ErrorActionPreference='Stop'
$root=$env:GA4I_DEST
$shell=New-Object -ComObject WScript.Shell
$exe=Join-Path $root 'skathi\dist\release\Ga4iVPN.exe'
$targets=@((Join-Path $root 'start.bat'),(Join-Path $root 'runtime\pythonw.exe'),$exe)
foreach ($folder in 'DesktopDirectory','Programs','CommonPrograms','CommonDesktopDirectory') {
    $base=[Environment]::GetFolderPath($folder)
    if (!$base) {continue}
    $file=Join-Path $base 'Ga4iVPN.lnk'
    $saved=Join-Path $env:GA4I_LINKS "$folder.lnk"
    if ($env:GA4I_ACTION -eq 'save') {
        if ((Test-Path -LiteralPath $file) -and ($shell.CreateShortcut($file).TargetPath -in $targets)) {
            Copy-Item -LiteralPath $file -Destination $saved
        }
    } elseif (Test-Path -LiteralPath $saved) {
        if (!(Test-Path -LiteralPath $file) -or $env:GA4I_ACTION -eq 'restore') {
            Copy-Item -LiteralPath $saved -Destination $file -Force
        }
        if ($env:GA4I_ACTION -eq 'repair') {
            $link=$shell.CreateShortcut($file)
            if ($link.TargetPath -in $targets) {
                $link.IconLocation="$exe,0"
                $link.Save()
            }
        }
    }
}
"""
    links = backup / "links"
    links.mkdir(exist_ok=True)
    try:
        subprocess.run([str(Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"),
                        "-NoProfile", "-NonInteractive", "-Command", script],
                       creationflags=subprocess.CREATE_NO_WINDOW, timeout=15, check=True,
                       env=dict(os.environ, GA4I_DEST=str(dst), GA4I_LINKS=str(links), GA4I_ACTION=mode),
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError) as exc:
        logging.warning("Shortcut %s failed: %s", mode, type(exc).__name__)


def launch(dst, data, expected=None):
    python = dst / "runtime/pythonw.exe"
    if not python.is_file():
        python = Path(os.environ["LOCALAPPDATA"]) / "Programs/Python/Python312/pythonw.exe"
    cmd = [str(python), str(dst / "launcher.py"), "--data-dir", str(data)]
    if expected:
        cmd.extend(["--post-update", expected])
    proc = subprocess.Popen(cmd, cwd=dst)
    try:
        code = proc.wait(timeout=165)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
        raise
    if code:
        raise RuntimeError(f"Ошибка запуска ({code}), см. launcher.log")


def restore_profile(data, backup, originals):
    """Keep edits from the failed first launch before restoring the pre-update profile."""
    failures = []
    for name in PROFILE_FILES:
        try:
            target = checked(data, name)
            if name not in originals:
                # The failed launch may have created a profile or left an incomplete
                # catalog transaction. Do not let the old app replay it on restart.
                if target.is_file():
                    saved = checked(backup, "failed-profile/" + name)
                    saved.parent.mkdir(exist_ok=True)
                    target.rename(saved)
                continue
            expected = originals[name]
            if target.is_file():
                current = digest(target)
                if current == expected:
                    continue
                replace(target, checked(backup, "failed-profile/" + name), current)
            replace(backup / "profile" / name, target, expected)
        except Exception:
            failures.append(name)
            logging.exception("Profile restore failed: %s", name)
    return failures


def install(src, dst, data, files, backup):
    report("[2/5] Резервное копирование")
    backup.mkdir(parents=True, exist_ok=False)
    logging.info("Backup: %s", backup)
    shortcuts(dst, backup, "save")
    originals = {}
    for name in PROFILE_FILES:
        source = checked(data, name)
        if source.is_file():
            originals[name] = digest(source)
            replace(source, backup / "profile" / name, originals[name])
    old = {}
    for name, expected in files.items():
        target = checked(dst, name)
        previous = digest(target) if target.exists() else None
        if previous == expected:
            continue
        if previous:
            replace(target, backup / "files" / name, previous)
        old[name] = previous
    # main() uses this marker to decide whether the original app can restart.
    # A partial write (e.g. disk full) must not signal that installation started.
    pending = backup / "changes.tmp"
    pending.write_text(json.dumps(old, indent=2), encoding="utf-8")
    pending.replace(backup / "changes.json")
    report(f"[3/5] Установка · изменено файлов: {len(old)}")
    applied = []
    tried_launch = False
    try:
        for name in old:
            replace(src / name, checked(dst, name), files[name])
            applied.append(name)
        report("[4/5] Сверка SHA-256 всех файлов")
        for name, expected in files.items():
            if digest(checked(dst, name)) != expected:
                raise RuntimeError(f"Не прошла проверка: {name}")
        shortcuts(dst, backup, "repair")
        report("[5/5] Проверка окна, службы и версии")
        tried_launch = True
        launch(dst, data, version(src))
    except Exception:
        logging.exception("Install failed")
        report("Ошибка установки. Восстанавливаю предыдущую версию…")
        failures = []
        for name in reversed(applied):
            try:
                target = checked(dst, name)
                if old[name]:
                    replace(backup / "files" / name, target, old[name])
                else:
                    target.unlink(missing_ok=True)
            except Exception:
                failures.append(name)
                logging.exception("Restore failed: %s", name)
        if tried_launch:
            failures.extend(restore_profile(data, backup, originals))
        shortcuts(dst, backup, "restore")
        if failures:
            raise RuntimeError(f"Не удалось восстановить {failures}. Резервная копия: {backup}")
        report("Файлы восстановлены. Запускаю предыдущую версию.")
        launch(dst, data)
        raise RuntimeError("Обновление отменено. Предыдущая версия восстановлена. См. update.log.")


def idle():
    for port in (17777, 17778):
        with socket.socket() as sock:
            sock.settimeout(.1)
            if sock.connect_ex(("127.0.0.1", port)) == 0:
                return False
    return True


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--target")
    parser.add_argument("--data")
    parser.add_argument("--auto", action="store_true")
    args = parser.parse_args()
    raw = args.target or input("Папка старой Ga4iVPN (где находится start.bat): ").strip().strip('"')
    if not raw:
        raise ValueError("Папка не выбрана")
    dst = Path(raw).resolve(strict=True)
    if (dst / ".git").exists():
        raise ValueError("Папка разработки обновляется через Git. Выберите папку Portable.")
    if dst.is_relative_to(SOURCE) or SOURCE.is_relative_to(dst) or not (dst / GUI).is_file():
        raise ValueError("Укажите отдельную папку установленной Ga4iVPN")
    if args.data:
        data = Path(args.data).resolve()
    elif dst.is_relative_to(Path(os.environ["ProgramFiles"])):
        data = Path(os.environ["LOCALAPPDATA"]) / "Ga4iVPN/data"
    else:
        data = dst / "data"
    log = data / "logs/update.log"
    log.parent.mkdir(exist_ok=True, parents=True)
    logging.basicConfig(filename=log, encoding="utf-8", format="%(asctime)s %(levelname)s %(message)s",
                        level=logging.INFO)
    report(f"[1/5] Ga4iVPN {version(dst)} -> {version(SOURCE)} · Проверка пакета")
    files = verify_release(SOURCE)
    with tempfile.TemporaryFile(dir=dst):
        pass
    if shutil.disk_usage(dst).free < 2 * sum((SOURCE / name).stat().st_size for name in files):
        raise OSError("Недостаточно места для резервной копии и установки")
    if tuple(map(int, version(dst).split("."))) >= tuple(map(int, version(SOURCE).split("."))):
        raise ValueError("Установлена та же или более новая версия")
    backup = data / "backups" / (time.strftime("update-%Y%m%d-%H%M%S-") + secrets.token_hex(4))
    if args.auto:
        (SOURCE.parent / "ready").touch()
        deadline = time.monotonic() + 55
        while not (SOURCE.parent / "go").exists() or not idle():
            if time.monotonic() >= deadline:
                raise TimeoutError("Не удалось дождаться завершения клиента")
            time.sleep(.3)
    if not idle():
        raise RuntimeError("Закройте Ga4iVPN через меню трея и повторите обновление")
    time.sleep(.7)
    try:
        install(SOURCE, dst, data, files, backup)
    except Exception:
        if args.auto and not (backup / "changes.json").exists():
            # No files replaced. Recover even if backup failed (e.g. low disk space).
            launch(dst, data)
        raise
    if args.auto:
        # The worker's embedded runtime remains locked until this process exits.
        stage = SOURCE.parent
        if (stage.parent == Path(tempfile.gettempdir()).resolve()
                and stage.name.startswith("ga4ivpn-upd-") and (stage / "ready").is_file()):
            cleanup = ("import sys,time,shutil,pathlib; p=pathlib.Path(sys.argv[1]); "
                       "time.sleep(2); shutil.rmtree(p,ignore_errors=True)")
            try:
                subprocess.Popen([str(dst / "runtime/pythonw.exe"), "-I", "-c", cleanup, str(stage)], cwd=dst)
            except OSError:
                logging.warning("Не удалось удалить временный каталог %s", stage)
    report(f"Готово. Ga4iVPN {version(dst)} запущен.")


if __name__ == "__main__":
    if sys.stdout:
        sys.stdout.reconfigure(errors="replace")
    ctypes.windll.kernel32.SetConsoleTitleW("Ga4iVPN · Обновление")
    if "--auto" in sys.argv:
        # Keep the independent installer alive through the replacement/rollback window.
        ctypes.windll.kernel32.SetConsoleCtrlHandler(None, True)
        ctypes.windll.kernel32.GetConsoleWindow.restype = ctypes.c_void_p
        window = ctypes.windll.kernel32.GetConsoleWindow()
        if window:
            user = ctypes.windll.user32
            user.GetSystemMenu.restype = ctypes.c_void_p
            menu = user.GetSystemMenu(ctypes.c_void_p(window), False)
            if menu:
                user.DeleteMenu(ctypes.c_void_p(menu), 0xF060, 0)  # SC_CLOSE
    try:
        main()
    except Exception as exc:
        logging.exception("Update failed")
        ctypes.windll.user32.MessageBoxW(None, str(exc) + "\nПодробности: data/logs/update.log",
                                        "Ga4iVPN · Ошибка обновления", 16)
        sys.exit(1)
