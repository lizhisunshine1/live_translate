"""无边框、置顶、半透明、可点击穿透的悬浮字幕窗。

实现要点：
- tkinter 无边框窗口 + 圆角面板（用 Canvas 画圆角矩形）
- WS_EX_TOOLWINDOW：不出现在任务栏
- WS_EX_TRANSPARENT：鼠标点击穿透（字幕不挡播放器操作），可开关
- 置顶用 Win32 SetWindowPos，配合计时器每 1s 重申一次，
  防止被全屏视频播放器顶掉
- 字幕随时间淡出，避免旧字幕一直挂着
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import time
import tkinter as tk
from collections import deque

user32 = ctypes.windll.user32

GWL_EXSTYLE = -20
WS_EX_LAYERED = 0x00080000
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_TRANSPARENT = 0x00000020
WS_EX_NOACTIVATE = 0x08000000
HWND_TOPMOST = -1
SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOACTIVATE = 0x0010
SWP_SHOWWINDOW = 0x0040

MOD_ALT = 0x0001
MOD_CONTROL = 0x0002


class SubtitleOverlay:
    def __init__(self, cfg, root: tk.Tk):
        self.cfg = cfg
        self.root = root
        self.lines: deque[dict] = deque(maxlen=cfg.max_lines)
        # 默认关闭穿透，方便首次使用右键调菜单；确认位置后用热键开启
        self.click_through = False

        root.overrideredirect(True)
        root.attributes("-topmost", True)
        try:
            root.attributes("-alpha", cfg.bg_opacity)
        except Exception:
            pass
        root.configure(bg="#000000")

        sw = root.winfo_screenwidth()
        sh = root.winfo_screenheight()

        # 先置空手动尺寸，下面按优先级决定
        self._user_w = None
        self._user_h = None

        # 尺寸优先级：记住的用户尺寸 > 配置的固定像素 > 屏幕比例
        saved = self._load_remembered_size() if cfg.remember_window_size else None
        if saved:
            self.w, self.h = saved
        elif cfg.width_px > 0:
            self.w = cfg.width_px
            self.h = cfg.height_px if cfg.height_px > 0 else 150
        else:
            self.w = int(sw * cfg.width_ratio)
            self.h = cfg.height_px if cfg.height_px > 0 else 150

        # 记住的尺寸视为"手动尺寸"，避免被内容高度自动覆盖
        if saved:
            self._user_w, self._user_h = self.w, self.h
        elif cfg.height_px > 0:
            self._user_h = self.h

        # 文本可用宽度（左右各留 34px 内边距）；测量与绘制必须用同一个值
        self.pad_x = 34
        self.text_width = self.w - self.pad_x * 2
        x = (sw - self.w) // 2
        y = sh - cfg.bottom_margin - self.h
        root.geometry(f"{self.w}x{self.h}+{x}+{y}")

        self.canvas = tk.Canvas(root, width=self.w, height=self.h,
                                bg="#000000", highlightthickness=0, bd=0)
        self.canvas.pack(fill="both", expand=True)

        self._apply_win32_style()
        self._build_fonts()

        # 拖动 / 缩放
        self.canvas.bind("<Button-1>", self._on_press)
        self.canvas.bind("<B1-Motion>", self._on_drag)
        self.canvas.bind("<ButtonRelease-1>", self._on_release)
        self.canvas.bind("<Motion>", self._on_motion)
        self.canvas.bind("<MouseWheel>", self._on_wheel)
        self.canvas.bind("<Button-3>", self._on_right_click)

        self._drag_off = None
        # 缩放状态：edge 是命中的边（如 "se" 右下角），_resize0 记录起始几何
        self._edge = None
        self._resize0 = None
        # 用户手动拖过的尺寸（None = 跟随内容自动宽度/高度）
        self._user_w = None
        self._user_h = None
        self._dirty = True
        self._last_os_topmost = 0.0
        self._hidden = False

        self._tick()
        self._keep_topmost()
        self._register_hotkeys()

    # ------------------------------------------------------------ 全局热键
    def _register_hotkeys(self):
        """注册全局热键：Ctrl+Alt+S 开关穿透，Ctrl+Alt+H 隐藏/显示，Ctrl+Alt+↑↓ 调字号。

        用 RegisterHotKey + 轮询，避免额外依赖。
        穿透模式下窗口收不到鼠标事件，所以必须靠全局热键切回来。
        """
        try:
            user32.RegisterHotKey(None, 0xA001, MOD_CONTROL | MOD_ALT, 0x53)  # S
            user32.RegisterHotKey(None, 0xA002, MOD_CONTROL | MOD_ALT, 0x48)  # H
            user32.RegisterHotKey(None, 0xA003, MOD_CONTROL | MOD_ALT, 0x26)  # Up
            user32.RegisterHotKey(None, 0xA004, MOD_CONTROL | MOD_ALT, 0x28)  # Down
            self._hotkey_ok = True
        except Exception:
            self._hotkey_ok = False
        self.root.after(120, self._poll_hotkeys)

    def _poll_hotkeys(self):
        if self._hotkey_ok:
            msg = wt.MSG()
            # 取完所有待处理热键消息
            while user32.PeekMessageW(ctypes.byref(msg), None, 0x0312, 0x0312, 1):
                hid = msg.wParam
                if hid == 0xA001:
                    self.set_click_through(not self.click_through)
                elif hid == 0xA002:
                    self.toggle()
                elif hid == 0xA003:
                    self.refont(2)
                elif hid == 0xA004:
                    self.refont(-2)
        self.root.after(120, self._poll_hotkeys)

    # ------------------------------------------------------------ Win32
    def _hwnd(self):
        return user32.GetParent(self.root.winfo_id()) or self.root.winfo_id()

    def _apply_win32_style(self):
        hwnd = self._hwnd()
        style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
        # 注意：不要手动加 WS_EX_LAYERED，否则会覆盖 tkinter -alpha 的分层属性
        style |= WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE
        if self.click_through:
            style |= WS_EX_TRANSPARENT
        else:
            style &= ~WS_EX_TRANSPARENT
        user32.SetWindowLongW(hwnd, GWL_EXSTYLE, style)

    def set_click_through(self, on: bool):
        self.click_through = on
        self._apply_win32_style()

    # ------------------------------------------------------------ 尺寸记忆
    def _size_file(self) -> str:
        """记住尺寸的小文件，放在用户目录下（不污染程序目录）。"""
        import os
        base = os.path.join(os.path.expanduser("~"), ".en2zh_live_subs")
        try:
            os.makedirs(base, exist_ok=True)
        except Exception:
            return ""
        return os.path.join(base, "window.json")

    def _load_remembered_size(self):
        import json
        import os
        p = self._size_file()
        if not p or not os.path.exists(p):
            return None
        try:
            with open(p, encoding="utf-8") as f:
                d = json.load(f)
            w, h = int(d.get("w", 0)), int(d.get("h", 0))
            if 200 <= w <= 4000 and 60 <= h <= 2000:
                return (w, h)
        except Exception:
            pass
        return None

    def _save_remembered_size(self):
        if not self.cfg.remember_window_size:
            return
        import json
        p = self._size_file()
        if not p:
            return
        try:
            with open(p, "w", encoding="utf-8") as f:
                json.dump({"w": self.w, "h": self.h}, f)
        except Exception:
            pass

    def _build_fonts(self):
        fam = self.cfg.font_family
        self.f_zh = (fam, self.cfg.font_size_zh, "bold")
        self.f_en = (fam, max(10, self.cfg.font_size_en))
        self.f_status = (fam, max(11, int(self.cfg.font_size_zh * 0.62)))

    def refont(self, dz: int = 0):
        self.cfg.font_size_zh = max(12, min(64, self.cfg.font_size_zh + dz))
        self._build_fonts()
        # 字号变了，之前手动拖的高度可能装不下，恢复自动高度
        self._user_h = None
        self._dirty = True

    def reset_size(self):
        """恢复成按内容自动适配的尺寸（取消手动拖拽的大小）。"""
        import os
        self._user_w = None
        self._user_h = None
        self.w = int(self.root.winfo_screenwidth() * self.cfg.width_ratio)
        self.text_width = max(60, self.w - self.pad_x * 2)
        # 位置保持不动，只改尺寸
        x = self.root.winfo_x()
        y = self.root.winfo_y()
        self.canvas.configure(width=self.w)
        self.root.geometry(f"{self.w}x{self.h}+{x}+{y}")
        self._dirty = True
        self._render()
        # 清掉记住的尺寸，下次启动回到默认
        try:
            p = self._size_file()
            if p and os.path.exists(p):
                os.remove(p)
        except Exception:
            pass

    def _keep_topmost(self):
        now = time.monotonic()
        if now - self._last_os_topmost > 1.0 and not self._hidden:
            self._last_os_topmost = now
            try:
                user32.SetWindowPos(self._hwnd(), HWND_TOPMOST, 0, 0, 0, 0,
                                    SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE | SWP_SHOWWINDOW)
            except Exception:
                pass
        self.root.after(1000, self._keep_topmost)

    # ------------------------------------------------------------ 交互
    # 边缘判定阈值默认值（像素）；实际取 cfg.resize_edge_px
    EDGE_PX = 10

    @property
    def edge_px(self) -> int:
        return max(3, int(getattr(self.cfg, "resize_edge_px", self.EDGE_PX)))

    # 各边对应的鼠标光标
    _CURSORS = {
        "n": "sb_v_double_arrow", "s": "sb_v_double_arrow",
        "e": "sb_h_double_arrow", "w": "sb_h_double_arrow",
        "ne": "size_ne_sw", "sw": "size_ne_sw",
        "nw": "size_nw_se", "se": "size_nw_se",
    }

    def _hit_edge(self, x: int, y: int) -> str | None:
        """判断鼠标在窗口的哪条边/哪个角上。

        x,y 是相对画布的坐标；返回 "n"/"s"/"e"/"w"/"ne"/... 或 None。

        注意：窗口贴近屏幕边缘时，那条边可能已经贴到屏幕外，
        鼠标点不到。这种情况下用户可以按住 Alt 拖动来移动窗口
        （见 _on_press），或先拖离边缘。
        """
        W, H = self.w, self.h
        t = self.edge_px
        left = x <= t
        right = x >= W - t
        top = y <= t
        bottom = y >= H - t

        # 角优先于边
        if top and left:
            return "nw"
        if top and right:
            return "ne"
        if bottom and left:
            return "sw"
        if bottom and right:
            return "se"
        if top:
            return "n"
        if bottom:
            return "s"
        if left:
            return "w"
        if right:
            return "e"
        return None

    def _force_move(self) -> bool:
        """Alt 键按下时，强制进入「移动窗口」模式。

        用途：窗口贴到屏幕边缘后，那条边的缩放热区点不到了，
        或者窗口几乎占满宽度，中间没有空白可拖。
        按住 Alt 后任意位置拖都是移动，能先把窗口挪开再调尺寸。
        """
        try:
            import win32api
            return bool(win32api.GetAsyncKeyState(0x12) & 0x8000)  # VK_MENU(Alt)
        except Exception:
            return False

    def _on_motion(self, e):
        """悬停时把光标变成缩放箭头，让用户知道这里能拖。"""
        if self._edge:      # 正在缩放，别改光标
            return
        # 记录按钮 hover 高亮
        on_btn = self._hit_record_btn(e.x, e.y)
        if on_btn != getattr(self, "_recbtn_hot", False):
            self._recbtn_hot = on_btn
            try:
                self._draw_record_btn()
            except Exception:
                pass
        if on_btn:
            try:
                self.canvas.configure(cursor="hand2")
            except Exception:
                pass
            self._hover_edge = None
            return
        edge = self._hit_edge(e.x, e.y)
        try:
            self.canvas.configure(cursor=self._CURSORS.get(edge, ""))
        except Exception:
            pass
        self._hover_edge = edge

    def _on_press(self, e):
        # 记录按钮优先（它压在右侧缩放热区上，必须先判）
        if self._hit_record_btn(e.x, e.y):
            self._drag_off = None
            self._edge = None
            return

        # Alt + 拖动 = 强制移动窗口（窗口贴边、点不到缩放热区时的退路）
        if self._force_move():
            self._edge = None
            self._drag_off = (e.x_root - self.root.winfo_x(),
                              e.y_root - self.root.winfo_y())
            try:
                self.canvas.configure(cursor="fleur")
            except Exception:
                pass
            return

        edge = self._hit_edge(e.x, e.y)
        if edge:
            # 命中边缘 -> 进入缩放模式
            self._edge = edge
            self._resize0 = {
                "x": self.root.winfo_x(), "y": self.root.winfo_y(),
                "w": self.w, "h": self.h,
                "mx": e.x_root, "my": e.y_root,
            }
            self._drag_off = None
            return
        # 否则是拖动移动
        self._drag_off = (e.x_root - self.root.winfo_x(), e.y_root - self.root.winfo_y())

    def _on_drag(self, e):
        if self._edge:
            self._do_resize(e)
            return
        if not self._drag_off:
            return
        x = e.x_root - self._drag_off[0]
        y = e.y_root - self._drag_off[1]
        self.root.geometry(f"+{x}+{y}")

    def _do_resize(self, e):
        """按拖拽的边调整窗口尺寸。"""
        r0 = self._resize0
        if not r0:
            return
        dx = e.x_root - r0["mx"]
        dy = e.y_root - r0["my"]
        edge = self._edge
        W, H, X, Y = r0["w"], r0["h"], r0["x"], r0["y"]

        min_w, min_h = 200, 60
        # 左右
        if "e" in edge:
            W = max(min_w, r0["w"] + dx)
        if "w" in edge:
            new_w = max(min_w, r0["w"] - dx)
            X = r0["x"] + (r0["w"] - new_w)
            W = new_w
        # 上下
        if "s" in edge:
            H = max(min_h, r0["h"] + dy)
        if "n" in edge:
            new_h = max(min_h, r0["h"] - dy)
            Y = r0["y"] + (r0["h"] - new_h)
            H = new_h

        # 上限不超过屏幕
        W = min(W, self.root.winfo_screenwidth())
        H = min(H, self.root.winfo_screenheight())

        self.w, self.h = W, H
        self._user_w, self._user_h = W, H
        self.text_width = max(60, W - self.pad_x * 2)
        self.canvas.configure(width=W, height=H)
        self.root.geometry(f"{W}x{H}+{X}+{Y}")
        self._dirty = True
        self._render()

    def _on_release(self, e):
        # 记录按钮：按下时没进入拖动/缩放，且抬起仍在按钮上 => 算一次点击
        if self._drag_off is None and self._edge is None \
                and self._hit_record_btn(e.x, e.y):
            self.open_records()
            return
        if self._edge:
            self._edge = None
            self._resize0 = None
            try:
                self.canvas.configure(cursor="")
            except Exception:
                pass
            # 松手后记住尺寸，下次启动沿用
            self._save_remembered_size()
        self._drag_off = None

    def open_records(self):
        """打开记录浏览窗口（实现由 main.py 注入到 self.show_records）。"""
        fn = getattr(self, "show_records", None)
        if fn is None:
            try:
                self.push("记录窗口未启用", "")
            except Exception:
                pass
            return
        try:
            fn()
        except Exception as e:
            try:
                self.push(f"记录窗口打开失败：{e}", "")
            except Exception:
                pass

    def _on_wheel(self, e):
        self.refont(2 if e.delta > 0 else -2)

    def _on_right_click(self, e):
        from .menu import show_context_menu
        show_context_menu(self, e.x_root, e.y_root)

    # ------------------------------------------------------------ 字幕
    def push(self, zh: str, en: str = "", idx: int | None = None,
             final: bool = True):
        """新增一条字幕。

        final=False 表示这是「只有英文」的中间态：先显示原文，
        等翻译好了再由 update_zh() 用同一个 idx 原地补上中文。

        idx 已存在时**原地更新那一行**，不新增——碎片合并成完整句
        走的就是这条路（不能出现「碎片一行、完整句又一行」）。
        """
        # 真实字幕到了，清掉启动状态提示
        if self.lines and any(l.get("status") for l in self.lines):
            self.lines.clear()

        if idx is not None:
            for ln in reversed(self.lines):
                if ln.get("idx") == idx:
                    ln["zh"] = zh or ln.get("zh", "")
                    if en:
                        ln["en"] = en
                    ln["final"] = final
                    ln["t"] = time.monotonic()
                    self._redraw_now()
                    if self._hidden:
                        self.show()
                    return

        self.lines.append({"zh": zh, "en": en, "t": time.monotonic(),
                           "idx": idx, "final": final})
        self._redraw_now()
        if self._hidden:
            self.show()

    def update_zh(self, idx: int | None, zh: str, en: str = "",
                  final: bool = True):
        """把译文补到已存在的同 idx 那一条上（原地更新，不新增行）。

        找不到对应 idx（比如该行已过期被清掉）时退化成新增一条，
        保证译文不会丢。
        """
        if idx is not None:
            for ln in reversed(self.lines):
                if ln.get("idx") == idx:
                    ln["zh"] = zh
                    if en:
                        ln["en"] = en
                    ln["final"] = final
                    # 补译文时刷新计时，让这条重新"变新"、亮度恢复
                    ln["t"] = time.monotonic()
                    self._redraw_now()
                    if self._hidden:
                        self.show()
                    return
        # 没找到 -> 当成新的一条
        self.push(zh, en, idx=idx, final=final)

    def _redraw_now(self):
        """立即重绘。用户最在意「出字快不快」，不该白等 _tick 的 180ms。"""
        self._dirty = True
        try:
            self._render()
            self._dirty = False
        except Exception:
            pass

    def set_status(self, msg: str, force: bool = False):
        """在字幕条上显示一行状态提示（启动进度用）。有字幕到来后自动让位。

        force=True 时无视当前是否有字幕，直接覆盖显示——用于「没收到声音」
        这类必须让用户立刻看见的诊断信息，不能被字幕挤掉。
        """
        if self.lines and not force:
            return
        self.lines.clear()
        self.lines.append({"zh": msg, "en": "", "t": time.monotonic(), "status": True})
        self._dirty = True
        if self._hidden:
            self.show()

    def clear(self):
        self.lines.clear()
        self._dirty = True

    def show(self):
        if self._hidden:
            self._hidden = False
            self.root.deiconify()
            self.root.attributes("-topmost", True)
            self._dirty = True

    def hide(self):
        if not self._hidden:
            self._hidden = True
            self.root.withdraw()

    def toggle(self):
        self.hide() if not self._hidden else self.show()

    # ------------------------------------------------------------ 绘制
    def _tick(self):
        now = time.monotonic()
        # 过期行移除（状态行不自动消失）
        # 注意不能只看 lines[0]：状态行可能排在最前面，
        # 那样后面已过期的字幕就永远清不掉了（会在屏幕上越堆越多）。
        ttl = self.cfg.line_ttl_sec
        keep = deque((ln for ln in self.lines
                      if ln.get("status") or (now - ln["t"]) <= ttl),
                     maxlen=self.lines.maxlen)
        if len(keep) != len(self.lines):
            self.lines = keep
            self._dirty = True
        if self._dirty:
            self._render()
            self._dirty = False
        self.root.after(180, self._tick)

    def _measure(self, text: str, font) -> int:
        """测量文本在「实际绘制宽度」下换行后的高度。"""
        try:
            tmp = self.canvas.create_text(0, -1000, text=text, font=font,
                                          width=self.text_width,
                                          anchor="nw", justify="center")
            bbox = self.canvas.bbox(tmp)
            self.canvas.delete(tmp)
            if bbox:
                return max(1, bbox[3] - bbox[1])
        except Exception:
            pass
        return self.cfg.font_size_zh + 8

    def _reserve_zh_height(self) -> int:
        """给「还没翻译出来」的行预留一段中文高度。

        取一个典型单行中文来量，而不是空字符串（空串量不出行高）。
        目的只是让窗口尺寸提前到位，避免中文补进来时窗口变高、
        把上方英文顶得跳动。中文实际换行成两行时窗口会再长一点，
        但那种情况本来就需要更大空间，可接受。
        """
        ck = getattr(self, "_zh_reserve_cache", None)
        if ck is not None:
            return ck
        # 用与正文同字号的一行字来量真实行高
        sample = "字幕中文行高基准"
        h = self._measure(sample, self.f_zh) + 3   # +3 与「英文/中文」间距一致
        self._zh_reserve_cache = h
        return h

    def _resize_keep_bottom(self, W: int, H: int, old_h: int):
        """改变窗口尺寸时保持底边不动（向上或向下生长）。

        为什么需要：Windows 下 `geometry("WxH")` 只改尺寸、不动左上角，
        所以窗口贴在屏幕底部时，一旦内容变多把高度撑大，窗口就会往下溢出
        屏幕，用户看不到最后一行。
        这里把「底边」当作锚点：新 y = 旧 y + (旧高 - 新高)。
        再夹一下不要超出屏幕顶部。
        """
        try:
            x = self.root.winfo_x()
            y = self.root.winfo_y()
            sh = self.root.winfo_screenheight()
            new_y = y + (old_h - H)
            if new_y < 0:
                new_y = 0
            if new_y + H > sh:
                new_y = max(0, sh - H)
            self.root.geometry(f"{W}x{H}+{x}+{new_y}")
        except Exception:
            try:
                self.root.geometry(f"{W}x{H}")
            except Exception:
                pass

    def _render(self):
        c = self.canvas
        c.delete("all")
        c.configure(bg="#000000")
        W = self.w
        pad_y, gap = 18, 9

        items = list(self.lines)
        if not items:
            # 没有字幕时窗口不参与显示，避免挡住画面。
            # 但这里必须和「用户以为程序没了」区分开：
            # 采集/状态类提示走的是 self.lines（status=True），不会被清空，
            # 所以真正需要用户看到的信息仍然可见；只有确认空闲时才淡出。
            self.root.attributes("-alpha", 0.01)
            return
        self.root.attributes("-alpha", self.cfg.bg_opacity)

        # 精确测量每一行（中文行 + 可选英文行）
        heights = []
        for it in items:
            if it.get("status"):
                heights.append(self._measure(it["zh"], self.f_status))
                continue
            h = 0
            if it.get("zh"):
                h += self._measure(it["zh"], self.f_zh)
            if self.cfg.font_size_en and it.get("en"):
                if h:                     # 有中文时，英文叠在中文上方要留间距
                    h += self._measure(it["en"], self.f_en) + 3
                else:
                    # 只有英文（译文还没到）：**预留出一行中文的高度**，
                    # 让窗口一次就长到最终尺寸。否则中文补进来的瞬间窗口变高，
                    # 英文会被整体顶上去，正在看的原文跳动一下，很晃眼。
                    # 用固定的中文行高做预留（不猜测译文长度），
                    # 中文补上后一般正好填满这段空隙。
                    reserve = self._reserve_zh_height()
                    h = self._measure(it["en"], self.f_en) + reserve
            heights.append(max(1, h))

        total = sum(heights) + gap * (len(items) - 1) + pad_y * 2
        if self._user_h is not None:
            # 用户手动拖过高度：以用户的为准，内容超了就压缩行距不改变窗口
            H = self._user_h
        else:
            H = max(70, min(total, 480))
        # 关键：先把窗口尺寸定下来，再用新的 H 排版。
        # 高度变化时必须带位置一起设置，否则当窗口贴着屏幕底部时，
        # 变高会往下溢出屏幕（Windows 保持左上角不动）。
        # 这里按「底边不动、向上生长」处理：用户把字幕放在底部时视觉最稳。
        if H != self.h:
            old_h = self.h
            self.h = H
            self.canvas.configure(height=H)
            self._resize_keep_bottom(W, H, old_h)
        self.canvas.configure(width=W, height=H)

        # 圆角深色面板
        self._round_rect(4, 4, W - 4, H - 4, 16, fill="#0b0b0d", outline="")

        # 从下往上排，最新一行在最下面
        y = H - pad_y
        last_i = len(items) - 1
        for i in range(last_i, -1, -1):
            it = items[i]
            hh = heights[i]

            # 状态提示行：灰色、不带渐隐
            if it.get("status"):
                c.create_text(W // 2, y, text=it["zh"], font=self.f_status,
                              fill="#8a8a92", anchor="s", justify="center",
                              width=self.text_width)
                y -= hh + gap
                continue

            age = time.monotonic() - it["t"]
            newest = (i == last_i)
            # 旧行渐隐：越老越暗
            fade = max(0.0, 1.0 - max(0.0, age - 3.0) / max(1.0, self.cfg.line_ttl_sec - 3.0))
            lvl = 255 if newest else int(255 * (0.42 + 0.50 * fade))
            zh_fill = f"#{lvl:02x}{lvl:02x}{lvl:02x}"
            # 英文原文是双字幕的主体之一，亮度接近中文（略暗一点点以示层级）
            en_lvl = max(60, int(lvl * 0.88))
            en_fill = f"#{en_lvl:02x}{en_lvl:02x}{en_lvl:02x}"

            # 双字幕：英文原文在上、中文译文在下。
            # 用 anchor="s" 时 y 是文字底边，所以先画中文（贴底），
            # 再把英文放到中文上方，顺序不能反。
            #
            # 只有英文（译文还没到）时，英文画在「预留的中文空隙之上」——
            # 也就是它将来配上中文时所在的位置。这样中文补进来时，
            # 英文**一个像素都不会动**，只是下方空隙里填入了译文。
            zh_text = it.get("zh") or ""
            en_text = it.get("en") or ""
            show_en = bool(self.cfg.font_size_en and en_text)

            if zh_text:
                zh_h = self._measure(zh_text, self.f_zh)
                c.create_text(W // 2, y, text=zh_text, font=self.f_zh,
                              fill=zh_fill, anchor="s", justify="center",
                              width=self.text_width)
                if show_en:
                    c.create_text(W // 2, y - zh_h - 3, text=en_text,
                                  font=self.f_en, fill=en_fill, anchor="s",
                                  justify="center", width=self.text_width)
            elif show_en:
                # 译文未到：英文占主位（用中文那套亮度），底边抬到预留空隙之上，
                # 正好落在「有中文时英文该在的位置」——英文原地不动。
                reserve = self._reserve_zh_height()
                en_baseline = y - reserve
                c.create_text(W // 2, en_baseline, text=en_text,
                              font=self.f_en, fill=zh_fill, anchor="s",
                              justify="center", width=self.text_width)
                # 预留空隙里放个极淡的「…」表示正在翻译，
                # 位置就在将来中文会出现的地方，避免用户以为不翻了
                c.create_text(W // 2, y, text="…", font=self.f_zh,
                              fill="#5a5a62", anchor="s", justify="center")

            y -= hh + gap

        self._draw_record_btn()

    # ------------------------------------------------------------ 记录按钮
    # 右上角的小按钮，点开记录浏览窗口。做成半透明、平时不抢眼，
    # 鼠标移上去才变亮——毕竟它是辅助功能，不该干扰看字幕。
    def _draw_record_btn(self):
        c = self.canvas
        c.delete("recbtn")
        if not getattr(self.cfg, "show_record_btn", True):
            return
        W = self.w
        bx, by = W - 30, 26
        hot = getattr(self, "_recbtn_hot", False)
        fill = "#3a3a46" if hot else "#22222a"
        self.canvas.create_oval(
            bx - 12, by - 12, bx + 12, by + 12,
            fill=fill, outline="#4a4a58", width=1, tags="recbtn")
        # 三条横线 = 列表图标
        for i, dy in enumerate((-4, 0, 4)):
            self.canvas.create_line(
                bx - 6, by + dy, bx + 6, by + dy,
                fill="#d8d8de" if hot else "#9a9aa4", width=1.6,
                tags="recbtn")
        self._recbtn_bbox = (bx - 12, by - 12, bx + 12, by + 12)

    def _hit_record_btn(self, x: int, y: int) -> bool:
        bb = getattr(self, "_recbtn_bbox", None)
        if not bb:
            return False
        return bb[0] <= x <= bb[2] and bb[1] <= y <= bb[3]

    def _round_rect(self, x1, y1, x2, y2, r, **kw):
        pts = [
            x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r, x2, y2 - r,
            x2, y2, x2 - r, y2, x1 + r, y2, x1, y2, x1, y2 - r,
            x1, y1 + r, x1, y1,
        ]
        return self.canvas.create_polygon(pts, smooth=True, **kw)
