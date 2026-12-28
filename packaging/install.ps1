# Install or safely upgrade Ga4iVPN in Program Files (admin-only write ACL for elevated code).
# User data is stored separately in %LOCALAPPDATA%\Ga4iVPN\data.
# Usage (run PowerShell as Administrator):
#   powershell -ExecutionPolicy Bypass -File packaging\install.ps1 [source_dir]
param(
    [string]$Source = (Split-Path -Parent $PSScriptRoot),
    [string]$InstallDir = "$env:ProgramFiles\Ga4iVPN"
)

$ErrorActionPreference = "Stop"
$principal = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw "Запустите PowerShell от имени администратора."
}

$src = (Resolve-Path $Source).Path
foreach ($required in @("launcher.py", "daemon.py", "probe_service.py", "start.bat", "deps\sing-box.exe", "deps\xray.exe", "skathi\dist\release\Ga4iVPN.exe")) {
    if (-not (Test-Path (Join-Path $src $required))) {
        throw "Не найден файл: $required в $src"
    }
}

function Stop-RunningGa4iVPN {
    param([string]$TargetDir, [string]$SourceDir)
    # 1. Request graceful API shutdown first so active VPN tunnel tears down cleanly.
    $tokenCandidates = @(
        (Join-Path $env:LOCALAPPDATA "Ga4iVPN\data\api_token.txt"),
        (Join-Path $TargetDir "data\api_token.txt"),
        (Join-Path $SourceDir "data\api_token.txt")
    )
    foreach ($tf in $tokenCandidates) {
        if (Test-Path $tf) {
            try {
                $tok = (Get-Content -Raw -Encoding UTF8 $tf).Trim()
                if ($tok) {
                    Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:17777/api/shutdown" `
                        -Headers @{ Authorization = "Bearer $tok" } -TimeoutSec 3 -ErrorAction SilentlyContinue | Out-Null
                    Start-Sleep -Milliseconds 900
                    break
                }
            } catch {}
        }
    }
    # 2. Stop any lingering processes executing from InstallDir so files are not locked during copy.
    if (Test-Path $TargetDir) {
        $norm = ([IO.Path]::GetFullPath($TargetDir)).TrimEnd('\') + '\'
        try {
            $procs = Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object {
                $_.ExecutablePath -and $_.ExecutablePath.StartsWith($norm, [StringComparison]::OrdinalIgnoreCase)
            }
            foreach ($p in $procs) {
                Stop-Process -Id $p.ProcessId -Force -ErrorAction SilentlyContinue
            }
            if ($procs) { Start-Sleep -Milliseconds 600 }
        } catch {}
    }
}

Stop-RunningGa4iVPN -TargetDir $InstallDir -SourceDir $src

New-Item -ItemType Directory -Force -Path $InstallDir | Out-Null
$copyItems = @("launcher.py", "daemon.py", "probe_service.py", "cli.py", "start.bat", "restore-internet.bat", "README.md", "README.en.md", "docs\images", "LICENSE", "core", "deps", "packaging", "skathi\sk.config.json", "skathi\dist\release", "web\voices\sources.json", "web\fonts")
if (Test-Path (Join-Path $src "runtime")) { $copyItems += "runtime" }

foreach ($item in $copyItems) {
    $from = Join-Path $src $item
    if (-not (Test-Path $from)) { continue }
    $to = Join-Path $InstallDir $item
    $parent = Split-Path -Parent $to
    New-Item -ItemType Directory -Force -Path $parent | Out-Null
    if (Test-Path $from -PathType Container) {
        if (Test-Path $to) { Remove-Item -Recurse -Force $to }
        Copy-Item -Recurse -Force $from $to
    } else {
        Copy-Item -Force $from $to
    }
}

# Migrate portable user data into %LOCALAPPDATA%\Ga4iVPN\data on first install if not present yet.
$srcData = Join-Path $src "data"
$dstData = Join-Path $env:LOCALAPPDATA "Ga4iVPN\data"
if ((Test-Path (Join-Path $srcData "nodes.json")) -and -not (Test-Path (Join-Path $dstData "nodes.json"))) {
    New-Item -ItemType Directory -Force -Path $dstData | Out-Null
    foreach ($df in @("nodes.json", "subscriptions.json", "settings.json", "split-tun.json", "arcade.json")) {
        $fp = Join-Path $srcData $df
        if (Test-Path $fp) { Copy-Item -Force $fp (Join-Path $dstData $df) }
    }
    Write-Host "Migrated portable configuration to $dstData."
}

# Restrict write access to SYSTEM and Administrators; Users get Read & Execute only.
icacls $InstallDir /inheritance:r /grant:r "*S-1-5-18:(OI)(CI)F" "*S-1-5-32-544:(OI)(CI)F" "*S-1-5-32-545:(OI)(CI)RX" | Out-Null
if ($LASTEXITCODE -ne 0) {
    throw "Не удалось выставить ACL на $InstallDir"
}

$version = "2.13.9"
try {
    $cfg = Get-Content -Raw -Encoding UTF8 (Join-Path $InstallDir "skathi\sk.config.json") | ConvertFrom-Json
    if ($cfg.version) { $version = [string]$cfg.version }
} catch {}

$guiExe = Join-Path $InstallDir "skathi\dist\release\Ga4iVPN.exe"
$pywExe = Join-Path $InstallDir "runtime\pythonw.exe"
$shell = New-Object -ComObject WScript.Shell
$shortcutPath = Join-Path ([Environment]::GetFolderPath("CommonPrograms")) "Ga4iVPN.lnk"
$shortcut = $shell.CreateShortcut($shortcutPath)
if (Test-Path $pywExe) {
    $shortcut.TargetPath = $pywExe
    $shortcut.Arguments = "`"$(Join-Path $InstallDir 'launcher.py')`""
} else {
    $shortcut.TargetPath = Join-Path $InstallDir "start.bat"
}
$shortcut.WorkingDirectory = $InstallDir
if (Test-Path $guiExe) {
    $shortcut.IconLocation = "$guiExe,0"
}
$shortcut.Save()

# Register in Windows Apps & Features (Add/Remove Programs).
$uninstKey = "HKLM:\Software\Microsoft\Windows\CurrentVersion\Uninstall\Ga4iVPN"
$uninstScript = Join-Path $InstallDir "packaging\uninstall.ps1"
New-Item -Path $uninstKey -Force | Out-Null
Set-ItemProperty -Path $uninstKey -Name "DisplayName" -Value "Ga4iVPN"
Set-ItemProperty -Path $uninstKey -Name "DisplayVersion" -Value $version
Set-ItemProperty -Path $uninstKey -Name "Publisher" -Value "Ga4iVPN"
Set-ItemProperty -Path $uninstKey -Name "InstallLocation" -Value $InstallDir
if (Test-Path $guiExe) {
    Set-ItemProperty -Path $uninstKey -Name "DisplayIcon" -Value "$guiExe,0"
}
Set-ItemProperty -Path $uninstKey -Name "NoModify" -Type DWord -Value 1
Set-ItemProperty -Path $uninstKey -Name "NoRepair" -Type DWord -Value 1
Set-ItemProperty -Path $uninstKey -Name "UninstallString" -Value "powershell.exe -NoProfile -ExecutionPolicy Bypass -File `"$uninstScript`""

Write-Host "Installed Ga4iVPN $version to $InstallDir (user data: $dstData)."
Write-Host "Shortcut created: $shortcutPath"
Write-Host "Uninstall registered in Windows Apps & Features."
