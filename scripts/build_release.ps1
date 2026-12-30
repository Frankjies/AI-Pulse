# Build Portable Windows Release Package (dist\AI-Pulse-win-x64.zip) via PyInstaller
# Run from repo root:
#   powershell -ExecutionPolicy Bypass -File .\scripts\build_release.ps1

param(
    [switch]$SkipTests,
    [switch]$SkipSmokeTest,
    [string]$Version = ""
)

$ErrorActionPreference = "Stop"

$ProjectDir = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
Set-Location $ProjectDir

# Locate Python interpreter (.venv first, then system PATH)
$PythonExe = Join-Path $ProjectDir ".venv\Scripts\python.exe"
if (-not (Test-Path $PythonExe)) {
    $CmdPython = Get-Command python -All -ErrorAction SilentlyContinue |
        Where-Object { $_.Source -and $_.Source -notlike "*\WindowsApps\*" } |
        Select-Object -First 1
    if (-not $CmdPython) {
        throw "Python interpreter not found in '.venv\Scripts\python.exe' or system PATH."
    }
    $PythonExe = $CmdPython.Source
}

Write-Host "[INFO] Project root : $ProjectDir" -ForegroundColor Cyan
Write-Host "[INFO] Python       : $PythonExe" -ForegroundColor Cyan

# Step 1: Run automated test suite
if (-not $SkipTests) {
    Write-Host "[STEP 1/6] Running pytest suite..." -ForegroundColor Yellow
    & $PythonExe -m pytest -v tests
    if ($LASTEXITCODE -ne 0) {
        throw "pytest failed with exit code $LASTEXITCODE; aborting release build."
    }
} else {
    Write-Host "[STEP 1/6] Skipping pytest (-SkipTests specified)." -ForegroundColor DarkYellow
}

# Step 2: Ensure multi-size application icon exists
$IconPath = Join-Path $ProjectDir "assets\ai_pulse.ico"
if (-not (Test-Path $IconPath)) {
    Write-Host "[STEP 2/6] Generating assets\ai_pulse.ico..." -ForegroundColor Yellow
    & $PythonExe (Join-Path $ProjectDir "scripts\generate_icon.py")
    if ($LASTEXITCODE -ne 0) {
        throw "Failed to generate application icon."
    }
} else {
    Write-Host "[STEP 2/6] Using existing icon: $IconPath" -ForegroundColor Green
}

# Verify PyInstaller availability
& $PythonExe -m PyInstaller --version | Out-Null
if ($LASTEXITCODE -ne 0) {
    throw "PyInstaller is not installed. Install it via: `"$PythonExe`" -m pip install pyinstaller"
}

# Step 3: Clean previous build/dist output and run PyInstaller (--onedir portable)
$DistDir = Join-Path $ProjectDir "dist"
$BuildDir = Join-Path $ProjectDir "build"
$AppDistDir = Join-Path $DistDir "AI-Pulse"
$ZipName = "AI-Pulse-win-x64.zip"
if (-not [string]::IsNullOrWhiteSpace($Version)) {
    $SafeVer = $Version -replace "[^A-Za-z0-9._-]", ""
    if (-not [string]::IsNullOrWhiteSpace($SafeVer)) {
        $ZipName = "AI-Pulse-$SafeVer-win-x64.zip"
    }
}
$ZipPath = Join-Path $DistDir $ZipName

if (Test-Path $AppDistDir) {
    Remove-Item -Path $AppDistDir -Recurse -Force
}
if (Test-Path $BuildDir) {
    Remove-Item -Path $BuildDir -Recurse -Force
}
if (Test-Path $ZipPath) {
    Remove-Item -Path $ZipPath -Force
}
New-Item -ItemType Directory -Path $BuildDir -Force | Out-Null

Write-Host "[STEP 3/6] Building portable AI-Pulse.exe via PyInstaller (--onedir)..." -ForegroundColor Yellow

$PyInstallerArgs = @(
    "-m", "PyInstaller",
    "--noconfirm",
    "--clean",
    "--onedir",
    "--windowed",
    "--name", "AI-Pulse",
    "--paths", $ProjectDir,
    "--specpath", $BuildDir,
    "--icon", $IconPath,
    "--add-data", "$(Join-Path $ProjectDir 'config\watchlist.yaml');config",
    "--add-data", "$(Join-Path $ProjectDir 'config\tier1_labs.yaml');config",
    "--add-data", "$(Join-Path $ProjectDir 'config\feeds.yaml');config",
    "--add-data", "$(Join-Path $ProjectDir 'config\settings.example.yaml');config",
    "--add-data", "$(Join-Path $ProjectDir 'assets\ai_pulse_logo.png');assets",
    "--add-data", "$(Join-Path $ProjectDir 'assets\ai_pulse.ico');assets",
    "--add-data", "$(Join-Path $ProjectDir 'backend\static');backend\static",
    "--collect-all", "webview",
    "--collect-all", "pythonnet",
    "--collect-all", "clr_loader",
    "--hidden-import", "clr",
    "--collect-submodules", "uvicorn",
    "--collect-data", "certifi",
    "--hidden-import", "socksio",
    "--hidden-import", "pystray._win32",
    "--hidden-import", "winotify",
    "--collect-submodules", "backend",
    (Join-Path $ProjectDir "backend\main.py")
)

& $PythonExe @PyInstallerArgs
if ($LASTEXITCODE -ne 0) {
    throw "PyInstaller failed with exit code $LASTEXITCODE."
}

# Step 4: Assemble portable layout (hot-editable static UI, clean config templates, .portable marker)
Write-Host "[STEP 4/6] Preparing portable layout (static UI, clean config templates, .portable)..." -ForegroundColor Yellow

$OutStaticDir = Join-Path $AppDistDir "static"
$OutConfigDir = Join-Path $AppDistDir "config"
New-Item -ItemType Directory -Path $OutStaticDir -Force | Out-Null
New-Item -ItemType Directory -Path $OutConfigDir -Force | Out-Null

# External hot-editable UI (overrides bundled backend/static/index.html automatically)
Copy-Item -Path (Join-Path $ProjectDir "backend\static\*") -Destination $OutStaticDir -Recurse -Force

# Clean public config templates ONLY (never copy local config\settings.yaml secrets!)
$CleanConfigs = @(
    "watchlist.yaml",
    "tier1_labs.yaml",
    "feeds.yaml",
    "settings.example.yaml"
)
foreach ($CfgFile in $CleanConfigs) {
    $SrcCfg = Join-Path $ProjectDir "config\$CfgFile"
    if (Test-Path $SrcCfg) {
        Copy-Item -Path $SrcCfg -Destination (Join-Path $OutConfigDir $CfgFile) -Force
    }
}

# Defensive check: never ship local secrets or runtime DB inside release package
$ForbiddenSecret = Join-Path $OutConfigDir "settings.yaml"
if (Test-Path $ForbiddenSecret) {
    Remove-Item -Path $ForbiddenSecret -Force
}

# Portable marker instructs backend\config.py to keep config/ & data/ beside AI-Pulse.exe
$PortableMarker = Join-Path $AppDistDir ".portable"
Set-Content -Path $PortableMarker -Value "AI Pulse Portable Mode Marker" -Encoding UTF8

# Include README / LICENSE if present
foreach ($DocFile in @("README.md", "LICENSE")) {
    $SrcDoc = Join-Path $ProjectDir $DocFile
    if (Test-Path $SrcDoc) {
        Copy-Item -Path $SrcDoc -Destination (Join-Path $AppDistDir $DocFile) -Force
    }
}

# Step 5: Post-build smoke test in an isolated temporary copy (keeps dist\AI-Pulse\data 100% clean)
if (-not $SkipSmokeTest) {
    Write-Host "[STEP 5/6] Running post-build smoke test on frozen AI-Pulse.exe..." -ForegroundColor Yellow

    $Listener = [System.Net.Sockets.TcpListener]::new([System.Net.IPAddress]::Loopback, 0)
    try {
        $Listener.Start()
        $FreePort = $Listener.LocalEndpoint.Port
    } finally {
        $Listener.Stop()
    }

    $SmokeAppDir = Join-Path $BuildDir "smoke_app"
    if (Test-Path $SmokeAppDir) {
        Remove-Item -Path $SmokeAppDir -Recurse -Force
    }
    Copy-Item -Path $AppDistDir -Destination $SmokeAppDir -Recurse -Force

    $SmokeExe = Join-Path $SmokeAppDir "AI-Pulse.exe"
    if (-not (Test-Path $SmokeExe)) {
        throw "Smoke test binary not found: $SmokeExe"
    }

    $SmokeProc = $null
    try {
        $SmokeProc = Start-Process `
            -FilePath $SmokeExe `
            -ArgumentList @("--serve", "--port", "$FreePort") `
            -WorkingDirectory $SmokeAppDir `
            -PassThru `
            -WindowStyle Hidden

        $StatusUrl = "http://127.0.0.1:$FreePort/api/system/status"
        $Deadline = (Get-Date).AddSeconds(25)
        $SmokeOk = $false
        $LastError = ""

        while ((Get-Date) -lt $Deadline) {
            if ($SmokeProc.HasExited) {
                throw "Smoke test process exited early with code $($SmokeProc.ExitCode)."
            }
            try {
                $Req = [System.Net.WebRequest]::Create($StatusUrl)
                $Req.Method = "GET"
                $Req.Timeout = 2000
                $Req.Proxy = [System.Net.GlobalProxySelection]::GetEmptyWebProxy()
                $Resp = $Req.GetResponse()
                try {
                    $StatusCode = [int]$Resp.StatusCode
                    $Reader = New-Object System.IO.StreamReader($Resp.GetResponseStream(), [System.Text.Encoding]::UTF8)
                    try {
                        $Body = $Reader.ReadToEnd()
                    } finally {
                        $Reader.Dispose()
                    }
                    if ($StatusCode -eq 200 -and $Body -match "version") {
                        $Parsed = $Body | ConvertFrom-Json
                        $ReportedVersion = if ($Parsed.app_version) {
                            $Parsed.app_version
                        } elseif ($Parsed.version) {
                            $Parsed.version
                        } else {
                            ""
                        }
                        if (-not [string]::IsNullOrWhiteSpace([string]$ReportedVersion)) {
                            Write-Host "[OK] Smoke test passed: $StatusUrl (HTTP 200, version=$ReportedVersion)" -ForegroundColor Green
                            $SmokeOk = $true
                            break
                        }
                    }
                    $LastError = "Unexpected status/body (HTTP $StatusCode): $Body"
                } finally {
                    $Resp.Close()
                }
            } catch {
                $LastError = $_.Exception.Message
            }
            Start-Sleep -Milliseconds 500
        }

        if (-not $SmokeOk) {
            $SmokeLog = Join-Path $SmokeAppDir "data\logs\desktop.log"
            if (Test-Path $SmokeLog) {
                Write-Host "--- Smoke test desktop.log tail ---" -ForegroundColor DarkYellow
                Get-Content -Path $SmokeLog -Tail 40 | Write-Host
            }
            throw "Smoke test failed for $StatusUrl within 25s. Last error: $LastError"
        }
    } catch {
        $SmokeLog = Join-Path $SmokeAppDir "data\logs\desktop.log"
        if (Test-Path $SmokeLog) {
            Write-Host "--- Smoke test desktop.log tail ---" -ForegroundColor DarkYellow
            Get-Content -Path $SmokeLog -Tail 40 | Write-Host
        }
        throw
    } finally {
        if ($SmokeProc -and -not $SmokeProc.HasExited) {
            Stop-Process -Id $SmokeProc.Id -Force -ErrorAction SilentlyContinue
            try {
                $SmokeProc.WaitForExit(5000) | Out-Null
            } catch {}
        }
        if (Test-Path $SmokeAppDir) {
            Remove-Item -Path $SmokeAppDir -Recurse -Force -ErrorAction SilentlyContinue
        }
    }
} else {
    Write-Host "[STEP 5/6] Skipping post-build smoke test (-SkipSmokeTest specified)." -ForegroundColor DarkYellow
}

# Defensive check: never ship generated data/ (ai_pulse.db, logs/, etc.) inside release archive
$AccidentalDataDir = Join-Path $AppDistDir "data"
if (Test-Path $AccidentalDataDir) {
    Remove-Item -Path $AccidentalDataDir -Recurse -Force
}

Write-Host "[STEP 6/6] Creating release archive: $ZipPath" -ForegroundColor Yellow
Compress-Archive -Path $AppDistDir -DestinationPath $ZipPath -CompressionLevel Optimal -Force

$ZipInfo = Get-Item $ZipPath
$ZipSizeMB = [Math]::Round($ZipInfo.Length / 1MB, 2)
Write-Host "[OK] Portable release ready: $ZipPath ($ZipSizeMB MB)" -ForegroundColor Green
