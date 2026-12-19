@echo off
setlocal
cd /d "%~dp0.."
set "PYTHONUTF8=1"
set "ZHIYU_WEB_BIND=127.0.0.1"
set "PY=python"
if exist ".venv\Scripts\python.exe" set "PY=.venv\Scripts\python.exe"
if defined CONDA_PREFIX if exist "%CONDA_PREFIX%\python.exe" set "PY=%CONDA_PREFIX%\python.exe"
if defined VIRTUAL_ENV if exist "%VIRTUAL_ENV%\Scripts\python.exe" set "PY=%VIRTUAL_ENV%\Scripts\python.exe"
"%PY%" -m zhiyu_finance.web_setup
if errorlevel 1 (
  pause
  exit /b 1
)
