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

if len(sys.argv) != 3:
    raise SystemExit("Usage: python packaging/portable.py <cache_dir> <skathi_release_dir>")
ROOT = Path(__file__).resolve().parents[1]
CACHE = Path(sys.argv[1]).resolve()
LOCK = json.loads(Path(__file__).with_name("portable.lock.json").read_text())
VERSION = json.loads((ROOT / "skathi/sk.config.json").read_text())["version"]
NAME = f"Ga4iVPN-{VERSION}-win-x64"


def fetch(name, spec):
    path = CACHE / name
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        if "url" in spec:
            with urllib.request.urlopen(spec["url"], timeout=60) as resp, path.open("wb") as out:
                shutil.copyfileobj(resp, out)
        else:
            subprocess.run([sys.executable, "-m", "pip", "download", "--no-deps",
                            "--platform", "win_amd64", "--python-version", "3.14",
                            "--abi", "cp314", "--only-binary=:all:", "-d", str(path.parent),
                            spec["package"]], check=True)
    with path.open("rb") as f:
        if hashlib.file_digest(f, "sha256").hexdigest() != spec["sha256"]:
            raise ValueError(f"Digest mismatch: {name}")


def _safe_extract(archive: ZipFile, dest: Path) -> None:
    root = dest.resolve()
    for member in archive.infolist():
        target = (root / member.filename).resolve()
        if not target.is_relative_to(root):
            raise ValueError(f"Unsafe archive path: {member.filename}")
    archive.extractall(root)


def assemble(root):
    release_dir = Path(sys.argv[2]).resolve()
    for name in ("Ga4iVPN.exe", "icu.skpk"):
        if not (release_dir / name).is_file():
            raise SystemExit(f"Missing release file: {release_dir / name}")
    src_latest = max((p.stat().st_mtime for p in (ROOT / "skathi/src").rglob("*") if p.is_file()), default=0)
    exe_mtime = (release_dir / "Ga4iVPN.exe").stat().st_mtime
    if exe_mtime + 2 < src_latest:
        raise SystemExit("Ga4iVPN.exe is older than skathi/src; run `bun run publish` first.")
    runtime = root / "runtime"
    deps = root / "deps"
    gui = root / "skathi/dist/release"
    gui.mkdir(parents=True)
    deps.mkdir()
    for name in ("Ga4iVPN.exe", "icu.skpk"):
        shutil.copyfile(release_dir / name, gui / name)
    for name in ("launcher.py", "daemon.py", "probe_service.py", "cli.py", "start.bat", "README.md", "README.en.md", "LICENSE",
                 "docs/images/arcade.png", "docs/images/compact.png", "docs/images/relay.png",
                 "docs/images/dungeon.svg", "docs/images/route.svg",
                 "core/__init__.py", "core/builders.py", "core/diagnostics.py", "core/migrate.py", "core/netprobe.py", "core/parsers.py",
                 "core/platform.py", "core/rpc.py", "core/store.py", "core/supervisor.py", "core/subscriptions.py",
                 "core/updates.py", "core/updater.py", "upgrade-2.9.2.bat", "core/wfp.py", "restore-internet.bat", "skathi/sk.config.json",
                 "packaging/portable.lock.json", "packaging/install.ps1", "packaging/uninstall.ps1", "web/voices/sources.json",
                 "web/fonts/pressstart2p-OFL.txt", "web/fonts/russoone-OFL.txt"):
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / name, root / name)
    shutil.copyfile(ROOT / "core/geo_rules.py", root / "core/geo_rules.py")
    geo = ROOT / "core/geo"
    (root / "core/geo").mkdir()
    for name in ["sha256.json", "SOURCES.md", *(tag + ".srs" for tag in json.loads((geo / "sha256.json").read_text()))]:
        shutil.copyfile(geo / name, root / "core/geo" / name)
    runtime.mkdir()
    for name in LOCK:
        source = CACHE / name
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


for name, spec in LOCK.items():
    fetch(name, spec)
target = CACHE / (NAME + ".zip")
with tempfile.TemporaryDirectory(dir=CACHE) as tmp:
    root = Path(tmp) / NAME
    assemble(root)
    manifest = {}
    for path in sorted(root.rglob("*")):
        if path.is_file():
            with path.open("rb") as stream:
                manifest[path.relative_to(root).as_posix()] = hashlib.file_digest(stream, "sha256").hexdigest()
    (root / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    with ZipFile(target, "w", ZIP_DEFLATED, compresslevel=6) as out:
        for file in sorted(root.rglob("*")):
            if file.is_file():
                out.write(file, file.relative_to(tmp))
with target.open("rb") as stream:
    digest = hashlib.file_digest(stream, "sha256").hexdigest()
target.with_suffix(".zip.sha256").write_text(f"{digest}  {target.name}\n", encoding="ascii")
print(target, digest)
