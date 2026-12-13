"""音源切换菜单：双击「切换音源.bat」运行。

为什么需要这个东西：`--source` 是命令行参数，而双击 .bat 时没法带参数，
所以想换音源只能每次手改文件。这里给一个纯菜单，选一下就直接启动。

用法：
    python tools/pick_source.py            # 交互式选择后启动
    python tools/pick_source.py mic        # 直接按指定音源启动
"""
from __future__ import annotations

import os
import subprocess
import sys

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

SOURCES = [
    ("both", "混听：系统声音 + 麦克风（推荐，默认）",
     "看视频出字幕，自己说话也出字幕，不用来回切"),
    ("loopback", "只听系统声音",
     "只采集电脑正在播放的声音。自己对着麦克风说话不会有字幕"),
    ("mic", "只听麦克风",
     "只采集麦克风。电脑播放的声音不会有字幕"),
]

EXTRA_FLAGS = [
    ("--mt free", "用免 Key 在线翻译（启动快，质量比本地模型好）"),
]


def ask(prompt: str, lo: int, hi: int) -> int:
    while True:
        try:
            raw = input(prompt).strip()
        except (EOFError, KeyboardInterrupt):
            print("\n已取消。")
            sys.exit(130)
        if not raw:
            return lo
        if raw.isdigit() and lo <= int(raw) <= hi:
            return int(raw)
        print(f"  请输入 {lo}~{hi} 之间的数字。")


def choose_source() -> str:
    print()
    print("=" * 58)
    print("  选择音源")
    print("=" * 58)
    for i, (key, title, desc) in enumerate(SOURCES, 1):
        print(f"  {i}. {title}")
        print(f"     {desc}")
    print()
    print("  直接回车 = 1（混听）")
    print()
    idx = ask("  输入序号后回车：", 1, len(SOURCES))
    return SOURCES[idx - 1][0]


def choose_mt() -> str | None:
    print()
    print("=" * 58)
    print("  翻译方式")
    print("=" * 58)
    print("  1. 本地模型（默认，完全离线，启动约 10 秒）")
    print(f"  2. {EXTRA_FLAGS[0][1]}")
    print()
    print("  直接回车 = 1（本地模型）")
    print()
    idx = ask("  输入序号后回车：", 1, 2)
    return None if idx == 1 else EXTRA_FLAGS[0][0]


def main() -> int:
    os.chdir(BASE)

    # 允许直接指定：python tools/pick_source.py mic
    if len(sys.argv) > 1:
        src = sys.argv[1].strip().lower()
        if src not in {s[0] for s in SOURCES}:
            print(f"音源只能是 both / loopback / mic，收到的是：{src}")
            return 2
    else:
        src = choose_source()

    extra = []
    if len(sys.argv) <= 1:
        flag = choose_mt()
        if flag:
            extra = flag.split()

    # 找到 Python 解释器（就是当前这个）
    py = sys.executable or "python"
    cmd = [py, os.path.join(BASE, "main.py"), "--source", src] + extra

    name = {"both": "混听（系统声音 + 麦克风）",
            "loopback": "只听系统声音",
            "mic": "只听麦克风"}[src]
    mt = "免 Key 在线翻译" if extra else "本地模型"
    print()
    print("-" * 58)
    print(f"  音源：{name}")
    print(f"  翻译：{mt}")
    print("  正在启动…（关闭字幕窗口即可退出）")
    print("-" * 58)
    print()

    try:
        return subprocess.call(cmd, cwd=BASE)
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    sys.exit(main() or 0)
