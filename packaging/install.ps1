# Install Ga4iVPN into Program Files (admin-only write ACL for elevated code).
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

New-Item -ItemType Directory -Force -Path $InstallDir | Out-Null
$copyItems = @("launcher.py", "daemon.py", "probe_service.py", "cli.py", "start.bat", "README.md", "LICENSE", "core", "deps", "packaging", "skathi\sk.config.json", "skathi\dist\release", "web\voices\sources.json", "web\fonts")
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

# Restrict write access to SYSTEM and Administrators; Users get Read & Execute only.
icacls $InstallDir /inheritance:r /grant:r "*S-1-5-18:(OI)(CI)F" "*S-1-5-32-544:(OI)(CI)F" "*S-1-5-32-545:(OI)(CI)RX" | Out-Null
if ($LASTEXITCODE -ne 0) {
    throw "Не удалось выставить ACL на $InstallDir"
}

$shell = New-Object -ComObject WScript.Shell
$shortcutPath = Join-Path ([Environment]::GetFolderPath("CommonPrograms")) "Ga4iVPN.lnk"
$shortcut = $shell.CreateShortcut($shortcutPath)
$shortcut.TargetPath = Join-Path $InstallDir "start.bat"
$shortcut.WorkingDirectory = $InstallDir
$shortcut.Save()

Write-Host "Installed Ga4iVPN to $InstallDir (user data: $env:LOCALAPPDATA\Ga4iVPN\data)."
Write-Host "Shortcut created: $shortcutPath"
