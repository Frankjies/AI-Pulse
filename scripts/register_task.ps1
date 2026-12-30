# Register Daily 07:30 Windows Task Scheduler Job for AI Pulse (--sync-once)
# Run in PowerShell from the repo root:
#   powershell -ExecutionPolicy Bypass -File .\scripts\register_task.ps1

param(
    [string]$TaskName = "AI-Pulse-Daily-Sync",
    [string]$ScheduleTime = "07:30",
    [string]$ProjectDir = ""
)

$ErrorActionPreference = "Stop"

if ([string]::IsNullOrWhiteSpace($ProjectDir)) {
    $ProjectDir = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
} else {
    $ProjectDir = (Resolve-Path $ProjectDir).Path
}

$PortableExe = Join-Path $ProjectDir "AI-Pulse.exe"
$VenvPythonW = Join-Path $ProjectDir ".venv\Scripts\pythonw.exe"
$VenvPython = Join-Path $ProjectDir ".venv\Scripts\python.exe"
$MainScript = Join-Path $ProjectDir "backend\main.py"

$ExecutePath = $null
$ArgumentStr = $null

if (Test-Path $VenvPythonW) {
    $ExecutePath = $VenvPythonW
    $ArgumentStr = "`"$MainScript`" --sync-once"
} elseif (Test-Path $VenvPython) {
    $ExecutePath = $VenvPython
    $ArgumentStr = "`"$MainScript`" --sync-once"
} elseif (Test-Path $PortableExe) {
    $ExecutePath = $PortableExe
    $ArgumentStr = "--sync-once"
} else {
    $SysPythonW = Get-Command pythonw -All -ErrorAction SilentlyContinue |
        Where-Object { $_.Source -and $_.Source -notlike "*\WindowsApps\*" } |
        Select-Object -First 1
    $SysPython = Get-Command python -All -ErrorAction SilentlyContinue |
        Where-Object { $_.Source -and $_.Source -notlike "*\WindowsApps\*" } |
        Select-Object -First 1
    if ($SysPythonW) {
        $ExecutePath = $SysPythonW.Source
        $ArgumentStr = "`"$MainScript`" --sync-once"
    } elseif ($SysPython) {
        $ExecutePath = $SysPython.Source
        $ArgumentStr = "`"$MainScript`" --sync-once"
    } else {
        throw "Python executable not found in '$ProjectDir\.venv\Scripts\' or system PATH."
    }
}

$Action = New-ScheduledTaskAction `
    -Execute $ExecutePath `
    -Argument $ArgumentStr `
    -WorkingDirectory $ProjectDir

$Trigger = New-ScheduledTaskTrigger -Daily -At $ScheduleTime

$Settings = New-ScheduledTaskSettingsSet `
    -StartWhenAvailable `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 20) `
    -MultipleInstances IgnoreNew

$CurrentUserId = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name

$Principal = New-ScheduledTaskPrincipal `
    -UserId $CurrentUserId `
    -LogonType Interactive `
    -RunLevel Limited

Register-ScheduledTask `
    -TaskName $TaskName `
    -Action $Action `
    -Trigger $Trigger `
    -Settings $Settings `
    -Principal $Principal `
    -Description "AI Pulse daily morning sync pipeline (multi-source fetch, cross-source fusion, and LLM digest scoring)." `
    -Force | Out-Null

Write-Host "[OK] Registered Windows Scheduled Task '$TaskName' at $ScheduleTime daily (StartWhenAvailable=True)." -ForegroundColor Green
Write-Host "     Command: $ExecutePath $ArgumentStr"
