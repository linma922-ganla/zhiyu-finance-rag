@echo off
setlocal
cd /d "%~dp0.."
set "PYTHONUTF8=1"
set "ZHIYU_WEB_BIND=127.0.0.1"
set "ZHIYU_WEB_MODE=snapshot"
set "ZHIYU_WEB_SYNC=1"
set "PY=%CONDA_PREFIX%\python.exe"
if not exist "%PY%" set "PY=%USERPROFILE%\.conda\envs\pytorch_env\python.exe"
if not exist "%PY%" set "PY=python"
echo Zhiyu Finance - http://127.0.0.1:8000
"%PY%" -m zhiyu_finance.web
if errorlevel 1 pause
