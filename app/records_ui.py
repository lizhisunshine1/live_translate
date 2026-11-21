"""记录浏览窗口：翻看语音/英文/中文记录、标记生词、复习。

界面结构（单窗口，左右分栏）：

    ┌──────────────────────────────────────────────────────┐
    │ [本次] [历史 ▼]            [生词本] [复习]      ✕    │
    ├───────────────────────┬──────────────────────────────┤
    │ 12:03:11              │  生词：anxious               │
    │ I'm a little bit…     │  /ˈæŋkʃəs/  adj. 焦虑的      │
    │ 我有点紧张。          │  [🔊 发音] [标记生词]        │
    │                       │                              │
    │ 12:03:14              │  语境：                      │
    │ And look how cute…    │  …上文…                      │
    │ 而且你看我多可爱呀！  │  I'm a little bit nervous.   │
    │                       │  …下文…                      │
    └───────────────────────┴──────────────────────────────┘

技术选择：
- 纯 tkinter（项目没引入 PyQt，保持一致、零新增依赖）
- 三栏用 PanedWindow 或 grid 固定比例，左侧记录可滚动
- 右侧详情面板平时显示「选中单词」的信息，可一键标为生词
- 深色主题，和悬浮字幕风格统一
"""
from __future__ import annotations

import time
import tkinter as tk
from datetime import datetime
from tkinter import ttk

from .dict import Dictionary
from .records import RecordStore, VocabStore
from .review import due_label, stage_label

# 配色（和 theme.py 一致，深色）
BG = "#15151a"
BG2 = "#1e1e25"
BG3 = "#26262f"
FG = "#e6e6ea"
FG_DIM = "#9a9aa6"
FG_FAINT = "#6a6a76"
ACCENT = "#6ea8fe"
ACCENT2 = "#4a9d6a"
WARN = "#e0a458"
FONT = ("Microsoft YaHei UI", 10)
FONT_S = ("Microsoft YaHei UI", 9)
FONT_L = ("Microsoft YaHei UI", 11, "bold")
FONT_MONO = ("Consolas", 10)


class RecordsWindow:
    """记录窗口。单例：重复点击只把已有窗口提到前面。"""

    _instance: "RecordsWindow | None" = None

    def __init__(self, root: tk.Tk, rec_store: RecordStore,
                 vocab: VocabStore, dictionary: Dictionary,
                 log=None):
        self.rec = rec_store
        self.vocab = vocab
        self.dic = dictionary
        self.log = log or (lambda *_: None)
        self.win: tk.Toplevel | None = None
        self._view_day: str | None = None      # None = 本次会话
        self._rows: list[dict] = []
        self._cur_word = ""
        self._cur_ctx: list[str] = []
        self._cur_ctx_idx = 2
        self._build()
        self.refresh()

    # ---------------------------------------------------------------- 构建
    def _build(self):
        win = tk.Toplevel()
        self.win = win
        win.title("记录 · 语音与翻译")
        win.configure(bg=BG)
        win.geometry("1000x640")
        win.minsize(760, 460)
        # 居中
        win.update_idletasks()
        sw, sh = win.winfo_screenwidth(), win.winfo_screenheight()
        win.geometry(f"1000x640+{(sw-1000)//2}+{max(20,(sh-640)//2-40)}")

        # ---------------- 顶部工具条 ----------------
        bar = tk.Frame(win, bg=BG2, height=46)
        bar.pack(fill="x", side="top")
        bar.pack_propagate(False)

        self.btn_today = self._mk_btn(bar, "本次记录", self.show_today,
                                      accent=True)
        self.btn_today.pack(side="left", padx=(12, 4), pady=9)

        tk.Label(bar, text="历史", bg=BG2, fg=FG_DIM, font=FONT_S).pack(
            side="left", padx=(10, 4))
        self.day_var = tk.StringVar(value="")
        self.day_box = ttk.Combobox(bar, textvariable=self.day_var,
                                    state="readonly", width=14,
                                    font=FONT_S, values=[])
        self.day_box.pack(side="left", pady=9)
        self.day_box.bind("<<ComboboxSelected>>", self._on_day_pick)

        # 右侧按钮
        self.btn_vocab = self._mk_btn(bar, "生词本", self.show_vocab)
        self.btn_vocab.pack(side="right", padx=(4, 12), pady=9)
        self.btn_due = self._mk_btn(bar, "开始复习", self.start_review,
                                    accent=True)
        self.btn_due.pack(side="right", padx=4, pady=9)

        # ---------------- 主体：左右分栏 ----------------
        body = tk.Frame(win, bg=BG)
        body.pack(fill="both", expand=True)

        left = tk.Frame(body, bg=BG)
        left.pack(side="left", fill="both", expand=True)

        right = tk.Frame(body, bg=BG2, width=330)
        right.pack(side="right", fill="y")
        right.pack_propagate(False)

        # 左：记录列表（Canvas + 滚动条，支持自绘行）
        wrap = tk.Frame(left, bg=BG)
        wrap.pack(fill="both", expand=True, padx=(10, 4), pady=(8, 10))
        self.canvas = tk.Canvas(wrap, bg=BG, highlightthickness=0, bd=0)
        vs = ttk.Scrollbar(wrap, orient="vertical", command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=vs.set)
        vs.pack(side="right", fill="y")
        self.canvas.pack(side="left", fill="both", expand=True)

        self.inner = tk.Frame(self.canvas, bg=BG)
        self._inner_id = self.canvas.create_window(
            (0, 0), window=self.inner, anchor="nw")
        self.inner.bind("<Configure>", self._on_inner_config)
        self.canvas.bind("<Configure>", self._on_canvas_config)
        # 滚轮
        self.canvas.bind_all("<MouseWheel>", self._on_wheel, add="+")

        # 右：详情面板
        self._build_detail(right)

        win.protocol("WM_DELETE_WINDOW", self.close)
        win.bind("<Escape>", lambda e: self.close())

    def _build_detail(self, parent):
        pad = dict(padx=16)
        tk.Frame(parent, bg=BG3, height=1).pack(fill="x", pady=(0, 10))

        self.lb_word = tk.Label(parent, text="选中一个单词", bg=BG2, fg=FG,
                                font=("Microsoft YaHei UI", 17, "bold"),
                                anchor="w", justify="left")
        self.lb_word.pack(fill="x", **pad)

        self.lb_phon = tk.Label(parent, text="", bg=BG2, fg=ACCENT,
                                font=FONT_MONO, anchor="w")
        self.lb_phon.pack(fill="x", padx=16)

        self.lb_def = tk.Label(parent, text="在上面的英文里点选单词，\n"
                                           "这里会显示音标和释义。",
                               bg=BG2, fg=FG_DIM, font=FONT,
                               anchor="w", justify="left", wraplength=290)
        self.lb_def.pack(fill="x", **pad, pady=(8, 0))

        # 按钮组
        btns = tk.Frame(parent, bg=BG2)
        btns.pack(fill="x", **pad, pady=(12, 4))
        self.btn_speak = self._mk_btn(btns, "🔊 发音", self._speak,
                                      accent=True, parent_bg=BG2)
        self.btn_speak.pack(side="left")
        self.btn_mark = self._mk_btn(btns, "标记生词", self._mark,
                                     parent_bg=BG2)
        self.btn_mark.pack(side="left", padx=(8, 0))

        self.lb_status = tk.Label(parent, text="", bg=BG2, fg=ACCENT2,
                                  font=FONT_S, anchor="w")
        self.lb_status.pack(fill="x", **pad)

        tk.Frame(parent, bg=BG3, height=1).pack(fill="x", pady=(10, 8),
                                               padx=16)

        tk.Label(parent, text="语境", bg=BG2, fg=FG_DIM, font=FONT_S,
                 anchor="w").pack(fill="x", **pad)
        # 语境文本区（只读）
        self.txt_ctx = tk.Text(parent, bg=BG3, fg=FG, font=FONT_S,
                               wrap="word", height=12, bd=0,
                               highlightthickness=0, padx=10, pady=8,
                               insertbackground=FG)
        self.txt_ctx.pack(fill="both", expand=True, padx=16, pady=(6, 12))
        self.txt_ctx.tag_configure("hl", foreground=ACCENT,
                                   font=("Microsoft YaHei UI", 9, "bold"))
        self.txt_ctx.tag_configure("dim", foreground=FG_FAINT)
        self.txt_ctx.configure(state="disabled")

    def _mk_btn(self, parent, text, cmd, accent=False, parent_bg=BG2):
        bg = ACCENT if accent else BG3
        fg = "#101014" if accent else FG
        b = tk.Label(parent, text=text, bg=bg, fg=fg, font=FONT_S,
                     padx=12, pady=5, cursor="hand2")
        b.bind("<Button-1>", lambda e: cmd())
        b.bind("<Enter>", lambda e: b.configure(
            bg=("#8ab8ff" if accent else "#31313c")))
        b.bind("<Leave>", lambda e: b.configure(bg=bg))
        return b

    # ---------------------------------------------------------------- 滚动
    def _on_inner_config(self, _e=None):
        self.canvas.configure(scrollregion=self.canvas.bbox("all"))

    def _on_canvas_config(self, e):
        self.canvas.itemconfigure(self._inner_id, width=e.width)

    def _on_wheel(self, e):
        if not self.win or not self.win.winfo_exists():
            return
        # 只有鼠标在记录列表上时才滚动列表
        try:
            w = self.win.winfo_containing(e.x_root, e.y_root)
        except Exception:
            return
        if w is self.canvas or (w is not None and str(w).startswith(
                str(self.inner))):
            self.canvas.yview_scroll(int(-e.delta / 120), "units")

    # ---------------------------------------------------------------- 数据
    def refresh(self):
        """刷新日期下拉与当前视图。"""
        if not self.win or not self.win.winfo_exists():
            return
        days = self.rec.days()
        self.day_box.configure(values=days or ["（暂无）"])
        if self._view_day is None:
            self.btn_today.configure(bg=ACCENT, fg="#101014")
            self._rows = self.rec.load_today()
        else:
            self.btn_today.configure(bg=BG3, fg=FG)
            self._rows = self.rec.load_day(self._view_day)
        self._render_rows()

    def show_today(self):
        self._view_day = None
        self.day_var.set("")
        self.refresh()

    def _on_day_pick(self, _e=None):
        v = self.day_var.get()
        if v and v != "（暂无）":
            self._view_day = v
            self.refresh()

    def _render_rows(self):
        for ch in self.inner.winfo_children():
            ch.destroy()

        if not self._rows:
            tk.Label(self.inner, text="还没有记录。\n播放英文视频或说几句话试试。",
                     bg=BG, fg=FG_FAINT, font=FONT, justify="left",
                     anchor="w").pack(fill="x", padx=8, pady=20)
            return

        for i, r in enumerate(self._rows):
            ts = r.get("ts", 0)
            tstr = datetime.fromtimestamp(ts).strftime("%H:%M:%S")

            card = tk.Frame(self.inner, bg=BG2)
            card.pack(fill="x", padx=6, pady=3)

            head = tk.Frame(card, bg=BG2)
            head.pack(fill="x", padx=10, pady=(7, 0))
            tk.Label(head, text=tstr, bg=BG2, fg=FG_FAINT,
                     font=FONT_MONO).pack(side="left")

            en = r.get("en", "")
            zh = r.get("zh", "")

            # 英文渲染成「逐词可点」的一行（点词查词典、标记生词）
            words_row = _ClickWords(card, en, self._on_word_click, bg=BG2)
            words_row.pack(fill="x", padx=10, pady=(3, 0))

            zh_lb = tk.Label(card, text=zh, bg=BG2, fg=FG_DIM, font=FONT,
                             anchor="w", justify="left", wraplength=560)
            zh_lb.pack(fill="x", padx=10, pady=(3, 8))

        self.inner.update_idletasks()
        self._on_inner_config()

    # ---------------------------------------------------------------- 交互
    def _on_word_click(self, word: str, sentence: str):
        """点了一个单词：显示释义，准备标记。"""
        w = (word or "").strip(".,!?;:\"'()[]")
        if not w:
            return
        self._cur_word = w
        self._cur_sentence = sentence
        ent = self.dic.lookup(w)
        self.lb_word.configure(text=w)
        if ent:
            self.lb_phon.configure(text=f"/{ent['phonetic'].strip('/')}/"
                                        f"  {ent.get('pos','')}")
            self.lb_def.configure(text="\n".join(ent["defs"]) or "（无释义）",
                                  fg=FG)
        else:
            self.lb_phon.configure(text=self.dic.approx_phonetic(w) + "  近似")
            self.lb_def.configure(text="本地词表没有这个词。\n"
                                       "仍可标记，之后自己补充释义。",
                                  fg=WARN)
        self._update_ctx_preview()

    def _pick_sentence(self, sentence: str):
        """双击整句：把句中最长的实词当作待标记词。"""
        import re
        cands = [x for x in re.findall(r"[A-Za-z][A-Za-z'-]{2,}", sentence)]
        cands = [c for c in cands if c.lower() not in _STOP]
        if not cands:
            return
        self._on_word_click(max(cands, key=len), sentence)

    def _update_ctx_preview(self):
        """在右侧显示该词所在句 + 前后各两句。"""
        ctx, idx = self._context_for(self._cur_sentence)
        self._cur_ctx, self._cur_ctx_idx = ctx, idx
        t = self.txt_ctx
        t.configure(state="normal")
        t.delete("1.0", "end")
        for i, s in enumerate(ctx):
            tag = "hl" if i == idx else ("dim" if abs(i - idx) >= 2 else "")
            t.insert("end", s + "\n", tag)
        t.configure(state="disabled")

    def _context_for(self, sentence: str) -> tuple[list[str], int]:
        """取该句前后各两句。返回 (语境列表, 所在句下标)。"""
        import re
        target = _norm(sentence)
        # 在当前视图的记录里定位这条
        pos = -1
        for i, r in enumerate(self._rows):
            if _norm(r.get("en", "")) == target:
                pos = i
                break
        if pos < 0:
            return [sentence], 0
        lo = max(0, pos - 2)
        hi = min(len(self._rows), pos + 3)
        ctx = [self._rows[i].get("en", "") for i in range(lo, hi)]
        return ctx, pos - lo

    def _speak(self):
        if self._cur_word:
            ok = self.dic.speak(self._cur_word)
            self.lb_status.configure(
                text="" if ok else "系统没有可用的英文语音",
                fg=ACCENT2 if ok else WARN)

    def _mark(self):
        if not self._cur_word:
            self.lb_status.configure(text="先点选一个单词", fg=WARN)
            return
        ctx, idx = self._cur_ctx, self._cur_ctx_idx
        zh = ""
        # 找所在句的中文，方便回顾
        target = _norm(self._cur_sentence)
        for r in self._rows:
            if _norm(r.get("en", "")) == target:
                zh = r.get("zh", "")
                break
        self.vocab.add(self._cur_word, ctx, idx, zh)
        n = self.vocab.count()
        self.lb_status.configure(
            text=f"已加入生词本（共 {n} 个）", fg=ACCENT2)

    # ---------------------------------------------------------------- 生词本
    def show_vocab(self):
        """生词本视图（在左侧列表区展示，右侧显示复习信息）。"""
        self._view_day = "__vocab__"
        self.btn_today.configure(bg=BG3, fg=FG)
        self._rows = []
        self._render_vocab()

    def _render_vocab(self):
        for ch in self.inner.winfo_children():
            ch.destroy()
        items = sorted(self.vocab.items(),
                       key=lambda x: float(x.get("next_due", 0)))
        if not items:
            tk.Label(self.inner, text="生词本还是空的。\n"
                                     "在上面点选单词 → 「标记生词」即可加入。",
                     bg=BG, fg=FG_FAINT, font=FONT, justify="left",
                     anchor="w").pack(fill="x", padx=8, pady=20)
            return
        now = time.time()
        tk.Label(self.inner, text=f"共 {len(items)} 个词，"
                                 f"待复习 {len(self.vocab.due(now))} 个",
                 bg=BG, fg=FG_DIM, font=FONT_S, anchor="w").pack(
            fill="x", padx=8, pady=(4, 8))
        for it in items:
            card = tk.Frame(self.inner, bg=BG2)
            card.pack(fill="x", padx=6, pady=3)
            row = tk.Frame(card, bg=BG2)
            row.pack(fill="x", padx=10, pady=7)
            tk.Label(row, text=it.get("word", ""), bg=BG2, fg=FG,
                     font=FONT_L).pack(side="left")
            tk.Label(row, text=f"  {stage_label(int(it.get('stage',0)))}",
                     bg=BG2, fg=FG_FAINT, font=FONT_S).pack(side="left")
            due = due_label(float(it.get("next_due", 0)), now)
            is_due = float(it.get("next_due", 0)) <= now
            tk.Label(row, text=due, bg=BG2,
                     fg=WARN if is_due else FG_DIM,
                     font=FONT_S).pack(side="right")
            # 点一下看语境
            for w in (card, row) + tuple(row.winfo_children()):
                w.bind("<Button-1>", lambda e, x=it: self._show_vocab_item(x))

    def _show_vocab_item(self, it: dict):
        w = it.get("word", "")
        self._cur_word = w
        ent = self.dic.lookup(w)
        self.lb_word.configure(text=w)
        if ent:
            self.lb_phon.configure(text=f"/{ent['phonetic'].strip('/')}/"
                                        f"  {ent.get('pos','')}")
            self.lb_def.configure(text="\n".join(ent["defs"]), fg=FG)
        else:
            self.lb_phon.configure(text=self.dic.approx_phonetic(w))
            self.lb_def.configure(text="（本地词表没有这个词）", fg=WARN)
        ctxs = it.get("contexts") or []
        ctx = ctxs[0] if ctxs else []
        idx = int(it.get("context_idx", 2))
        self._cur_ctx, self._cur_ctx_idx = list(ctx), idx
        t = self.txt_ctx
        t.configure(state="normal")
        t.delete("1.0", "end")
        for i, s in enumerate(ctx):
            t.insert("end", s + "\n", "hl" if i == idx else "")
        if it.get("zh"):
            t.insert("end", "\n" + it["zh"] + "\n", "dim")
        t.configure(state="disabled")

    # ---------------------------------------------------------------- 复习
    def start_review(self):
        due = self.vocab.due()
        if not due:
            self.lb_status.configure(text="现在没有到期的词，稍后再来",
                                     fg=FG_DIM)
            self._view_day = "__vocab__"
            self._render_vocab()
            return
        ReviewDialog(self.win, due, self.vocab, self.dic,
                     on_done=self._after_review)

    def _after_review(self):
        if self._view_day == "__vocab__":
            self._render_vocab()
        else:
            self.refresh()

    # ---------------------------------------------------------------- 生命周期
    def close(self):
        try:
            if self.win:
                self.win.destroy()
        except Exception:
            pass
        self.win = None
        RecordsWindow._instance = None

    def show(self):
        try:
            if self.win and self.win.winfo_exists():
                self.win.deiconify()
                self.win.lift()
                self.win.focus_force()
                self.refresh()
                return
        except Exception:
            pass

    @classmethod
    def open(cls, root, rec_store, vocab, dictionary, log=None):
        """打开（或聚焦已有的）记录窗口。"""
        if cls._instance is not None:
            try:
                if cls._instance.win and cls._instance.win.winfo_exists():
                    cls._instance.show()
                    return cls._instance
            except Exception:
                pass
            cls._instance = None
        inst = cls(root, rec_store, vocab, dictionary, log=log)
        cls._instance = inst
        return inst


# ---------------------------------------------------------------- 辅助类

class _ClickWords(tk.Frame):
    """把一句英文渲染成可点击的单词序列。

    为什么不用 Text + tag：Text 里做「精确到单词的点击」要算 index，
    换行和标点一复杂就容易错位。用一排 Label 更直白，点击命中率 100%。
    缺点是不可选中复制——但这个窗口的用途是挑词，不是复制文本。
    """

    def __init__(self, parent, sentence: str, on_click, bg=BG2):
        super().__init__(parent, bg=bg)
        import re
        self._bg = bg
        # 按「单词 / 非单词」切分，保留原始标点和空格
        parts = re.findall(r"[A-Za-z][A-Za-z'-]*|[^A-Za-z]+", sentence)
        row = tk.Frame(self, bg=bg)
        row.pack(fill="x", anchor="w")
        x = 0
        maxw = 560
        for p in parts:
            if not p.strip():
                continue
            if re.match(r"^[A-Za-z]", p):
                lb = tk.Label(row, text=p, bg=bg, fg=FG, font=FONT,
                              cursor="hand2")
                lb.bind("<Button-1>", lambda e, w=p, s=sentence:
                        on_click(w, s))
                lb.bind("<Enter>", lambda e, w=lb: w.configure(fg=ACCENT,
                                                              bg="#2c2c37"))
                lb.bind("<Leave>", lambda e, w=lb: w.configure(fg=FG,
                                                              bg=self._bg))
            else:
                lb = tk.Label(row, text=p, bg=bg, fg=FG, font=FONT)
            # 简单折行：估算宽度，超了就换行
            est = max(1, len(p)) * 8
            if x + est > maxw:
                row = tk.Frame(self, bg=bg)
                row.pack(fill="x", anchor="w")
                x = 0
            lb.pack(side="left")
            x += est


class ReviewDialog:
    """复习对话框：卡片式，显示单词→想意思→揭晓→评分。"""

    def __init__(self, parent, items: list[dict], vocab: VocabStore,
                 dic: Dictionary, on_done=None):
        self.items = list(items)
        self.i = 0
        self.vocab = vocab
        self.dic = dic
        self.on_done = on_done

        w = tk.Toplevel(parent)
        self.win = w
        w.title("复习")
        w.configure(bg=BG)
        w.geometry("520x420")
        w.transient(parent)
        w.grab_set()
        w.update_idletasks()
        x = parent.winfo_rootx() + 200
        y = parent.winfo_rooty() + 80
        w.geometry(f"520x420+{x}+{y}")

        self.lb_prog = tk.Label(w, text="", bg=BG, fg=FG_FAINT, font=FONT_S)
        self.lb_prog.pack(pady=(14, 0))

        self.lb_word = tk.Label(w, text="", bg=BG, fg=FG,
                                font=("Microsoft YaHei UI", 28, "bold"))
        self.lb_word.pack(pady=(18, 4))

        self.lb_phon = tk.Label(w, text="", bg=BG, fg=ACCENT, font=FONT_MONO)
        self.lb_phon.pack()

        self.txt = tk.Text(w, bg=BG2, fg=FG_DIM, font=FONT, height=7,
                           wrap="word", bd=0, highlightthickness=0,
                           padx=12, pady=10)
        self.txt.pack(fill="both", expand=True, padx=24, pady=(14, 8))
        self.txt.configure(state="disabled")

        btns = tk.Frame(w, bg=BG)
        btns.pack(fill="x", padx=24, pady=(0, 16))
        self.btn_show = _dbtn(btns, "显示答案", self.reveal, accent=True)
        self.btn_show.pack(side="left")
        self.btns_rate = tk.Frame(btns, bg=BG)
        for label, q, color in (("忘了", 2, "#b4544f"),
                                ("勉强", 3, WARN),
                                ("记得", 4, ACCENT2),
                                ("很熟", 5, ACCENT)):
            b = _dbtn(self.btns_rate, label,
                      lambda qq=q: self.rate(qq), bg=color)
            b.pack(side="left", padx=(0, 6))

        w.bind("<space>", lambda e: self.reveal() if not self.revealed
               else self.rate(4))
        self.revealed = True
        self._load()

    def _load(self):
        if self.i >= len(self.items):
            self._finish()
            return
        it = self.items[self.i]
        self.cur = it
        self.revealed = False
        self.lb_prog.configure(
            text=f"{self.i+1} / {len(self.items)}   "
                 f"{stage_label(int(it.get('stage',0)))}")
        self.lb_word.configure(text=it.get("word", ""))
        self.lb_phon.configure(text="")
        self.txt.configure(state="normal")
        self.txt.delete("1.0", "end")
        # 先只显示语境，考「这个词在句子里什么意思」
        ctxs = it.get("contexts") or []
        if ctxs and ctxs[0]:
            ctx = ctxs[0]
            idx = int(it.get("context_idx", 2))
            for j, s in enumerate(ctx):
                self.txt.insert("end", s + "\n")
        self.txt.configure(state="disabled")
        self.btns_rate.pack_forget()
        self.btn_show.pack(side="left")

    def reveal(self):
        if self.revealed:
            return
        self.revealed = True
        ent = self.dic.lookup(self.cur.get("word", ""))
        self.txt.configure(state="normal")
        self.txt.insert("end", "\n")
        if ent:
            self.lb_phon.configure(text=f"/{ent['phonetic'].strip('/')}/")
            self.txt.insert("end", "  ".join(ent["defs"]) + "\n")
        if self.cur.get("zh"):
            self.txt.insert("end", "\n" + self.cur["zh"] + "\n")
        self.txt.configure(state="disabled")
        self.btn_show.pack_forget()
        self.btns_rate.pack(side="left")

    def rate(self, q: int):
        self.vocab.review(self.cur.get("lemma", ""), q)
        self.i += 1
        self._load()

    def _finish(self):
        self.win.destroy()
        if self.on_done:
            self.on_done()


def _dbtn(parent, text, cmd, accent=False, bg=None):
    b = tk.Label(parent, text=text,
                 bg=(bg or (ACCENT if accent else BG3)),
                 fg=("#101014" if accent or bg else FG),
                 font=FONT_S, padx=14, pady=6, cursor="hand2")
    b.bind("<Button-1>", lambda e: cmd())
    return b


def _norm(s: str) -> str:
    import re
    return re.sub(r"\s+", " ", (s or "").strip().lower())


# 判断「哪个词值得标记」时排除的虚词
_STOP = set("""a an the and or but if so that this these those i you he she it we they
me him her us them my your his its our their is are was were be been being am do does
did have has had will would can could should may might must not no nor of in on at to
for with from by as about into over after before between under above up down out off
than then there here what which who whom whose when where why how all any both each few
more most other some such only own same too very just now also even still yet""".split())
