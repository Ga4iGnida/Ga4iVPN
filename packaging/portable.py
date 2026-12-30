"""Build a clean win-x64 release from allowlisted files and SHA-256 pinned downloads."""
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import urllib.request
from zipfile import ZipFile, ZIP_DEFLATED

ROOT = Path(__file__).resolve().parents[1]
LOCK = json.loads(Path(__file__).with_name("portable.lock.json").read_text())
VERSION = json.loads((ROOT / "skathi/sk.config.json").read_text())["version"]
NAME = f"Ga4iVPN-{VERSION}-win-x64"


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def fetch(cache, name, spec):
    """Populate cache entries only after a complete, verified download."""
    path = cache / name
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_file() and digest(path) == spec["sha256"]:
        return
    with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
        candidate = Path(tmp) / path.name
        if "url" in spec:
            with urllib.request.urlopen(spec["url"], timeout=60) as resp, candidate.open("xb") as out:
                shutil.copyfileobj(resp, out)
        else:
            subprocess.run([sys.executable, "-m", "pip", "download", "--no-deps",
                            "--platform", "win_amd64", "--python-version", "3.14",
                            "--abi", "cp314", "--only-binary=:all:", "-d", tmp,
                            spec["package"]], check=True)
        if not candidate.is_file() or digest(candidate) != spec["sha256"]:
            raise ValueError(f"Digest mismatch: {name}")
        candidate.replace(path)


def _safe_extract(archive: ZipFile, dest: Path) -> None:
    root = dest.resolve()
    for member in archive.infolist():
        target = (root / member.filename).resolve()
        if not target.is_relative_to(root):
            raise ValueError(f"Unsafe archive path: {member.filename}")
    archive.extractall(root)


def copy_application(root, release_dir):
    for name in ("Ga4iVPN.exe", "icu.skpk"):
        if not (release_dir / name).is_file():
            raise SystemExit(f"Missing release file: {release_dir / name}")
    src_latest = max((p.stat().st_mtime for p in (ROOT / "skathi/src").rglob("*") if p.is_file()), default=0)
    exe_mtime = (release_dir / "Ga4iVPN.exe").stat().st_mtime
    if exe_mtime + 2 < src_latest:
        raise SystemExit("Ga4iVPN.exe is older than skathi/src; run `bun run publish` first.")
    gui = root / "skathi/dist/release"
    gui.mkdir(parents=True)
    for name in ("Ga4iVPN.exe", "icu.skpk"):
        shutil.copyfile(release_dir / name, gui / name)
    for name in ("launcher.py", "daemon.py", "probe_service.py", "cli.py", "start.bat", "README.md", "README.en.md", "LICENSE",
                 "docs/images/arcade.png", "docs/images/compact.png", "docs/images/relay.png", "docs/images/balancer.png",
                 "docs/images/dungeon.svg", "docs/images/route.svg",
                 "core/__init__.py", "core/builders.py", "core/diagnostics.py", "core/migrate.py", "core/netprobe.py", "core/parsers.py",
                 "core/platform.py", "core/rpc.py", "core/store.py", "core/supervisor.py",
                 "core/balancing.py", "core/engine_runtime.py", "core/session_status.py", "core/watchdog.py",
                 "core/catalog_actions.py", "core/profiles.py", "core/probe_history.py",
                 "core/uri_fields.py", "core/uri_vless_vmess.py", "core/uri_trojan_ss.py", "core/uri_quic.py",
                 "core/outbound_import.py", "core/session_switch.py", "core/profile_defaults.py",
                 "core/profile_validation.py", "core/profile_migration.py", "core/subscriptions.py",
                 "core/updates.py", "core/updater.py", "packaging/upgrade-legacy.bat", "core/wfp.py", "restore-internet.bat", "skathi/sk.config.json",
                 "packaging/portable.lock.json", "packaging/install.ps1", "packaging/uninstall.ps1", "web/voices/sources.json",
                 "web/fonts/pressstart2p-OFL.txt", "web/fonts/russoone-OFL.txt"):
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / name, root / name)
    shutil.copyfile(ROOT / "core/geo_rules.py", root / "core/geo_rules.py")
    geo = ROOT / "core/geo"
    (root / "core/geo").mkdir()
    for name in ["sha256.json", "SOURCES.md", *(tag + ".srs" for tag in json.loads((geo / "sha256.json").read_text()))]:
        shutil.copyfile(geo / name, root / "core/geo" / name)


def copy_dependencies(root, cache):
    runtime = root / "runtime"
    deps = root / "deps"
    runtime.mkdir()
    deps.mkdir()
    for name in LOCK:
        source = cache / name
        if name == "py314.zip" or name.endswith(".whl"):
            with ZipFile(source) as archive:
                _safe_extract(archive, runtime)
        elif name.endswith("-source.zip"):
            shutil.copyfile(source, root / "packaging" / name)
        else:
            seen_files: set[str] = set()
            with ZipFile(source) as archive:
                for item in archive.namelist():
                    file = Path(item).name
                    if file == "LICENSE":
                        file += "-sing-box" if name.startswith("sing-box") else "-xray"
                    if file in ("sing-box.exe", "libcronet.dll", "xray.exe", "wintun.dll",
                                "geoip.dat", "geosite.dat", "LICENSE-sing-box", "LICENSE-xray", "LICENSE-Wintun"):
                        if file in seen_files:
                            raise ValueError(f"Duplicate file {file} in {name}")
                        seen_files.add(file)
                        (deps / file).write_bytes(archive.read(item))
    (runtime / "python314._pth").write_text("python314.zip\n.\n..\n", encoding="ascii")


def write_bundle(root, target):
    """Stage ZIP and checksum next to each other before replacing either output."""
    manifest = {file.relative_to(root).as_posix():digest(file)
                for file in sorted(root.rglob("*")) if file.is_file() and file != root / "manifest.json"}
    (root / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
        archive = Path(tmp) / target.name
        with ZipFile(archive, "x", ZIP_DEFLATED, compresslevel=6) as out:
            for file in sorted(root.rglob("*")):
                if file.is_file():
                    out.write(file, file.relative_to(root.parent))
        sha256 = digest(archive)
        checksum = archive.with_suffix(".zip.sha256")
        checksum.write_text(f"{sha256}  {target.name}\n", encoding="ascii")
        archive.replace(target)
        checksum.replace(target.with_suffix(".zip.sha256"))
    return sha256


def main():
    if len(sys.argv) != 3:
        raise SystemExit("Usage: python packaging/portable.py <cache_dir> <skathi_release_dir>")
    cache = Path(sys.argv[1]).resolve()
    release_dir = Path(sys.argv[2]).resolve()
    for name, spec in LOCK.items():
        fetch(cache, name, spec)
    target = cache / (NAME + ".zip")
    with tempfile.TemporaryDirectory(dir=cache) as tmp:
        root = Path(tmp) / NAME
        copy_application(root, release_dir)
        copy_dependencies(root, cache)
        print(target, write_bundle(root, target))


if __name__ == "__main__":
    main()
