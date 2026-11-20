"""生成双字幕效果预览图（不依赖截屏，避免窗口遮挡干扰）。

从真实 SubtitleOverlay 的画布元素读取文字、字体、颜色、位置，
用 PIL 按同样布局重绘，输出到 tools/preview_bilingual.png。
"""
import os
import sys
import tkinter as tk

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)

from app.config import Config  # noqa: E402
from app.overlay import SubtitleOverlay  # noqa: E402

DEMO = [
    ("所以，这基本上就是整个系统的运作方式。",
     "So this is basically how the whole system works."),
    ("今天我们要讨论三种不同的机器翻译方法。",
     "We are going to talk about three different approaches to machine translation."),
    ("其结果至少令人惊讶。",
     "The results were surprising, to say the least."),
]


def main():
    cfg = Config()
    cfg.font_size_zh = 26
    cfg.max_lines = 3
    cfg.bg_opacity = 0.9

    root = tk.Tk()
    ov = SubtitleOverlay(cfg, root)
    ov.quit_app = lambda: root.destroy()
    ov.toggle_english = lambda: None
    for zh, en in DEMO:
        ov.push(zh, en)
    for _ in range(3):
        ov._render()
        root.update_idletasks()
        root.update()

    W, H = ov.w, ov.h
    c = ov.canvas

    from PIL import Image, ImageDraw, ImageFont

    def load_font(size, bold=False):
        cands = [
            r"C:\Windows\Fonts\msyhbd.ttc" if bold else r"C:\Windows\Fonts\msyh.ttc",
            r"C:\Windows\Fonts\msyhbd.ttf" if bold else r"C:\Windows\Fonts\msyh.ttf",
            r"C:\Windows\Fonts\simhei.ttf",
        ]
        for p in cands:
            if os.path.exists(p):
                try:
                    return ImageFont.truetype(p, size)
                except Exception:
                    continue
        return ImageFont.load_default()

    img = Image.new("RGB", (W, H), (255, 255, 255))
    d = ImageDraw.Draw(img, "RGBA")

    # 底板（模拟真实圆角面板）
    d.rounded_rectangle([4, 4, W - 4, H - 4], radius=16, fill=(11, 11, 13))

    for i in c.find_all():
        if c.type(i) != "text":
            continue
        bbox = c.bbox(i)
        txt = c.itemcget(i, "text")
        fill = c.itemcget(i, "fill")
        fspec = c.itemcget(i, "font")
        # 解析 font: {family} size [bold]
        parts = fspec.replace("{", "").replace("}", "").split()
        try:
            size = int(parts[-2] if parts[-1].lower() == "bold" else parts[-1])
        except Exception:
            size = 20
        bold = "bold" in fspec.lower()

        rgb = tuple(int(fill.lstrip("#")[j:j + 2], 16) for j in (0, 2, 4))
        font = load_font(size, bold)

        # anchor="s"：bbox 底边对齐，文字水平居中
        cx = (bbox[0] + bbox[2]) // 2
        bottom = bbox[3]
        tb = d.textbbox((0, 0), txt, font=font)
        tw, th = tb[2] - tb[0], tb[3] - tb[1]
        d.text((cx - tw // 2, bottom - th - tb[1]), txt, font=font, fill=rgb)

    # 叠到模拟视频画面上
    bgw, bgh = 1280, 720
    bg = Image.new("RGB", (bgw, bgh))
    db = ImageDraw.Draw(bg)
    for y in range(bgh):
        t = y / bgh
        db.line([(0, y), (bgw, y)],
                fill=(int(20 + 42 * t), int(26 + 52 * t), int(44 + 62 * t)))
    db.rectangle([0, int(bgh * 0.66), bgw, bgh], fill=(8, 10, 16))
    db.ellipse([bgw * 0.08, bgh * 0.12, bgw * 0.46, bgh * 0.56], fill=(58, 78, 118))
    db.ellipse([bgw * 0.54, bgh * 0.10, bgw * 0.92, bgh * 0.50], fill=(118, 68, 88))

    alpha = img.convert("RGBA")
    px = alpha.load()
    # 让面板半透明（模拟 bg_opacity）
    a_val = int(255 * cfg.bg_opacity)
    for yy in range(H):
        for xx in range(W):
            r, g, b, a = px[xx, yy]
            if (r, g, b) == (11, 11, 13):
                px[xx, yy] = (r, g, b, a_val)

    ox = (bgw - W) // 2
    oy = bgh - 90 - H
    bg.paste(alpha, (ox, oy), alpha)

    out1 = os.path.join(BASE, "tools", "preview_bilingual.png")
    bg.save(out1)
    img.save(os.path.join(BASE, "tools", "overlay_bilingual.png"))
    print("saved", out1, bg.size)
    root.destroy()


if __name__ == "__main__":
    main()
