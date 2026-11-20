"""修复 .bat 启动脚本的编码问题。

背景：cmd.exe 解析 .bat 时按系统 OEM 代码页（中文 Windows 是 GBK）逐字节读取，
而 `chcp 65001` 要执行到那一行才生效 —— 此时文件里的中文早已被解析成乱码，
于是出现 `'Program' 不是内部或外部命令`、`'ho' 不是内部或外部命令` 这类报错。

本脚本做两件事：
  1. 把 .bat 里的中文提示全部剥掉，替换成纯 ASCII（中文提示改由 Python 打印）
  2. 把行尾统一成 CRLF

用法：python tools/fix_encoding.py
"""
from __future__ import annotations

import os
import sys

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

BAT_NAMES = ["启动字幕.bat", "start.bat"]

TEMPLATE = r"""@echo off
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
"""


def write_bat(path: str) -> None:
    data = TEMPLATE.replace("\r\n", "\n").replace("\n", "\r\n")
    with open(path, "w", encoding="ascii", newline="") as f:
        f.write(data)


def check(path: str) -> tuple[bool, str]:
    if not os.path.exists(path):
        return False, "不存在"
    d = open(path, "rb").read()
    bad_ascii = sum(1 for b in d if b > 127)
    crlf = d.count(b"\r\n")
    lf = d.count(b"\n")
    problems = []
    if bad_ascii:
        problems.append(f"{bad_ascii} 个非 ASCII 字节（中文会被 cmd 解析成乱码）")
    if crlf != lf:
        problems.append("行尾不是全部 CRLF")
    if d[:3] == b"\xef\xbb\xbf":
        problems.append("带 UTF-8 BOM")
    return (not problems), "; ".join(problems)


def main() -> int:
    print("检查启动脚本编码…\n")
    fixed_any = False
    for name in BAT_NAMES:
        p = os.path.join(BASE, name)
        ok, msg = check(p)
        if ok:
            print(f"  [OK]   {name}")
        else:
            print(f"  [修复] {name}  <- {msg}")
            write_bat(p)
            ok2, msg2 = check(p)
            print(f"         -> {'已修复' if ok2 else '修复失败: ' + msg2}")
            fixed_any = fixed_any or ok2

    print()
    if fixed_any:
        print("修复完成，请重新双击启动脚本。")
    else:
        print("启动脚本编码正常，无需修复。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
