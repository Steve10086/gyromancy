@echo off
setlocal
title Gyromancy WI-30 Vector Template Editor

rem Usage:
rem   start-topo-vector-editor.bat
rem   start-topo-vector-editor.bat "build\topo_vector_templates\user"
rem   start-topo-vector-editor.bat "build\topo_vector_templates\user" 8772
rem
rem First argument  = template library directory (JSON vector templates only).
rem Second argument = localhost port (default 8771).
rem Default library = build\topo_vector_templates\user.
rem Samples under build\topo_vector_templates\samples are read-only reference.
rem Output is always build\topo_vector_editor.
rem Set WI30_NO_BROWSER=1 to skip opening a browser (automation/testing).

for %%I in ("%~dp0..") do set "ROOT=%%~fI"
cd /d "%ROOT%"
set "PYTHON=%ROOT%\venv\Scripts\python.exe"
set "SERVER=%ROOT%\tools\topo_vector_editor_server.py"
set "TEMPLATES=build\topo_vector_templates\user"
set "OUT=build\topo_vector_editor"
set "PORT=8771"
if not "%~1"=="" set "TEMPLATES=%~1"
if not "%~2"=="" set "PORT=%~2"

echo === Gyromancy WI-30/WI-32 Vector Template Editor ===
echo Usage:
echo   start-topo-vector-editor.bat
echo   start-topo-vector-editor.bat "build\topo_vector_templates\user"
echo   start-topo-vector-editor.bat "build\topo_vector_templates\user" 8772
echo Default library: build\topo_vector_templates\user
echo Samples: build\topo_vector_templates\samples (read-only reference)
echo.

if not exist "%PYTHON%" goto :python_missing
if not exist "%SERVER%" goto :server_missing

set "WI30_PORT=%PORT%"
powershell -NoProfile -Command "if ($env:WI30_PORT -notmatch '^[0-9]+$') { exit 1 }; $p=[int]$env:WI30_PORT; if ($p -lt 1 -or $p -gt 65535) { exit 1 }"
if errorlevel 1 goto :bad_port

echo Root:      %ROOT%
echo Templates: %TEMPLATES%
echo Output:    %OUT%
echo URL:       http://127.0.0.1:%PORT%/
echo.
echo Starting localhost-only editor. Keep this window open; closing it stops the server.
echo CPU only. No GPU/training. JSON vector templates only; no image input.
echo.

if not "%WI30_NO_BROWSER%"=="1" start "" /b powershell -NoProfile -WindowStyle Hidden -Command "$u='http://127.0.0.1:%PORT%/'; for($i=0;$i -lt 40;$i++){ try { $r=Invoke-WebRequest -UseBasicParsing -Uri $u -TimeoutSec 1; if($r.StatusCode -eq 200){ Start-Process $u; break } } catch {}; Start-Sleep -Milliseconds 250 }"

"%PYTHON%" "%SERVER%" --templates "%TEMPLATES%" --out "%OUT%" --port %PORT% --no-browser
set "EXIT_CODE=%ERRORLEVEL%"

if not "%EXIT_CODE%"=="0" (
  echo.
  echo The vector template editor stopped with exit code %EXIT_CODE%.
  echo If this was a port conflict, rerun with a different second argument, e.g.:
  echo   start-topo-vector-editor.bat "%TEMPLATES%" 8772
  pause
)
endlocal & exit /b %EXIT_CODE%

:python_missing
echo ERROR: Python virtual environment not found:
echo   %PYTHON%
echo Create the repository venv first, then rerun this launcher.
pause
endlocal & exit /b 1

:server_missing
echo ERROR: editor server not found:
echo   %SERVER%
pause
endlocal & exit /b 1

:bad_port
echo ERROR: invalid port "%PORT%". Use an integer from 1 to 65535.
pause
endlocal & exit /b 1
