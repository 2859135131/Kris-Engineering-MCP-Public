@echo off
setlocal
set "PYTHONUTF8=1"
set "PYTHONUNBUFFERED=1"
"%~dp0.venv\Scripts\python.exe" "%~dp0server.py"
