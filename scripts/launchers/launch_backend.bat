@echo off
setlocal EnableDelayedExpansion
title DAKOTA - BACKEND
color 0B
cls

echo ====================================================================
echo                 DAKOTA BACKEND - API SERVER
echo ====================================================================
echo.
echo [*] Component : FastAPI / Uvicorn Server
echo [*] Initializing backend environment...

for %%I in ("%~dp0..\..") do set "DAKOTA_ROOT=%%~fI"

cd /d "%DAKOTA_ROOT%"

set "PYTHONUNBUFFERED=1"
set "PYTHONIOENCODING=utf-8"
set "HF_HUB_DISABLE_SYMLINKS_WARNING=1"
if defined PYTHONPATH (
    set "PYTHONPATH=%DAKOTA_ROOT%;%PYTHONPATH%"
) else (
    set "PYTHONPATH=%DAKOTA_ROOT%"
)

set "PYTHON_EXE="
if exist "%DAKOTA_ROOT%\.venv\Scripts\python.exe" (
    "%DAKOTA_ROOT%\.venv\Scripts\python.exe" -c "import sys" >nul 2>nul
    if not errorlevel 1 (
        set "PYTHON_EXE=%DAKOTA_ROOT%\.venv\Scripts\python.exe"
    )
)
if "!PYTHON_EXE!"=="" (
    where python >nul 2>nul
    if not errorlevel 1 (
        set "PYTHON_EXE=python"
    ) else (
        where py >nul 2>nul
        if not errorlevel 1 (
            set "PYTHON_EXE=py -3"
        )
    )
)

if "!PYTHON_EXE!"=="" (
    echo [ERROR] Python executable not found!
    pause
    exit /b 1
)

echo [*] Config Preflight Check:
"!PYTHON_EXE!" -m src.security.config_guard
echo [*] Using Python: "!PYTHON_EXE!"
echo [*] Working Dir : "%DAKOTA_ROOT%"
echo [*] Binding     : configured host/port/reload via .env (default 127.0.0.1:8000, reload=false)
echo.

"!PYTHON_EXE!" -c "import os, uvicorn; from src.security.config_guard import get_bind_host, is_reload_enabled; h=get_bind_host(); p=int(os.getenv('DAKOTA_PORT','8000') or 8000); r=is_reload_enabled(); print(f'[*] Starting Uvicorn on http://{h}:{p} (reload={r})'); uvicorn.run('backend.main:app', host=h, port=p, reload=r, reload_dirs=['backend','src'] if r else None)"

if errorlevel 1 (
    echo.
    echo ====================================================================
    echo [ERROR] Dakota Backend exited with an error.
    echo Review the traceback above for details.
    echo ====================================================================
)
echo.
echo Window will remain open for debugging. Press any key to exit.
pause >nul
