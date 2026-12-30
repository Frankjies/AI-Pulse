<#
.SYNOPSIS
    Create a Windows Desktop shortcut for AI Pulse with its custom radar icon
    and zero-console launch (prefers portable AI-Pulse.exe, then .venv pythonw).
#>
[CmdletBinding()]
param(
    [string]$ShortcutName = "AI Pulse"
)

$ErrorActionPreference = "Stop"

$ProjectDir = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$PortableExe = Join-Path $ProjectDir "AI-Pulse.exe"
$VenvPythonW = Join-Path $ProjectDir ".venv\Scripts\pythonw.exe"
$MainPy = Join-Path $ProjectDir "backend\main.py"
$IconPath = Join-Path $ProjectDir "assets\ai_pulse.ico"
$DesktopDir = [Environment]::GetFolderPath("Desktop")
$ShortcutPath = Join-Path $DesktopDir "$ShortcutName.lnk"

$TargetPath = $null
$Arguments = ""

if (Test-Path $PortableExe) {
    $TargetPath = $PortableExe
    $Arguments = ""
} elseif (Test-Path $VenvPythonW) {
    $TargetPath = $VenvPythonW
    $Arguments = "`"$MainPy`" --desktop"
} else {
    $GlobalPythonW = Get-Command pythonw.exe -All -ErrorAction SilentlyContinue |
        Where-Object { $_.Source -and $_.Source -notlike "*\WindowsApps\*" } |
        Select-Object -First 1
    if ($GlobalPythonW) {
        $TargetPath = $GlobalPythonW.Source
        $Arguments = "`"$MainPy`" --desktop"
    } else {
        $GlobalPython = Get-Command python.exe -All -ErrorAction SilentlyContinue |
            Where-Object { $_.Source -and $_.Source -notlike "*\WindowsApps\*" } |
            Select-Object -First 1
        if ($GlobalPython) {
            $TargetPath = $GlobalPython.Source
            $Arguments = "`"$MainPy`" --desktop"
        } else {
            throw "Could not find AI-Pulse.exe, $VenvPythonW, or a non-WindowsApps Python interpreter in PATH."
        }
    }
}

$WshShell = New-Object -ComObject WScript.Shell
$Shortcut = $WshShell.CreateShortcut($ShortcutPath)
$Shortcut.TargetPath = $TargetPath
$Shortcut.Arguments = $Arguments
$Shortcut.WorkingDirectory = $ProjectDir
$Shortcut.Description = "AI Pulse - Local-First Daily & Weekly AI Signal Radar"
$Shortcut.WindowStyle = 1
if (Test-Path $IconPath) {
    $Shortcut.IconLocation = "$IconPath,0"
} elseif (Test-Path $PortableExe) {
    $Shortcut.IconLocation = "$PortableExe,0"
}
$Shortcut.Save()

# Notify Windows Explorer to refresh desktop icon cache immediately
try {
    Add-Type -Namespace Win32 -Name ShellNotify -MemberDefinition @"
[System.Runtime.InteropServices.DllImport("shell32.dll")]
public static extern void SHChangeNotify(int wEventId, int uFlags, System.IntPtr dwItem1, System.IntPtr dwItem2);
"@ -ErrorAction SilentlyContinue
    [Win32.ShellNotify]::SHChangeNotify(0x08000000, 0x0000, [System.IntPtr]::Zero, [System.IntPtr]::Zero)
} catch {}

Write-Host "[OK] Created Desktop shortcut: $ShortcutPath" -ForegroundColor Green
Write-Host "     Target: $TargetPath $Arguments"
