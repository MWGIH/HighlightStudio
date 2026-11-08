@echo off
cd /d "%~dp0"
if not exist "%~dp0python_path.txt" (
  echo Please run Setup.bat first.
  pause
  exit /b 1
)
set /p PY=<"%~dp0python_path.txt"
for %%i in ("%PY%") do set "PYW=%%~dpipythonw.exe"
if exist "%PYW%" (
  start "" "%PYW%" "%~dp0highlight_studio.py"
  exit /b 0
)
"%PY%" "%~dp0highlight_studio.py"
if errorlevel 1 pause
