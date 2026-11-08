@echo off
setlocal EnableExtensions
title Highlight Studio - setup
cd /d "%~dp0"
echo ===============================================
echo   Highlight Studio - one-time setup
echo ===============================================
echo.

call :findpy
if not defined PY (
  echo [1/3] Python not found - installing Python 3.12...
  winget install -e --id Python.Python.3.12 --accept-source-agreements --accept-package-agreements
  call :findpy
)
if not defined PY goto nopython
echo [1/3] Using Python: "%PY%"
"%PY%" -c "import tkinter" >nul 2>nul
if errorlevel 1 goto notk
> "%~dp0python_path.txt" echo %PY%

where ffmpeg >nul 2>nul
if errorlevel 1 goto getffmpeg
echo [2/3] FFmpeg is installed.
goto speech

:getffmpeg
echo [2/3] Installing FFmpeg...
winget install -e --id Gyan.FFmpeg --accept-source-agreements --accept-package-agreements

:speech
echo [3/3] Installing speech recognition - about 1 GB, a few minutes...
"%PY%" -m pip install --upgrade pip >nul 2>nul
"%PY%" -m pip install --upgrade faster-whisper nvidia-cublas-cu12 "nvidia-cudnn-cu12==9.*"
if errorlevel 1 goto piperror
echo.
echo All set! Double-click "Highlight Studio.bat" to start.
echo If FFmpeg was just installed and the app can't find it, restart your PC once.
pause
exit /b 0

:nopython
echo.
echo Couldn't find Python, even after trying to install it.
echo Install it from https://www.python.org/downloads/ and tick
echo "Add python.exe to PATH" on the first screen, then run Setup.bat again.
pause
exit /b 1

:notk
echo.
echo This Python is missing a part the app needs - tkinter.
echo Re-run the Python installer, choose Modify, and tick "tcl/tk and IDLE".
pause
exit /b 1

:piperror
echo.
echo Installing speech recognition failed - see the messages above.
echo The app still works without it: untick "Spoken keywords".
pause
exit /b 1

rem ---- Find a real Python - not the Microsoft Store placeholder ----
:findpy
set "PY="
for %%v in (3.12 3.13 3.11) do if not defined PY for /f "delims=" %%i in ('py -%%v -c "import sys;print(sys.executable)" 2^>nul') do set "PY=%%i"
if not defined PY for /f "delims=" %%i in ('python -c "import sys;print(sys.executable)" 2^>nul') do set "PY=%%i"
if not defined PY for %%d in ("%LOCALAPPDATA%\Programs\Python\Python312" "%LOCALAPPDATA%\Programs\Python\Python313" "%LOCALAPPDATA%\Programs\Python\Python311" "%ProgramFiles%\Python312" "%ProgramFiles%\Python313") do if not defined PY if exist "%%~d\python.exe" set "PY=%%~d\python.exe"
exit /b 0
