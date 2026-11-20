@echo off
setlocal enabledelayedexpansion
cd /d "%~dp0"

rem ---------------------------------------------------------------
rem  IMPORTANT: keep this file pure ASCII with CRLF line endings.
rem  cmd.exe parses .bat files byte-by-byte using the OEM codepage,
rem  so UTF-8 Chinese text here gets mangled before "chcp" takes
rem  effect (that is why the old version printed garbage like
rem  "'ho' is not recognized"). All Chinese messages are printed
rem  by Python instead.
rem ---------------------------------------------------------------

chcp 65001 >nul 2>&1

set "PYEXE="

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
