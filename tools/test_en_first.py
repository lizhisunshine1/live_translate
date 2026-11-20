"""测试「两段式上屏」：英文先出、中文原地补齐。

这是实时模式的核心体验改进，回归时最容易坏，所以单独固化：
  1. 中间态（final=False）只显示英文，不新增多余空行
  2. 同一 idx 再次推送 = 原地更新，不新增行（碎片合并靠这个）
  3. 中文补齐后行数不变，英文在上、中文在下
  4. 不同 idx 正常新增行
  5. 原行被 TTL 清掉后，晚到的译文退化为新增（不丢内容）
"""
from __future__ import annotations

import os
import sys
import time
import tkinter as tk

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.config import Config          # noqa: E402
from app.overlay import SubtitleOverlay  # noqa: E402

fails: list[str] = []


def check(name: str, cond: bool, extra: str = "") -> None:
    print(f"  {'[OK]  ' if cond else '[失败]'} {name}" + (f"  {extra}" if extra else ""))
    if not cond:
        fails.append(name)


def main() -> int:
    cfg = Config()
    root = tk.Tk()
    ov = SubtitleOverlay(cfg, root)

    def pump(sec: float = 0.3) -> None:
        t0 = time.time()
        while time.time() - t0 < sec:
            root.update()
            time.sleep(0.02)

    def texts() -> list[str]:
        return [ov.canvas.itemcget(i, "text") for i in ov.canvas.find_all()
                if ov.canvas.type(i) == "text"]

    pump(0.5)
    print("1. 中间态：只有英文时也能正常显示")
    ov.push("", "So this is basically how the whole system works.",
            idx=0, final=False)
    pump()
    check("新增 1 行", len(ov.lines) == 1, f"实际 {len(ov.lines)}")
    t = texts()
    check("屏幕上有英文", any("whole system" in x for x in t), str(t[:2]))
    check("窗口可见", root.attributes("-alpha") > 0.5,
          f"alpha={root.attributes('-alpha')}")
    h1 = ov.h

    print("\n2. 同 idx 再推 = 原地更新（碎片合并）")
    ov.push("", "So this is basically how the whole system works. "
                "And look how cute I am.", idx=0, final=False)
    pump()
    check("行数仍为 1", len(ov.lines) == 1, f"实际 {len(ov.lines)}")
    check("英文已换成完整句", any("how cute" in x for x in texts()))

    print("\n3. 补中文：行数不变，英文在上、中文在下")
    en_full = "So this is basically how the whole system works. And look how cute I am."
    ov.update_zh(0, "所以，这基本上就是整个系统的运作方式。看看我多可爱。", en_full)
    pump()
    check("行数仍为 1", len(ov.lines) == 1, f"实际 {len(ov.lines)}")
    t = texts()
    zh_y = [ov.canvas.coords(i)[1] for i in ov.canvas.find_all()
            if ov.canvas.type(i) == "text"
            and"所以" in ov.canvas.itemcget(i, "text")]
    en_y = [ov.canvas.coords(i)[1] for i in ov.canvas.find_all()
            if ov.canvas.type(i) == "text"
            and "whole system" in ov.canvas.itemcget(i, "text")]
    check("中文在下（y 更大）", bool(zh_y) and bool(en_y) and zh_y[0] > en_y[0],
          f"zh_y={zh_y} en_y={en_y}")
    check("窗口因中文变高", ov.h > h1, f"{h1} -> {ov.h}")

    print("\n4. 不同 idx 正常新增")
    ov.push("", "This is a brand new sentence.", idx=1, final=False)
    pump()
    check("行数为 2", len(ov.lines) == 2, f"实际 {len(ov.lines)}")

    print("\n5. 重复推同一 idx 幂等")
    before = len(ov.lines)
    ov.push("", "This is a brand new sentence.", idx=1, final=False)
    pump()
    check("行数不变", len(ov.lines) == before,
          f"{before} -> {len(ov.lines)}")

    print("\n6. 原行被 TTL 清掉后，译文退化为新增（不丢内容）")
    ov.clear()
    pump()
    cfg.line_ttl_sec = 0.4
    ov.push("", "Gone too soon.", idx=99, final=False)
    pump(1.2)
    check("已过期清空", len(ov.lines) == 0, f"实际 {len(ov.lines)}")
    ov.update_zh(99, "消失得太快。", "Gone too soon.")
    pump()
    check("译文作为新行出现", len(ov.lines) == 1
          and any("消失得太快" in x for x in texts()))

    root.destroy()

    print("\n" + "=" * 58)
    if fails:
        print(f"有 {len(fails)} 项失败：")
        for f in fails:
            print("  -", f)
        return 1
    print("结论: 两段式上屏行为全部正确（英文先出、中文原地补齐）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
