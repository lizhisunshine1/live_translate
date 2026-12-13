@echo off
setlocal enabledelayedexpansion
cd /d "%~dp0"

rem ---------------------------------------------------------------
rem  IMPORTANT: keep this file pure ASCII with CRLF line endings.
rem  cmd.exe parses .bat files byte-by-byte using the OEM codepage,
rem  so UTF-8 Chinese here gets mangled before "chcp" takes effect.
rem  All Chinese messages are printed by Python instead.
rem ---------------------------------------------------------------

chcp 65001 >nul 2>&1

set "PYEXE="

rem 1) Prefer a project-local virtualenv. Installing into the system Python
rem    mixes this project's deps with everything else on the machine, which
rem    is how a broken "tokenizers" once broke startup entirely.
if exist "%~dp0venv\Scripts\python.exe" (
    set "PYEXE=%~dp0venv\Scripts\python.exe"
    goto :found
)
if exist "%~dp0.venv\Scripts\python.exe" (
    set "PYEXE=%~dp0.venv\Scripts\python.exe"
    goto :found
)

rem 2) Fall back to a system-wide interpreter.
if exist "C:\Program Files\Python311\python.exe" (
    set "PYEXE=C:\Program Files\Python311\python.exe"
    goto :found
)
if exist "C:\Program Files\Python312\python.exe" (
    set "PYEXE=C:\Program Files\Python312\python.exe"
    goto :found
)
if exist "C:\Program Files\Python310\python.exe" (
    set "PYEXE=C:\Program Files\Python310\python.exe"
    goto :found
)

where py >nul 2>&1
if not errorlevel 1 (
    set "PYEXE=py"
    goto :found
)
where python >nul 2>&1
if not errorlevel 1 (
    set "PYEXE=python"
    goto :found
)

echo.
echo  [ERROR] Python not found. Install Python 3.10+ and retry.
echo.
pause
exit /b 1

:found
"%PYEXE%" main.py %*
set "RC=%ERRORLEVEL%"

if not "%RC%"=="0" (
    echo.
    echo  [ERROR] Program exited with code %RC%.
    echo  Scroll up for details.
    echo.
    pause
)
exit /b %RC%
