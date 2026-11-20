"""右键菜单：控制字幕与程序。"""
from __future__ import annotations

import tkinter as tk

from .theme import MENU_BG, MENU_FG, MENU_ACTIVE, MENU_FONT


def show_context_menu(ov, x: int, y: int):
    top = tk.Toplevel(ov.root)
    top.overrideredirect(True)
    top.attributes("-topmost", True)
    top.configure(bg="#2a2a30")

    frame = tk.Frame(top, bg=MENU_BG, padx=2, pady=2)
    frame.pack()

    def item(label, cmd, check=None):
        txt = label
        if check is not None:
            txt = ("✓ " if check() else "   ") + label
        b = tk.Label(frame, text=txt, bg=MENU_BG, fg=MENU_FG, font=MENU_FONT,
                     anchor="w", padx=14, pady=7, cursor="hand2")
        b.pack(fill="x")
        b.bind("<Enter>", lambda e: b.configure(bg=MENU_ACTIVE))
        b.bind("<Leave>", lambda e: b.configure(bg=MENU_BG))
        b.bind("<Button-1>", lambda e: (top.destroy(), cmd()))
        return b

    item("字号 +", lambda: ov.refont(2))
    item("字号 -", lambda: ov.refont(-2))
    item("显示英文原文", ov.toggle_english, check=lambda: ov.cfg.font_size_en > 0)
    item("鼠标点击穿透", lambda: ov.set_click_through(not ov.click_through),
         check=lambda: ov.click_through)
    item("恢复默认大小", ov.reset_size)
    item("清空字幕", ov.clear)

    sep = tk.Frame(frame, bg="#3a3a42", height=1)
    sep.pack(fill="x", pady=4)

    item("隐藏字幕", ov.hide)
    item("退出程序", ov.quit_app)

    top.update_idletasks()
    w, h = top.winfo_reqwidth(), top.winfo_reqheight()
    sw, sh = top.winfo_screenwidth(), top.winfo_screenheight()
    px = min(max(0, x), sw - w - 8)
    py = min(max(0, y), sh - h - 8)
    top.geometry(f"+{px}+{py}")

    top.bind("<FocusOut>", lambda e: top.destroy())
    top.focus_force()
