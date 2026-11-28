@echo off
setlocal EnableDelayedExpansion
title DAKOTA - ENVIRONMENT SETUP & DEPENDENCY INSTALLER
color 0E
chcp 65001 >nul 2>nul
cls

echo ====================================================================
echo.
echo           ██████╗  █████╗ ██╗  ██╗ ██████╗ ████████╗ █████╗ 
echo           ██╔══██╗██╔══██╗██║ ██╔╝██╔═══██╗╚══██╔══╝██╔══██╗
echo           ██║  ██║███████║█████═╝ ██║   ██║   ██║   ███████║
echo           ██║  ██║██╔══██║██╔═██╗ ██║   ██║   ██║   ██╔══██║
echo           ██████╔╝██║  ██║██║ ╚██╗╚██████╔╝   ██║   ██║  ██║
echo           ╚═════╝ ╚═╝  ╚═╝╚═╝  ╚═╝ ╚═════╝    ╚═╝   ╚═╝  ╚═╝
echo.
echo           ENVIRONMENT SETUP & DEPENDENCY INSTALLATION CONTROLLER
echo ====================================================================
echo.

:: 1. LOCATE DAKOTA ROOT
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
    pause
    exit /b 1
)

cd /d "%DAKOTA_ROOT%"
echo [*] Repository Root: "%DAKOTA_ROOT%"
echo.

:: 2. PYTHON VIRTUAL ENVIRONMENT
echo [1/4] Configuring Python Virtual Environment...
set "SYS_PYTHON="
where python >nul 2>nul
if !errorlevel! equ 0 (
    set "SYS_PYTHON=python"
) else (
    echo [ERROR] Python was not found in system PATH.
    echo Please install Python 3.10+ from https://www.python.org and add to PATH.
    pause
    exit /b 1
)

if not exist "%DAKOTA_ROOT%\.venv\Scripts\python.exe" (
    echo   [*] Creating virtual environment in .venv...
    %SYS_PYTHON% -m venv "%DAKOTA_ROOT%\.venv"
    if !errorlevel! neq 0 (
        echo [ERROR] Failed to create .venv virtual environment.
        pause
        exit /b 1
    )
    echo   [OK] Virtual environment created.
) else (
    echo   [*] Verifying existing .venv...
    "%DAKOTA_ROOT%\.venv\Scripts\python.exe" -c "import sys" >nul 2>nul
    if !errorlevel! neq 0 (
        echo   [!] Existing .venv has host path mismatch. Repairing pyvenv.cfg...
        for /f "delims=" %%p in ('where python 2^>nul') do (
            for /f "delims=" %%v in ('%%p -c "import platform; print(platform.python_version())" 2^>nul') do (
                for %%d in ("%%~dpp.") do (
                    set "SYS_PY_DIR=%%~fd"
                    echo home = !SYS_PY_DIR!> "%DAKOTA_ROOT%\.venv\pyvenv.cfg"
                    echo include-system-site-packages = false>> "%DAKOTA_ROOT%\.venv\pyvenv.cfg"
                    echo version = %%v>> "%DAKOTA_ROOT%\.venv\pyvenv.cfg"
                    echo executable = %%p>> "%DAKOTA_ROOT%\.venv\pyvenv.cfg"
                    echo command = %%p -m venv "%DAKOTA_ROOT%\.venv">> "%DAKOTA_ROOT%\.venv\pyvenv.cfg"
                )
            )
        )
    )
    echo   [OK] Virtual environment verified.
)

set "PYTHON_EXE=%DAKOTA_ROOT%\.venv\Scripts\python.exe"

:: 3. PYTHON PACKAGES
echo.
echo [2/4] Installing Python Dependencies from requirements.txt...
"%PYTHON_EXE%" -m pip install --upgrade pip
if exist "%DAKOTA_ROOT%\requirements.txt" (
    "%PYTHON_EXE%" -m pip install -r "%DAKOTA_ROOT%\requirements.txt"
)
if exist "%DAKOTA_ROOT%\requirements_news_social.txt" (
    "%PYTHON_EXE%" -m pip install -r "%DAKOTA_ROOT%\requirements_news_social.txt"
)
echo   [OK] Python dependencies verified.

:: 4. NODE.JS & NPM
echo.
echo [3/4] Verifying Node.js and npm Runtime...
where node >nul 2>nul
if !errorlevel! neq 0 (
    if exist "%LOCALAPPDATA%\Programs\nodejs\node.exe" (
        set "PATH=%LOCALAPPDATA%\Programs\nodejs;!PATH!"
    ) else if exist "C:\Program Files\nodejs\node.exe" (
        set "PATH=C:\Program Files\nodejs;!PATH!"
    ) else if exist "C:\Program Files (x86)\nodejs\node.exe" (
        set "PATH=C:\Program Files (x86)\nodejs;!PATH!"
    )
)

where node >nul 2>nul
if !errorlevel! neq 0 (
    echo   [ERROR] Node.js is not found in PATH!
    echo   Please install Node.js LTS from https://nodejs.org
    pause
    exit /b 1
) else (
    for /f "tokens=*" %%v in ('node -v 2^>nul') do echo   [OK] Node.js Runtime     : %%v
)

:: 5. FRONTEND PACKAGES
echo.
echo [4/4] Installing Frontend NPM Packages...
cd /d "%DAKOTA_ROOT%\frontend"
call npm install
cd /d "%DAKOTA_ROOT%"
echo   [OK] Frontend packages installed.

:: 6. CONFIGURATION
if not exist "%DAKOTA_ROOT%\.env" (
    if exist "%DAKOTA_ROOT%\.env.example" (
        copy "%DAKOTA_ROOT%\.env.example" "%DAKOTA_ROOT%\.env" >nul
        echo   [OK] Created .env from .env.example
    )
)

echo.
echo ====================================================================
echo             DAKOTA SETUP COMPLETED SUCCESSFULLY!
echo ====================================================================
echo.
echo You can now launch Dakota with one click using:
echo   START_DAKOTA.bat
echo.
pause
