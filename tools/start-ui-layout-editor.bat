@echo off
setlocal
title Gyromancy UI Layout Editor

cd /d "%~dp0.."
set "SERVER=%~dp0ui-layout-editor-server.py"
set "PYTHON="

where py >nul 2>nul
if not errorlevel 1 (
    py -3 --version >nul 2>nul
    if not errorlevel 1 set "PYTHON=py -3"
)

if not defined PYTHON (
    where python >nul 2>nul
    if not errorlevel 1 (
        python --version >nul 2>nul
        if not errorlevel 1 set "PYTHON=python"
    )
)

rem Codex desktop bundles Python separately from the system Python installation.
if not defined PYTHON if exist "%USERPROFILE%\.cache\codex-runtimes\codex-primary-runtime\dependencies\python\python.exe" set "PYTHON=%USERPROFILE%\.cache\codex-runtimes\codex-primary-runtime\dependencies\python\python.exe"

if not defined PYTHON goto :python_missing

echo Starting the Gyromancy UI layout editor...
echo Keep this window open while editing. Closing it stops the local server.
echo.
if "%PYTHON%"=="py -3" (
    py -3 "%SERVER%"
) else if "%PYTHON%"=="python" (
    python "%SERVER%"
) else (
    "%PYTHON%" "%SERVER%"
)
set "EXIT_CODE=%ERRORLEVEL%"

if not "%EXIT_CODE%"=="0" (
    echo.
    echo The layout editor stopped with exit code %EXIT_CODE%.
    pause
)
endlocal & exit /b %EXIT_CODE%

:python_missing
echo Python 3 was not found.
echo Install Python 3, or run this launcher from a Codex desktop installation with its bundled Python runtime.
pause
endlocal & exit /b 1
