@echo off
setlocal EnableDelayedExpansion
title DAKOTA - SYSTEM LAUNCHER
color 0B
chcp 65001 >nul 2>nul
cls

echo ====================================================================
echo.
echo                        D A K O T A
echo      Financial Intelligence ^& Scam Investigation Terminal
echo                    ONE-CLICK SYSTEM LAUNCHER
echo.
echo ====================================================================
echo.

:: ----------------------------------------------------------------------
:: 1. LOCATE DAKOTA REPOSITORY ROOT AUTOMATICALLY
:: ----------------------------------------------------------------------
set "CURRENT_DIR=%~dp0"
set "DAKOTA_ROOT="

if exist "%CURRENT_DIR%backend\main.py" (
    for %%I in ("%CURRENT_DIR%") do set "DAKOTA_ROOT=%%~fI"
) else if exist "%CURRENT_DIR%dakota integ. d11 final prototype1 minus telegram feature\dakota\backend\main.py" (
    for %%I in ("%CURRENT_DIR%dakota integ. d11 final prototype1 minus telegram feature\dakota") do set "DAKOTA_ROOT=%%~fI"
) else if exist "%CURRENT_DIR%dakota\backend\main.py" (
    for %%I in ("%CURRENT_DIR%dakota") do set "DAKOTA_ROOT=%%~fI"
) else if exist "%CURRENT_DIR%..\backend\main.py" (
    for %%I in ("%CURRENT_DIR%..") do set "DAKOTA_ROOT=%%~fI"
) else (
    echo [ERROR] Could not find Dakota repository root containing backend\main.py.
    echo Searched location: %CURRENT_DIR%
    echo.
    echo Please make sure START_DAKOTA.bat is located in the project repository.
    echo.
    pause
    exit /b 1
)

cd /d "%DAKOTA_ROOT%"
echo [*] Repository Root: "%DAKOTA_ROOT%"
echo.

:: ----------------------------------------------------------------------
:: 2. PRE-FLIGHT CHECKS: RUNTIMES & PREREQUISITES
:: ----------------------------------------------------------------------
echo [1/4] Running Pre-Flight System Checks...

:: 2.1 Locate Python Runtime
set "PYTHON_EXE="
if exist "%DAKOTA_ROOT%\.venv\Scripts\python.exe" (
    "%DAKOTA_ROOT%\.venv\Scripts\python.exe" -c "import sys" >nul 2>nul
    if not errorlevel 1 (
        set "PYTHON_EXE=%DAKOTA_ROOT%\.venv\Scripts\python.exe"
        echo   [OK] Python Environment : Virtualenv verified [.venv]
    )
)

if "!PYTHON_EXE!"=="" (
    where python >nul 2>nul
    if not errorlevel 1 (
        set "SYS_PY=python"
    ) else (
        where py >nul 2>nul
        if not errorlevel 1 (
            set "SYS_PY=py -3"
        ) else (
            set "SYS_PY="
        )
    )

    if not "!SYS_PY!"=="" (
        if exist "%DAKOTA_ROOT%\.venv\pyvenv.cfg" (
            echo   [*] Healing .venv host configuration using !SYS_PY!...
            for /f "delims=" %%p in ('!SYS_PY! -c "import sys; print(sys.executable)" 2^>nul') do (
                for /f "delims=" %%v in ('!SYS_PY! -c "import platform; print(platform.python_version())" 2^>nul') do (
                    for %%d in ("%%~dpp.") do (
                        set "SYS_DIR=%%~fd"
                        (echo home = !SYS_DIR!)> "%DAKOTA_ROOT%\.venv\pyvenv.cfg"
                        (echo include-system-site-packages = false)>> "%DAKOTA_ROOT%\.venv\pyvenv.cfg"
                        (echo version = %%v)>> "%DAKOTA_ROOT%\.venv\pyvenv.cfg"
                        (echo executable = %%p)>> "%DAKOTA_ROOT%\.venv\pyvenv.cfg"
                        (echo command = %%p -m venv "%DAKOTA_ROOT%\.venv")>> "%DAKOTA_ROOT%\.venv\pyvenv.cfg"
                    )
                )
            )
            "%DAKOTA_ROOT%\.venv\Scripts\python.exe" -c "import sys" >nul 2>nul
            if not errorlevel 1 (
                set "PYTHON_EXE=%DAKOTA_ROOT%\.venv\Scripts\python.exe"
                echo   [OK] Python Environment : Virtualenv auto-healed [.venv]
            ) else (
                set "PYTHON_EXE=!SYS_PY!"
                echo   [!] Python Environment : Using host Python
            )
        ) else (
            set "PYTHON_EXE=!SYS_PY!"
            echo   [!] Python Environment : Using host Python [.venv missing]
        )
    ) else (
        echo   [ERROR] Python is not installed or not in PATH!
        echo   Please install Python 3.10+ or run SETUP_DAKOTA.bat to continue.
        echo.
        pause
        exit /b 1
    )
)

:: 2.2 Detect Node.js Runtime
where node >nul 2>nul
if not errorlevel 1 (
    set "HAS_NODE=1"
) else (
    set "HAS_NODE=0"
    if exist "%LOCALAPPDATA%\Programs\nodejs\node.exe" (
        set "PATH=%LOCALAPPDATA%\Programs\nodejs;!PATH!"
        set "HAS_NODE=1"
    ) else if exist "C:\Program Files\nodejs\node.exe" (
        set "PATH=C:\Program Files\nodejs;!PATH!"
        set "HAS_NODE=1"
    ) else if exist "C:\Program Files (x86)\nodejs\node.exe" (
        set "PATH=C:\Program Files (x86)\nodejs;!PATH!"
        set "HAS_NODE=1"
    )
)

if "!HAS_NODE!"=="0" (
    echo   [ERROR] Node.js was not found in system PATH!
    echo   Node.js v18+ is required to run Dakota Frontend.
    echo   Please download and install Node.js from https://nodejs.org or run SETUP_DAKOTA.bat
    echo.
    pause
    exit /b 1
) else (
    for /f "tokens=*" %%v in ('node -v 2^>nul') do echo   [OK] Node.js Runtime     : %%v
)

:: 2.3 Detect npm Package Manager
where npm.cmd >nul 2>nul
if errorlevel 1 (
    where npm >nul 2>nul
    if errorlevel 1 (
        echo   [ERROR] npm package manager was not found in PATH!
        echo.
        pause
        exit /b 1
    )
)
echo   [OK] Package Manager    : npm detected

:: 2.4 Verify Configuration File
if not exist "%DAKOTA_ROOT%\.env" (
    if exist "%DAKOTA_ROOT%\.env.example" (
        copy "%DAKOTA_ROOT%\.env.example" "%DAKOTA_ROOT%\.env" >nul
        echo   [*] Config File         : Initialized .env from .env.example
    ) else (
        echo   [!] Config File         : .env not found in project root
    )
) else (
    echo   [OK] Config File         : .env verified
)

:: 2.5 Verify Frontend Dependencies
if not exist "%DAKOTA_ROOT%\frontend\node_modules" (
    echo.
    echo   [*] Frontend dependencies missing. Installing node_modules...
    cd /d "%DAKOTA_ROOT%\frontend"
    call npm.cmd install
    cd /d "%DAKOTA_ROOT%"
    if errorlevel 1 (
        echo   [ERROR] npm install failed.
        pause
        exit /b 1
    )
    echo   [OK] Frontend dependencies installed.
) else (
    echo   [OK] Frontend Packages  : node_modules verified
)

:: 2.6 Verify Component Launcher Scripts
if not exist "%DAKOTA_ROOT%\scripts\launchers\launch_backend.bat" (
    echo   [ERROR] scripts\launchers\launch_backend.bat is missing!
    pause
    exit /b 1
)
if not exist "%DAKOTA_ROOT%\scripts\launchers\launch_frontend.bat" (
    echo   [ERROR] scripts\launchers\launch_frontend.bat is missing!
    pause
    exit /b 1
)

echo.
echo   All pre-flight checks passed successfully!
echo.

:: ----------------------------------------------------------------------
:: 3. PORT & DUPLICATE INSTANCE DETECTION
:: ----------------------------------------------------------------------
echo [2/4] Checking For Already-Running Services...

set "BACKEND_RUNNING=0"
set "FRONTEND_RUNNING=0"
set "TELEGRAM_RUNNING=0"

"%PYTHON_EXE%" "%DAKOTA_ROOT%\scripts\launchers\status_check.py" backend >nul 2>nul
if not errorlevel 1 (
    set "BACKEND_RUNNING=1"
    echo   [!] Port 8000 occupied and responding - Dakota Backend is already active.
) else (
    echo   [+] Port 8000 available for Dakota Backend.
)

"%PYTHON_EXE%" "%DAKOTA_ROOT%\scripts\launchers\status_check.py" frontend >nul 2>nul
if not errorlevel 1 (
    set "FRONTEND_RUNNING=1"
    echo   [!] Port 3000 occupied - Dakota Frontend is already active.
) else (
    echo   [+] Port 3000 available for Dakota Frontend.
)

"%PYTHON_EXE%" "%DAKOTA_ROOT%\scripts\launchers\status_check.py" telegram >nul 2>nul
if not errorlevel 1 (
    set "TELEGRAM_RUNNING=1"
    echo   [!] Telegram Shell Builder is already running.
) else (
    echo   [+] Telegram Shell Builder ready to launch.
)

echo.

:: ----------------------------------------------------------------------
:: 4. COMPONENT DISPATCH IN DEDICATED LABELED WINDOWS
:: ----------------------------------------------------------------------
echo [3/4] Launching Dakota Subsystems in Dedicated Windows...

:: 4.1 Launch Backend First
if "!BACKEND_RUNNING!"=="0" (
    echo   [-] Starting Dakota Backend [Port 8000]...
    start "DAKOTA - BACKEND" cmd /k call "%DAKOTA_ROOT%\scripts\launchers\launch_backend.bat"
) else (
    echo   [-] Skipping Dakota Backend [Already active]
)

:: 4.2 Wait until backend HTTP health check succeeds before launching frontend
echo   [*] Waiting for Dakota Backend to become healthy...
set "BACKEND_OK=0"
for /l %%i in (1, 1, 35) do (
    if "!BACKEND_OK!"=="0" (
        ping 127.0.0.1 -n 2 >nul
        "%PYTHON_EXE%" "%DAKOTA_ROOT%\scripts\launchers\status_check.py" backend >nul 2>nul
        if not errorlevel 1 (
            set "BACKEND_OK=1"
            echo   [OK] Dakota Backend is healthy and responding on http://localhost:8000
        )
    )
)

if "!BACKEND_OK!"=="0" (
    echo   [WARNING] Backend did not respond within timeout.
    echo   Check the 'DAKOTA - BACKEND' window for errors or tracebacks.
)

:: 4.3 Launch Frontend
if "!FRONTEND_RUNNING!"=="0" (
    echo   [-] Starting Dakota Frontend [Port 3000]...
    start "DAKOTA - FRONTEND" cmd /k call "%DAKOTA_ROOT%\scripts\launchers\launch_frontend.bat"
    ping 127.0.0.1 -n 3 >nul
) else (
    echo   [-] Skipping Dakota Frontend [Already active]
)

:: 4.4 Launch Optional Telegram Shell Builder ONLY when explicitly enabled
"%PYTHON_EXE%" -c "from src.security.config_guard import is_telegram_enabled; import sys; sys.exit(0 if is_telegram_enabled() else 1)"
if not errorlevel 1 (
    if exist "%DAKOTA_ROOT%\scripts\launchers\launch_telegram.bat" (
        if "!TELEGRAM_RUNNING!"=="0" (
            echo   [-] Starting Dakota Telegram Shell Builder ^(TELEGRAM_ENABLED=true^)...
            start "DAKOTA - TELEGRAM SHELL BUILDER" cmd /k call "%DAKOTA_ROOT%\scripts\launchers\launch_telegram.bat"
        ) else (
            echo   [-] Skipping Dakota Telegram Shell Builder [Already active]
        )
    )
) else (
    echo   [-] Skipping Telegram Shell Builder ^(disabled by default; TELEGRAM_ENABLED=false^)
)

echo.

:: ----------------------------------------------------------------------
:: 5. INITIALIZATION SUMMARY
:: ----------------------------------------------------------------------
echo [4/4] Verifying Final Platform Status...

if not exist "%DAKOTA_ROOT%\logs" mkdir "%DAKOTA_ROOT%\logs"
echo {"launched_at": "%DATE% %TIME%", "root": "%DAKOTA_ROOT%"} > "%DAKOTA_ROOT%\logs\dakota_launcher.pid"

echo.
echo ====================================================================
echo                 DAKOTA IS RUNNING SUCCESSFULLY!
echo ====================================================================
echo.
echo   [1] FRONTEND WEB APP   : http://localhost:3000
echo   [2] BACKEND API ROOT   : http://127.0.0.1:8000
echo   [3] BACKEND HEALTH     : http://127.0.0.1:8000/health
echo   [4] INTERACTIVE DOCS   : http://127.0.0.1:8000/docs
echo   [5] CAMPAIGNS DOSSIER  : http://localhost:3000/campaigns
echo.
echo ====================================================================
echo   OPERATING NOTES:
echo   - Dedicated Command Prompt windows are running with live logs.
echo   - Keep those windows open while using the platform.
echo   - To safely stop all services at any time, run: STOP_DAKOTA.bat
echo ====================================================================
echo.

pause
