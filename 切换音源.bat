@echo off
rem ---------------------------------------------------------------
rem  Audio source picker: system sound / microphone / both.
rem  Double-click this file. No command line argument needed.
rem  Pure ASCII on purpose (cmd.exe parses .bat by OEM codepage).
rem ---------------------------------------------------------------
chcp 65001 >nul 2>&1
cd /d "%~dp0"

set "PYEXE="
if exist "C:/Program Files/Python311/python.exe" set "PYEXE=C:/Program Files\Python311\python.exe"
if not defined PYEXE if exist "C:/Program Files/Python312/python.exe" set "PYEXE=C:/Program Files\Python312\python.exe"
if not defined PYEXE if exist "C:/Program Files/Python310/python.exe" set "PYEXE=C:/Program Files\Python310\python.exe"
if not defined PYEXE where py >nul 2>&1 && set "PYEXE=py"
if not defined PYEXE where python >nul 2>&1 && set "PYEXE=python"

if not defined PYEXE (
    echo Python not found. Install Python 3.10+ first.
    pause
    exit /b 1
)

"%PYEXE%" tools\pick_source.py %*
set "RC=%ERRORLEVEL%"

echo.
pause
exit /b %RC%
