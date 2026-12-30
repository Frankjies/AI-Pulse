@echo off
setlocal EnableExtensions
title AI Pulse Launcher

for %%I in ("%~dp0..") do set "PROJECT_DIR=%%~fI"
set "PORTABLE_EXE=%PROJECT_DIR%\AI-Pulse.exe"
set "PYTHONW=%PROJECT_DIR%\.venv\Scripts\pythonw.exe"
set "PYTHON=%PROJECT_DIR%\.venv\Scripts\python.exe"
set "MAIN_SCRIPT=%PROJECT_DIR%\backend\main.py"

cd /d "%PROJECT_DIR%"

if exist "%PORTABLE_EXE%" (
    start "" /D "%PROJECT_DIR%" "%PORTABLE_EXE%"
    exit /b 0
)

if exist "%PYTHONW%" (
    start "" /D "%PROJECT_DIR%" "%PYTHONW%" "%MAIN_SCRIPT%" --desktop
    exit /b 0
)

if exist "%PYTHON%" (
    "%PYTHON%" "%MAIN_SCRIPT%" --desktop
    exit /b %errorlevel%
)

set "SYS_PYTHONW="
for /f "delims=" %%P in ('where pythonw 2^>nul') do call :check_pythonw "%%~fP"

set "SYS_PYTHON="
for /f "delims=" %%P in ('where python 2^>nul') do call :check_python "%%~fP"

:try_sys_pythonw
if not defined SYS_PYTHONW goto :try_sys_python
set "CHECK_PY="
for %%D in ("%SYS_PYTHONW%") do set "CHECK_PY=%%~dpDpython.exe"
if not exist "%CHECK_PY%" set "CHECK_PY=%SYS_PYTHON%"
if not defined CHECK_PY goto :try_sys_python
if not exist "%CHECK_PY%" goto :try_sys_python
"%CHECK_PY%" -c "import fastapi, uvicorn" >nul 2>&1
if errorlevel 1 goto :try_sys_python
start "" /D "%PROJECT_DIR%" "%SYS_PYTHONW%" "%MAIN_SCRIPT%" --desktop
exit /b 0

:try_sys_python
if not defined SYS_PYTHON goto :setup_help
"%SYS_PYTHON%" -c "import fastapi, uvicorn" >nul 2>&1
if errorlevel 1 goto :setup_help
"%SYS_PYTHON%" "%MAIN_SCRIPT%" --desktop
exit /b %errorlevel%

:setup_help
echo [ERROR] Could not launch AI Pulse.
echo No AI-Pulse.exe, project .venv, or system Python with FastAPI and Uvicorn was found.
echo.
echo Please create a virtual environment and install dependencies first:
echo   cd /d "%PROJECT_DIR%"
echo   python -m venv .venv ^&^& .venv\Scripts\pip install -r requirements.txt
echo.
pause
exit /b 1

:check_pythonw
if defined SYS_PYTHONW exit /b 0
echo "%~1" | findstr /I /C:"\Microsoft\WindowsApps\" >nul
if not errorlevel 1 exit /b 0
set "SYS_PYTHONW=%~1"
exit /b 0

:check_python
if defined SYS_PYTHON exit /b 0
echo "%~1" | findstr /I /C:"\Microsoft\WindowsApps\" >nul
if not errorlevel 1 exit /b 0
set "SYS_PYTHON=%~1"
exit /b 0
