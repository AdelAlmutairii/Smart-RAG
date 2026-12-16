@echo off
rem Starts the app: double-click this file. It looks for a suitable Python; start.py does the rest.
setlocal
title Data Management RAG
cd /d "%~dp0"

if not exist start.py (
  echo The app's other files are not here. If you opened this from inside the ZIP file,
  echo right-click the ZIP file, choose "Extract All", and start the app from the new folder.
  goto finish
)

echo Looking for Python...
set "PYTHON="
call :try py
call :try python
call :try py -3.14
call :try py -3.13
call :try py -3.12
if not defined PYTHON (
  echo This app needs Python 3.12, 3.13 or 3.14. Install 3.14 in the 64-bit version from
  echo https://www.python.org/downloads/windows/ and double-click this file again.
  goto finish
)
%PYTHON% start.py %*

:finish
echo.
pause
exit /b

:try
if not defined PYTHON %* start.py --check >nul 2>nul && set "PYTHON=%*"
exit /b
