# Cleanly uninstall Ga4iVPN from Program Files (stops services, removes autostart, shortcuts & registry entry).
# Usage:
#   powershell -ExecutionPolicy Bypass -File packaging\uninstall.ps1 [-PurgeData]
param(
    [string]$InstallDir = "$env:ProgramFiles\Ga4iVPN",
    [switch]$PurgeData
)

$ErrorActionPreference = "Stop"
$principal = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    $argsList = @("-NoProfile", "-ExecutionPolicy", "Bypass", "-File", "`"$PSCommandPath`"", "-InstallDir", "`"$InstallDir`"")
    if ($PurgeData) { $argsList += "-PurgeData" }
    Start-Process powershell.exe -Verb RunAs -ArgumentList $argsList -Wait
    exit 0
}

# 1. Gracefully shut down active daemon & probe services.
$tokenFile = Join-Path $env:LOCALAPPDATA "Ga4iVPN\data\api_token.txt"
if (Test-Path $tokenFile) {
    try {
        $tok = (Get-Content -Raw -Encoding UTF8 $tokenFile).Trim()
        if ($tok) {
            Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:17777/api/shutdown" `
                -Headers @{ Authorization = "Bearer $tok" } -TimeoutSec 3 -ErrorAction SilentlyContinue | Out-Null
            Start-Sleep -Milliseconds 900
        }
    } catch {}
}

# 2. Stop any lingering processes launched from InstallDir.
if (Test-Path $InstallDir) {
    $norm = ([IO.Path]::GetFullPath($InstallDir)).TrimEnd('\') + '\'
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

# 3. Remove autostart entries (Task Scheduler + HKCU Run).
try { schtasks /Delete /F /TN "Ga4iVPN-Services" 2>$null | Out-Null } catch {}
try {
    Remove-ItemProperty -Path "HKCU:\Software\Microsoft\Windows\CurrentVersion\Run" -Name "Ga4iVPN" -ErrorAction SilentlyContinue
} catch {}

# 4. Remove Start Menu shortcut & Apps & Features registry entry.
$shortcutPath = Join-Path ([Environment]::GetFolderPath("CommonPrograms")) "Ga4iVPN.lnk"
if (Test-Path $shortcutPath) {
    Remove-Item -Force $shortcutPath -ErrorAction SilentlyContinue
}
Remove-Item -Path "HKLM:\Software\Microsoft\Windows\CurrentVersion\Uninstall\Ga4iVPN" -Recurse -Force -ErrorAction SilentlyContinue

# 5. Remove installation directory (if running from inside it, clean up via detached cmd after exit).
if (Test-Path $InstallDir) {
    $normDir = ([IO.Path]::GetFullPath($InstallDir)).TrimEnd('\')
    $selfPath = [IO.Path]::GetFullPath($PSCommandPath)
    if ($selfPath.StartsWith($normDir + '\', [StringComparison]::OrdinalIgnoreCase)) {
        Start-Process cmd.exe -WindowStyle Hidden -ArgumentList "/c ping 127.0.0.1 -n 2 >nul & rmdir /s /q `"$normDir`""
    } else {
        Remove-Item -Recurse -Force $InstallDir
    }
}

$dataDir = Join-Path $env:LOCALAPPDATA "Ga4iVPN"
if ($PurgeData -and (Test-Path $dataDir)) {
    Remove-Item -Recurse -Force $dataDir -ErrorAction SilentlyContinue
    Write-Host "Ga4iVPN and user data removed."
} else {
    Write-Host "Ga4iVPN uninstalled. User data preserved at: $dataDir (pass -PurgeData to remove)."
}
