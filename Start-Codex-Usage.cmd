@echo off
setlocal
cd /d "%~dp0"
where pyw.exe >nul 2>nul
if not errorlevel 1 (
  start "" pyw.exe -3 "%~dp0codex_usage.py"
  exit /b
)
where pythonw.exe >nul 2>nul
if not errorlevel 1 (
  start "" pythonw.exe "%~dp0codex_usage.py"
  exit /b
)
where py.exe >nul 2>nul
if errorlevel 1 goto usepython
py -3 "%~dp0codex_usage.py"
goto finished
:usepython
python "%~dp0codex_usage.py"
:finished
if errorlevel 1 (
  echo Could not start. See README.md for setup.
  pause
)
