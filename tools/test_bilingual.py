"""验证双字幕排版：不依赖截屏，直接把 overlay 的画布内容导出为图片。

思路：用真实 SubtitleOverlay 渲染，然后用 Tk 的 canvas.postscript 导出，
这样拿到的是画布真实内容，不受桌面窗口遮挡影响。
"""
import os
import sys
import tkinter as tk

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)

from app.config import Config  # noqa: E402
from app.overlay import SubtitleOverlay  # noqa: E402


def main():
    cfg = Config()
    cfg.font_size_zh = 26
    cfg.max_lines = 3
    cfg.bg_opacity = 1.0
    print(f"中文 {cfg.font_size_zh}px / 英文 {cfg.font_size_en}px → "
          f"{'双字幕' if cfg.font_size_en > 0 else '仅中文'}")

    root = tk.Tk()
    ov = SubtitleOverlay(cfg, root)
    ov.quit_app = lambda: root.destroy()
    ov.toggle_english = lambda: None

    ov.push("所以，这基本上就是整个系统的运作方式。",
            "So this is basically how the whole system works.")
    ov.push("今天我们要讨论三种不同的机器翻译方法。",
            "We are going to talk about three different approaches to machine translation.")
    ov.push("其结果至少令人惊讶。", "The results were surprising, to say the least.")

    # 强制同步渲染（_tick 是 after 异步的，直接调用避免时序问题）
    for _ in range(3):
        ov._render()
        root.update_idletasks()
        root.update()

    # 直接从画布取所有 item 的 bbox 和文字属性
    c = ov.canvas
    print(f"\n画布 {ov.w}x{ov.h}")
    items = c.find_all()
    print(f"画布元素 {len(items)} 个\n")

    texts = []
    for i in items:
        if c.type(i) != "text":
            continue
        bbox = c.bbox(i)
        txt = c.itemcget(i, "text")
        font = c.itemcget(i, "font")
        fill = c.itemcget(i, "fill")
        texts.append((bbox[1], bbox[3] - bbox[1], txt, font, fill))

    # 按 y 从上到下排序（bbox 顶部）
    texts.sort(key=lambda t: t[0])
    print("文字行（从上到下）：")
    for top, h, txt, font, fill in texts:
        short = txt[:34] + ("…" if len(txt) > 34 else "")
        print(f"  y={top:3d} h={h:2d} fill={fill:8s} font={font[:26]:26s} {short}")

    # 校验：相邻两行应是「英文在上、中文在下」
    if len(texts) < 2:
        print("\n[失败] 没有渲染出文字，无法校验")
        root.destroy()
        return 1

    print("\n配对检查（原文在上，译文在下）：")
    ok = True
    pairs = 0
    for k in range(0, len(texts) - 1, 2):
        top_a, h_a, txt_a, font_a, fill_a = texts[k]
        top_b, h_b, txt_b, font_b, fill_b = texts[k + 1]
        a_is_en = any(ch.isascii() and ch.isalpha() for ch in txt_a)
        b_is_zh = any("\u4e00" <= ch <= "\u9fff" for ch in txt_b)
        good = a_is_en and b_is_zh and top_a < top_b
        ok = ok and good
        pairs += 1
        print(f"  [{'OK ' if good else 'BAD'}] #{pairs} "
              f"上=「{txt_a[:26]}」 下=「{txt_b[:26]}」")

    print("\n结论:", "双字幕排版正确（英文在上、中文在下）" if ok else "排版有问题")
    root.destroy()
    return 0 if ok else 1


if __name__ == "__main__":
    main()
