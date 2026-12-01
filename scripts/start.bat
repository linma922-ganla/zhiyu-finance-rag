@echo off
chcp 65001 >nul
cd /d "%~dp0.."
set PYTHONUTF8=1
set PYTHONIOENCODING=utf-8
rem Prefer the active conda env, then the conventional pytorch_env, then python on PATH.
set "PY=%CONDA_PREFIX%\python.exe"
if exist "%PY%" goto run
set "PY=%USERPROFILE%\.conda\envs\pytorch_env\python.exe"
if exist "%PY%" goto run
set "PY=python"

:run
"%PY%" -m zhiyu_finance %*
