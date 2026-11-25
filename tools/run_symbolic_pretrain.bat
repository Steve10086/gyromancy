@echo off
rem Starts the symbolic-template pretraining round (see run_symbolic_pretrain.ps1).
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0run_symbolic_pretrain.ps1"
echo.
echo Finished with exit code %ERRORLEVEL%. Log: build\topo_vector_calibration_round11\symbolic_pretrain_run.log
pause
