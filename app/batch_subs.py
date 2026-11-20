"""批量视频转 ASS 字幕。

流程（单个视频）：
    1. ffmpeg 抽音轨 -> 16k 单声道 WAV
    2. 整段送 faster-whisper（带 segment 时间戳，比实时 VAD 更准）
    3. 逐句翻译（本地 opus-mt 或远程 OpenAI 协议）
    4. 大模型校准（可选，修正错译/术语/不通顺）
    5. 写 ASS 字幕（英文原文 + 中文译文双行）

用法：
    python batch_subs.py 视频目录/
    python batch_subs.py a.mp4 b.mkv
    python batch_subs.py 目录/ --recursive
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time

import numpy as np

from .config import Config

VIDEO_EXTS = {".mp4", ".mkv", ".avi", ".mov", ".flv", ".wmv", ".webm",
              ".ts", ".m4v", ".mpg", ".mpeg", ".rmvb", ".3gp"}


# ------------------------------------------------------------------ 工具
def find_ffmpeg() -> str:
    """找到 ffmpeg 可执行文件。"""
    p = shutil.which("ffmpeg")
    if p:
        return p
    for c in (r"C:\ffmpeg\bin\ffmpeg.exe",
              r"C:\ffmpeg-master-latest-win64-gpl\bin\ffmpeg.exe",
              os.path.expanduser(r"~\ffmpeg\bin\ffmpeg.exe")):
        if os.path.exists(c):
            return c
    raise RuntimeError(
        "找不到 ffmpeg。请安装后加入 PATH，或把 ffmpeg.exe 放到 C:\\ffmpeg\\bin\\")


def probe_duration(ffprobe: str, path: str) -> float:
    try:
        out = subprocess.run(
            [ffprobe, "-v", "error", "-show_entries", "format=duration",
             "-of", "default=nw=1:nk=1", path],
            capture_output=True, text=True, timeout=30)
        return float(out.stdout.strip())
    except Exception:
        return 0.0


def extract_audio(ffmpeg: str, video: str, wav: str, sample_rate: int = 16000):
    """抽音轨成 16k 单声道 WAV。

    抽音前先检查磁盘空间：16k 单声道 PCM 约 32KB/秒，
    22 分钟视频要 ~42MB。磁盘不够时 ffmpeg 只会抛一句
    「No space left on device」，很难判断是哪个环节的问题，
    所以提前给出明确提示。
    """
    need = _estimate_wav_bytes(video, sample_rate)
    if need > 0:
        free = shutil.disk_usage(os.path.dirname(os.path.abspath(wav))).free
        if free < need * 1.2:
            raise RuntimeError(
                f"磁盘空间不足：需要约 {need / 1048576:.0f}MB 存放临时音频，"
                f"当前只剩 {free / 1048576:.0f}MB。请清理磁盘后重试。")

    cmd = [ffmpeg, "-y", "-v", "error", "-i", video,
           "-vn", "-ac", "1", "-ar", str(sample_rate),
           "-af", "aresample=async=1:first_pts=0",
           "-f", "wav", wav]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0 or not os.path.exists(wav):
        err = (r.stderr or "")[-800:]
        if "No space left" in err:
            raise RuntimeError(
                "磁盘空间不足，ffmpeg 无法写入临时音频。请清理磁盘后重试。\n" + err)
        raise RuntimeError(f"ffmpeg 抽取音频失败:\n{err}")


def _estimate_wav_bytes(video: str, sample_rate: int = 16000) -> int:
    """估算 16k 单声道 WAV 大小（按视频时长）。失败返回 0（跳过检查）。"""
    ffprobe = shutil.which("ffprobe")
    try:
        if not ffprobe:
            return 0
        r = subprocess.run(
            [ffprobe, "-v", "error", "-show_entries", "format=duration",
             "-of", "csv=p=0", video],
            capture_output=True, text=True, timeout=20)
        dur = float((r.stdout or "0").strip() or 0)
    except Exception:
        return 0
    if dur <= 0:
        return 0
    # 16k × 2 字节 × 1 声道，再加 10% 容器开销
    return int(dur * sample_rate * 2 * 1.1)


def read_wav16k(path: str) -> np.ndarray:
    import wave
    with wave.open(path, "rb") as w:
        n = w.getnframes()
        raw = w.readframes(n)
    return np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0


def collect_videos(targets: list[str], recursive: bool) -> list[str]:
    """把文件/目录参数展开成视频文件列表。"""
    out: list[str] = []
    for t in targets:
        t = os.path.abspath(t)
        if os.path.isdir(t):
            if recursive:
                for root, _dirs, files in os.walk(t):
                    for f in sorted(files):
                        if os.path.splitext(f)[1].lower() in VIDEO_EXTS:
                            out.append(os.path.join(root, f))
            else:
                for f in sorted(os.listdir(t)):
                    p = os.path.join(t, f)
                    if os.path.isfile(p) and os.path.splitext(f)[1].lower() in VIDEO_EXTS:
                        out.append(p)
        elif os.path.isfile(t):
            out.append(t)
        else:
            print(f"  [跳过] 不存在: {t}")
    # 去重但保持顺序
    seen, uniq = set(), []
    for p in out:
        if p not in seen:
            seen.add(p)
            uniq.append(p)
    return uniq


# ------------------------------------------------------------------ ASS 生成
def fmt_ass_time(sec: float) -> str:
    """秒 -> ASS 时间 0:00:01.23"""
    if sec < 0:
        sec = 0.0
    h = int(sec // 3600)
    m = int((sec % 3600) // 60)
    s = sec % 60
    return f"{h}:{m:02d}:{s:05.2f}"


ASS_HEADER = """[Script Info]
Title: {title}
ScriptType: v4.00+
WrapStyle: 0
PlayResX: {play_x}
PlayResY: {play_y}
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: ZH,{font},{zh_size},&H00FFFFFF,&H000000FF,&H00000000,&H80000000,{zh_bold},0,0,0,100,100,0,0,1,{outline},1,8,60,60,{zh_mv},1
Style: EN,{font},{en_size},&H00D8D8D8,&H000000FF,&H00000000,&H80000000,0,0,0,0,100,100,0,0,1,{outline},1,2,60,60,{en_mv},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""

# ASS 的 Alignment 是数字键盘布局：
#   7 8 9  = 上排(左/中/右)   ← 中文用 8，贴画面上边缘
#   4 5 6  = 中间
#   1 2 3  = 下排(左/中/右)   ← 英文用 2，贴画面下边缘
# 上下贴边时 MarginV 分别是「距上边缘」/「距下边缘」的距离。
ASS_PLAY_X = 1920
ASS_PLAY_Y = 1080
# 左右留白（Style 里的 MarginL/MarginR），折行宽度要用它算可用宽度
ASS_SIDE_MARGIN = 60


def ass_line_width(cfg, for_en: bool = False) -> int:
    """折行宽度。配置为 0 时按字号自动推算。

    按字号算的道理：字号变大，一行能放的字就变少。写死 84 的老配置在
    大字号下会严重超宽——直接溢出画面。

    返回值是 ASS 的「显示宽度」：中文 1 字算 2，英文 1 字符算 1。

    系数来自**实测**（108px 字号渲染 16 个汉字占 1357px）：
      - 汉字平均宽 ≈ 字号 × 0.785，不是 1.0。按 1.0 算会过于保守，
        每行只放 8 字（实际能放 21 字），导致字幕被切成过多碎条。
      - 英文近似取字号 × 0.5（半角字平均宽度）。
    再留 4% 余量给描边（Outline 3 会向外扩几个像素）。
    """
    fixed = getattr(cfg, "ass_line_width_en" if for_en else "ass_line_width", 0)
    if fixed and fixed > 0:
        return int(fixed)
    size = getattr(cfg, "ass_font_size_en" if for_en else "ass_font_size_zh", 54)
    usable = (ASS_PLAY_X - 2 * ASS_SIDE_MARGIN) * 0.96
    size = max(1, int(size))
    if for_en:
        per = max(1.0, size * 0.52)
        return max(8, int(usable / per))
    per = max(1.0, size * 0.82)
    chars = int(usable / per)
    return max(4, chars * 2)


def _split_long_cues(cues: list[dict], cfg) -> list[dict]:
    """把过长的 cue 拆成多条，避免一条字幕占满半个屏幕。

    拆分点优先句末标点（。！？.!?），其次逗号，都没有才硬切。
    时间轴按各段字数比例分配。
    英文原文按**相同比例**同步切分——双语字幕两侧必须一一对应，
    否则每段都挂整段英文，会重复且严重超长。
    """
    max_lines = getattr(cfg, "ass_max_lines", 2)
    zh_w = ass_line_width(cfg, for_en=False)
    en_w = ass_line_width(cfg, for_en=True)
    # 判断是否要拆，必须看「实际折几行」，不能只看字面总宽度。
    # 标点优先折行会让某些文案占更多行（例：62 宽的字在 32 宽/行下按
    # 标点断成 3 行，虽然 62 ≤ 64 但已经超了 2 行上限）。
    # 中文和英文都要看：中文短但英文长的 cue（如长从句）也得拆，
    # 否则英文会堆到 4~5 行压满底部。
    out = []
    for c in cues:
        zh = (c.get("zh") or "").replace("\\N", " ").strip()
        if not zh:
            out.append(c)
            continue
        en = (c.get("en") or "").replace("\\N", " ").strip()
        zh_lines = wrap_for_ass(zh, zh_w, max_lines).count("\\N") + 1
        en_lines = wrap_for_ass(en, en_w, max_lines + 1).count("\\N") + 1 if en else 0
        # 单行超宽也要拆：wrap_for_ass 是按词切分的，中文里夹英文单词
        # （如 "Gangnam Mart"）时，字符数够少但显示宽度已超行宽，
        # 折行会把整段塞进一行 → 溢出画面。
        widest = max((_display_width(s) for s in
                      wrap_for_ass(zh, zh_w, max_lines).split("\\N")), default=0)
        overflow = widest > zh_w
        if zh_lines <= max_lines and en_lines <= max_lines + 1 and not overflow:
            out.append(c)
            continue
        # 超行数：按标点拆成多条，每条都控制在 max_lines 内。
        # 阈值要打折扣：标点优先折行会让行变短（一行放不满行宽），
        # 所以按 85% 算，宁可多拆一条也别让折行溢出到第 3 行。
        soft_limit = int(zh_w * max_lines * 0.85)
        parts = _split_zh_text(zh, max(zh_w, soft_limit))
        if len(parts) <= 1:
            # 中文实在切不开（极短），英文再长也只能放着——
            # 强行按英文切会把一句中文拆成残句，更难看。
            out.append(c)
            continue

        st, et = c["start"], c["end"]
        span = max(0.01, et - st)
        tot = sum(len(p) for p in parts) or 1
        # 英文按中文各段的字数比例切，保证两侧句数一致
        en_full = (c.get("en") or "").replace("\\N", " ").strip()
        en_parts = _split_en_by_ratio(en_full, [len(p) / tot for p in parts])

        t = st
        for i, p in enumerate(parts):
            share = span * len(p) / tot
            # 拆出来的中间段如果没有收尾标点，说明是同一句话被断开，
            # 补个逗号，读起来才不像话没说完。最后一段补句号。
            p = _ensure_trailing(p, "，" if i < len(parts) - 1 else "。")
            out.append({"start": round(t, 3), "end": round(t + share, 3),
                        "en": en_parts[i] if i < len(en_parts) else "",
                        "zh": p})
            t += share
    return out


def _ensure_trailing(s: str, mark: str = "，") -> str:
    """确保字符串以某个收尾标点结束（已有任意收尾标点则不动）。"""
    t = (s or "").rstrip()
    if not t:
        return t
    if t.endswith(("。", "！", "？", "”", "…", "，", "、", "；", "：", "—")):
        return t
    return t + mark


def _split_en_by_ratio(en: str, ratios: list[float]) -> list[str]:
    """按给定比例把英文按词切开（不动词内部，避免劈词）。"""
    if not en:
        return ["" for _ in ratios]
    words = en.split()
    if not words:
        return ["" for _ in ratios]
    n = len(words)
    total = sum(ratios) or 1.0
    bounds, acc = [], 0.0
    for r in ratios[:-1]:
        acc += r / total
        bounds.append(max(1, min(n, round(n * acc))))
    out, prev = [], 0
    for b in bounds:
        out.append(" ".join(words[prev:b]))
        prev = b
    out.append(" ".join(words[prev:]))
    return out


def _split_zh_text(s: str, limit: int) -> list[str]:
    """按标点把长中文切成若干段，每段宽度尽量不超 limit。

    先在句末标点断，再退到逗号；单段仍超限就硬切。
    每段自成一个字幕条，所以 limit = 行宽 × 每行字数 × 行数。
    """
    import re
    segs = [x for x in re.split(r"(?<=[。！？!?])", s) if x.strip()]
    if len(segs) == 1:
        segs = [x for x in re.split(r"(?<=[，,；;])", s) if x.strip()]

    out: list[str] = []
    buf = ""
    for sg in segs:
        # 单段本身超限：先把 buf 吐出来，再对 sg 硬切
        if _display_width(sg) > limit:
            if buf.strip():
                out.append(buf.strip())
                buf = ""
            rest = sg
            while _display_width(rest) > limit:
                cut, acc = 0, 0
                for ch in rest:
                    acc += _display_width(ch)
                    if acc > limit:
                        break
                    cut += 1
                if cut == 0:      # 兜底，防死循环
                    cut = 1
                head, tail = rest[:cut], rest[cut:]
                # 切点回退到最近的标点，避免切出「…正合适，可」这种残段。
                # 但别退太狠（至少保留 60% 限宽），否则会切出很多碎条。
                floor = max(1, int(cut * 0.6))
                best = -1
                for j in range(cut, floor - 1, -1):
                    if rest[j - 1] in "，。！？；：、,.;:!?":
                        best = j
                        break
                if best > 0:
                    head, tail = rest[:best], rest[best:]
                out.append(head.strip())
                rest = tail
            buf = rest
            continue

        if _display_width(buf + sg) <= limit:
            buf += sg
        else:
            if buf.strip():
                out.append(buf.strip())
            buf = sg
    if buf.strip():
        out.append(buf.strip())
    return out


def build_ass(cues: list[dict], title: str, cfg) -> str:
    """cues: [{start,end,en,zh}] -> ASS 文本。

    双字幕上下分置：中文对齐画面顶部（Alignment 8），英文对齐画面底部
    （Alignment 2）。两侧各占一条边，中间大片画面留给视频，互不干扰，
    也不存在「谁压住谁」的问题——这正是相比原来叠在底部的好处。

    字号按 PlayResY=1080 设计，播放器会按实际分辨率等比缩放。
    """
    font = cfg.ass_font or cfg.font_family
    zh_size = cfg.ass_font_size_zh
    en_size = cfg.ass_font_size_en
    max_lines = getattr(cfg, "ass_max_lines", 2)

    # 过长的 cue 先拆成多条，否则一条字幕会堆到 5 行糊满半个屏幕
    cues = _split_long_cues(cues, cfg)

    zh_w = ass_line_width(cfg, for_en=False)
    en_w = ass_line_width(cfg, for_en=True)

    zh_mv = int(getattr(cfg, "ass_zh_margin_v", 40))
    en_mv = int(getattr(cfg, "ass_en_margin_v", 50))

    out = ASS_HEADER.format(
        title=title, font=font, zh_size=zh_size, en_size=en_size,
        zh_bold=-1, outline=cfg.ass_outline,
        zh_mv=zh_mv, en_mv=en_mv,
        play_x=ASS_PLAY_X, play_y=ASS_PLAY_Y)

    for c in cues:
        st = fmt_ass_time(c["start"])
        et = fmt_ass_time(c["end"])
        zh = (c.get("zh") or "").replace("\n", " ").strip()
        en = (c.get("en") or "").replace("\n", " ").strip()
        if not zh and not en:
            continue
        # 先转义（防止正文里的花括号被当标签），再插 \N 折行
        # 英文字号小，同样画面宽度能放更多半角字符，故单独算宽度
        if zh:
            zh_txt = wrap_for_ass(_ass_escape(zh), zh_w, max_lines)
            out += f"Dialogue: 1,{st},{et},ZH,,0,0,0,,{zh_txt}\n"
        # 英文在下（仅双字幕模式）
        if en and cfg.ass_bilingual:
            # wrap_for_ass 不截断，行数由内容自然决定。
            # 英文在 _split_long_cues 里已按中文比例切过，通常和中文相当。
            en_txt = wrap_for_ass(_ass_escape(en), en_w, max_lines + 1)
            out += f"Dialogue: 0,{st},{et},EN,,0,0,0,,{en_txt}\n"
    return out


def _ass_escape(s: str) -> str:
    """ASS 里花括号是标签，需要转义；换行用 \\N。"""
    return s.replace("\\", "\\\\").replace("{", "（").replace("}", "）")


def _display_width(s: str) -> int:
    """估算显示宽度：中日韩字符按 2，其它按 1。"""
    w = 0
    for ch in s:
        w += 2 if ("\u4e00" <= ch <= "\u9fff" or "\u3000" <= ch <= "\u303f"
                   or "\uff00" <= ch <= "\uffef") else 1
    return w


def wrap_for_ass(s: str, max_width: int = 88, max_lines: int = 2) -> str:
    """按显示宽度折行，断点优先空格/标点，避免把词劈开。

    1920 宽、字号 54 的中文一行约能放 42 个汉字（84 显示宽度）。

    max_lines 只是「预期」行数，用于计算英文该抬多高。
    **绝不截断文字**——宁可多一行也不能丢内容。真正防止一条字幕
    糊满画面的是 build_ass 里的 _split_long_cues（按标点拆成多条）。
    """
    s = (s or "").strip()
    if not s or _display_width(s) <= max_width:
        return s

    # 按词切分（中文按字，英文按空格）
    tokens: list[str] = []
    buf = ""
    for ch in s:
        if _display_width(ch) >= 2:      # 中日韩字符自成一块
            if buf:
                tokens.append(buf); buf = ""
            tokens.append(ch)
        elif ch == " ":
            if buf:
                tokens.append(buf); buf = ""
            tokens.append(" ")
        else:
            buf += ch
    if buf:
        tokens.append(buf)

    lines: list[str] = []
    cur = ""
    for tk in tokens:
        if _display_width(cur + tk) <= max_width:
            cur += tk
        else:
            # 折行点优化：中文按字切会把词劈开（「人行|道上」很难看）。
            # 如果当前行里有逗号/顿号等自然停顿，就退到那里断。
            #
            # min_ratio 很关键：设成 0.4 时会在「，」密集的文本上
            # 每行只用到 40% 宽度就断（例：行宽 38 只放 20 宽），
            # 白白多折出一行。用 0.75 既能在标点处断，又不浪费行宽。
            cut = _last_punct_break(cur, min_ratio=0.75)
            if cut > 0:
                head, tail = cur[:cut].rstrip(), cur[cut:].lstrip()
                lines.append(head)
                cur = tail + tk
            else:
                if cur.strip():
                    lines.append(cur.strip())
                cur = tk.lstrip()

    # 收尾：最后一行只剩一个标点/单字时，处理方式按优先级：
    #   1. 直接并回上一行（不超宽时首选，最自然）
    #   2. 若并回会超宽，就从上一行末尾挪一个字过来陪它，
    #      避免「。」孤零零占一行这种难看排版
    #   3. 都不行才让它单独占一行
    if len(lines) >= 1 and cur.strip():
        orphan = cur.strip()
        # 标点出现在行首（「，像是藤蔓」）必须挪回去：中文排版里
        # 句读标点不能开头。把它接到上一行末尾；若超宽就从上一行
        # 挪最后一个字下来一起组成「字＋标点」。
        if orphan and orphan[0] in _BREAK_AFTER:
            prev = lines[-1].rstrip()
            if _display_width(prev + orphan[0]) <= max_width:
                lines[-1] = prev + orphan[0]
                orphan = orphan[1:].lstrip()
                if not orphan:
                    return "\\N".join(lines)
            elif len(prev) >= 2:
                moved = prev[-1]
                lines[-1] = prev[:-1].rstrip()
                orphan = moved + orphan
        if _display_width(orphan) <= 2:
            merged = lines[-1].rstrip() + orphan
            if _display_width(merged) <= max_width:
                lines[-1] = merged
            else:
                prev = lines[-1].rstrip()
                if len(prev) >= 2:
                    moved = prev[-1]
                    lines[-1] = prev[:-1].rstrip()
                    lines.append(moved + orphan)
                else:
                    lines.append(orphan)
        else:
            lines.append(orphan)
    return "\\N".join(lines)


# 中文里适合当断点的标点（在这些字符**之后**断）
_BREAK_AFTER = "，。！？；：、,.;:!?）)”」』—…"


def _last_punct_break(s: str, min_ratio: float = 0.4) -> int:
    """返回 s 里最后一个合适断点的下标（断在标点之后），没有则 0。

    规则：优先用最后一个标点断（哪怕偏前，只要不短于行宽 min_ratio），
    这样宁可第一行短一点，也不要劈开词语。
    """
    if not s:
        return 0
    total = _display_width(s)
    floor = max(4, int(total * min_ratio))
    best = 0
    acc = 0
    for i, ch in enumerate(s):
        acc += _display_width(ch)
        if ch in _BREAK_AFTER:
            if acc >= floor:
                best = i + 1
    return best


# ------------------------------------------------------------------ 主流程
class VideoSubtitleJob:
    """把一个视频转成 ASS 字幕。"""

    def __init__(self, cfg: Config, log=print):
        self.cfg = cfg
        self.log = log or (lambda *_: None)
        self.asr = None
        self.mt = None
        self.calibrator = None

    def load_models(self):
        from .transcriber import AsrEngine, TranslatorEngine
        self.asr = AsrEngine(self.cfg, log=self.log)
        self.asr.load()
        backend = (self.cfg.mt_backend or "local").lower()
        if backend in ("openai", "remote", "api"):
            from .remote_mt import OpenAITranslator
            self.mt = OpenAITranslator(self.cfg, log=self.log)
        else:
            self.mt = TranslatorEngine(self.cfg, log=self.log)
        self.mt.load()
        if self.cfg.calibrate:
            from .calibrate import Calibrator
            self.calibrator = Calibrator(self.cfg, log=self.log)

    def process(self, video: str, out_dir: str | None = None) -> str | None:
        """处理单个视频，返回生成的 ass 路径（失败 None）。"""
        name = os.path.splitext(os.path.basename(video))[0]
        dst_dir = out_dir or os.path.dirname(video)
        os.makedirs(dst_dir, exist_ok=True)
        ass_path = os.path.join(dst_dir, name + ".ass")

        ffmpeg = find_ffmpeg()
        tmp_wav = os.path.join(dst_dir, f".{name}.tmp16k.wav")

        try:
            self.log(f"\n[1/5] 抽取音频: {os.path.basename(video)}")
            extract_audio(ffmpeg, video, tmp_wav, self.cfg.sample_rate)
            audio = read_wav16k(tmp_wav)
            dur = len(audio) / self.cfg.sample_rate
            self.log(f"      音频 {dur:.1f} 秒")

            self.log("[2/5] 识别（带时间戳）…")
            t0 = time.time()
            cues = self._transcribe_timed(audio)
            self.log(f"      {len(cues)} 句，用时 {time.time()-t0:.1f}s")
            if not cues:
                self.log("      [警告] 没识别到语音，跳过")
                return None

            self.log("[3/5] 翻译…")
            t0 = time.time()
            self._translate(cues)
            self.log(f"      用时 {time.time()-t0:.1f}s")

            if self.calibrator is not None:
                self.log("[4/5] 大模型校准…")
                t0 = time.time()
                self.calibrator.run(cues, progress=self.log)
                self.log(f"      用时 {time.time()-t0:.1f}s")
                # 校准会整句重写译文，模型往往把句末标点丢掉。
                # 必须在校准之后再补一次，否则翻译阶段补的标点白做。
                self._finalize_all(cues)
            else:
                self.log("[4/5] 跳过校准（未启用）")

            self.log("[5/5] 写 ASS…")
            ass = build_ass(cues, title=name, cfg=self.cfg)
            with open(ass_path, "w", encoding="utf-8") as f:
                f.write(ass)
            self.log(f"      完成 -> {ass_path}")
            return ass_path
        except Exception as e:
            self.log(f"  [失败] {type(e).__name__}: {e}")
            return None
        finally:
            try:
                if os.path.exists(tmp_wav):
                    os.remove(tmp_wav)
            except Exception:
                pass

    def _transcribe_timed(self, audio: np.ndarray) -> list[dict]:
        """整段识别，用 whisper 自带 segment 时间戳。

        比实时 VAD 更准：不受处理速度影响，时间轴严格对应音频位置。
        """
        model = self.asr._model
        if model is None:
            self.asr.load()
            model = self.asr._model

        segs, _info = model.transcribe(
            np.ascontiguousarray(audio, dtype=np.float32),
            language="en",
            beam_size=self.cfg.asr_beam_size,
            vad_filter=True,                       # 过滤静音，减少幻觉
            vad_parameters=dict(min_silence_duration_ms=400),
            condition_on_previous_text=False,
            word_timestamps=False,
            temperature=0.0 if not self.cfg.asr_temperature_fallback else [0.0, 0.2, 0.4],
            initial_prompt=self.cfg.asr_initial_prompt or None,
            no_speech_threshold=self.cfg.asr_no_speech_threshold,
        )

        from .transcriber import clean_source
        cues = []
        for s in segs:
            text = clean_source((s.text or "").strip())
            if not text or len(text) < 2:
                continue
            if not any(ch.isalnum() for ch in text):
                continue
            nsp = float(getattr(s, "no_speech_prob", 0.0) or 0.0)
            logp = float(getattr(s, "avg_logprob", 0.0) or 0.0)
            if nsp > 0.9 and logp < -1.5:
                continue
            # 机械重复幻觉：同一短词被反复输出（哼唱/噪音段常见）
            if _looks_repetitive(text):
                self.log(f"      [丢弃重复幻觉] {float(s.start or 0):.1f}s "
                         f"{float(s.end or 0) - float(s.start or 0):.1f}s")
                continue
            cues.append({
                "start": float(s.start or 0.0),
                "end": float(s.end or 0.0),
                "en": text,
                "zh": "",
            })
        return _merge_short_cues(cues)

    def _translate(self, cues: list[dict]):
        """批量翻译，保持字幕顺序。"""
        texts = [c["en"] for c in cues]
        out: list[str] = []
        B = self.cfg.batch_translate_size
        for i in range(0, len(texts), B):
            chunk = texts[i:i + B]
            try:
                out.extend(self.mt.translate_batch(chunk))
            except Exception as e:
                self.log(f"      [翻译异常] {type(e).__name__}: {e}")
                out.extend([""] * len(chunk))
        for i, (c, zh) in enumerate(zip(cues, out)):
            nxt = cues[i + 1]["en"] if i + 1 < len(cues) else ""
            c["zh"] = _finalize_punct(zh or "", c.get("en", ""), nxt)

    def _finalize_all(self, cues: list[dict]):
        """给全部字幕补中文句末标点（幂等，已有标点的不动）。

        校准会重写整句译文而丢掉句末标点，所以校准后必须再跑一次。
        """
        for i, c in enumerate(cues):
            nxt = cues[i + 1].get("en", "") if i + 1 < len(cues) else ""
            c["zh"] = _finalize_punct(c.get("zh", "") or "", c.get("en", ""), nxt)


def _looks_repetitive(text: str, min_repeat: int = 6) -> bool:
    """检测 whisper 的机械重复幻觉（同一短单元被反复输出）。

    纯哼唱、掌声、音乐段落容易触发：模型在一个 30s 窗口里不停重复
    "Mmm." 或 "Thank you." 之类，产出一条几百字的假字幕。

    判定：把单词切成小写序列，看是否存在某个 n-gram 出现 ≥ min_repeat 次，
    且这些重复占据了全文 60% 以上。短句（<8 词）直接放行，避免误杀正常重复。
    """
    import re as _re
    words = _re.findall(r"[A-Za-z']+", (text or "").lower())
    if len(words) < 8:
        return False
    n = 1 if len(words) < 20 else 2
    grams = [tuple(words[i:i + n]) for i in range(len(words) - n + 1)]
    if not grams:
        return False
    from collections import Counter
    top, cnt = Counter(grams).most_common(1)[0]
    if cnt < min_repeat:
        return False
    # 重复覆盖度：命中的 gram 数 × n 是否占全文大半
    covered = cnt * n
    return covered / max(1, len(words)) >= 0.5


def _finalize_punct(zh: str, en: str, next_en: str = "") -> str:
    """给中文字幕补句末标点。

    小模型在英文被切断时（原文本身没句号）往往不给中文收尾标点，
    字幕读起来像断了一半。这里按语境补一个最合适的。

    关键判断：英文没句末标点时，看**下一句**是不是这句的延续
    （下一句以小写字母/连接词开头），是的话用逗号，否则用句号。
    """
    zh = (zh or "").strip()
    if not zh:
        return zh
    END_PUNCT = ("。", "！", "？", "”", "…", "，", "、", "；", "：")

    if zh.endswith(END_PUNCT):
        return zh

    e = (en or "").strip()
    if e.endswith("?"):
        return zh + "？"
    if e.endswith("!"):
        return zh + "！"
    if e.endswith((".", "。", "…")):
        return zh + "。"
    if e.endswith((",", "，")):
        return zh + "，"

    # 英文没有句末标点 = 被切在半句，看下一句是否延续
    n = (next_en or "").strip()
    continuation = bool(n) and (
        n[0].islower()
        or n.startswith(("and ", "but ", "or ", "so ", "because ", "that ",
                         "which ", "when ", "if ", "to ", "of ", "in ",
                         "on ", "at ", "for ", "with ", "as ", "as,"))
    )
    return zh + ("，" if continuation else "。")


# 英文句末标点。没有它 = whisper 把句子切在了半句
_EN_END = (".", "?", "!", "…", '"', "'")

# 上一句以这些虚词结尾 = 语法上必须接宾语/补语，下句一定要并进来
# （whisper 常在 has / is / the / of 后面断句）
_HANG_TAIL = (" has", " have", " is", " are", " was", " were", " the", " a",
              " an", " of", " to", " in", " on", " at", " for", " with",
              " that", " which", " and", " or", " but", " my", " your",
              " his", " her", " their", " our", " this", " these", " those",
              " like", " than", " as", " by", " from", " about", " into")

# 下一句以这些词开头 = 明显是上一句的延续
_CONT_HEAD = ("and ", "but ", "or ", "so ", "because ", "that ", "which ",
              "when ", "if ", "to ", "of ", "in ", "on ", "at ", "for ",
              "with ", "as ", "than ", "like ", "one ", "the ", "a ", "an ")


def _is_residual_en(en: str, next_en: str) -> bool:
    """这条英文是否被切在半句、应和下一句合并。

    三个条件满足任一即可（本条英文确实没有句末标点、且有下一句）：
      A. 本条以虚词结尾 → 语法上没说完
      B. 下一句首字母小写 → whisper 认为还在同一句
      C. 下一句以连接词/冠词开头
    """
    e = (en or "").strip().rstrip('"\'')
    if not e or e.endswith(_EN_END):
        return False
    n = (next_en or "").strip()
    if not n:
        return False
    if e.lower().endswith(_HANG_TAIL):
        return True
    if n[0].islower():
        return True
    if n.startswith(_CONT_HEAD):
        return True
    # 同一个词被劈成两半：whisper 偶尔把 "left"|"side"、"some"|"thing"
    # 这种复合词/固定搭配切到两条里，两边都是完整单词、下一句还大写，
    # 前面几条规则都抓不到（实测「on the left」+「side.」没被合并）。
    if _splits_word(e, n):
        return True
    return False


# 常被切开的高频固定搭配：「前半个词」-> 可能的「后半个词」
_WORD_TAILS = {
    "left": ("side",), "right": ("side",), "some": ("thing", "one", "body", "time", "where"),
    "any": ("thing", "one", "body", "time", "where"), "every": ("thing", "one", "body", "time", "where"),
    "no": ("thing", "one", "body", "where"), "your": ("self", "selves"),
    "my": ("self",), "him": ("self",), "her": ("self",), "it": ("self",),
    "with": ("out", "in"), "through": ("out",), "break": ("fast",),
    "cup": ("board",), "note": ("book", "pad"), "class": ("room", "mate"),
    "bed": ("room", "time"), "bath": ("room",), "work": ("shop", "out"),
    "down": ("stairs", "town"), "up": ("stairs",), "out": ("side", "door"),
    "in": ("side", "door", "to"), "to": ("day", "night", "morrow"),
    "grand": ("mother", "father", "son", "daughter"), "boy": ("friend",),
    "girl": ("friend",), "after": ("noon", "wards"), "for": ("ward", "ever"),
}


def _splits_word(en: str, next_en: str) -> bool:
    """判断两条英文是否只是把一个词/固定搭配切开了。"""
    words = en.split()
    if not words:
        return False
    tail = words[-1].lower().strip(".,!?;:")
    nxt = next_en.lstrip().lower()
    cands = _WORD_TAILS.get(tail)
    if not cands:
        return False
    first = next_en.split()[0].lower().strip(".,!?;:") if next_en.split() else ""
    return any(first.startswith(c) for c in cands)


def _merge_short_cues(cues: list[dict], min_dur: float = 0.8,
                      max_gap: float = 0.25) -> list[dict]:
    """把过短/紧邻的碎句、以及被切在半句的残句合并，字幕更好读。

    残句合并必须发生在**翻译之前**：合并后的英文作为完整一句去翻，
    质量远好于翻译完再把两段中文硬拼起来。
    """
    if not cues:
        return []
    merged = [dict(cues[0])]
    for c in cues[1:]:
        prev = merged[-1]
        gap = c["start"] - prev["end"]
        dur = prev["end"] - prev["start"]
        too_short = dur < min_dur
        residual = _is_residual_en(prev["en"], c["en"])
        if residual or (gap <= max_gap and too_short) or gap < 0:
            prev["end"] = max(prev["end"], c["end"])
            prev["en"] = (prev["en"].rstrip() + " " + c["en"].lstrip()).strip()
        else:
            merged.append(dict(c))
    # 收尾：保证每条至少 1 秒，避免闪一下就没了
    for i, c in enumerate(merged):
        if c["end"] - c["start"] < 1.0:
            nxt = merged[i + 1]["start"] if i + 1 < len(merged) else c["end"] + 1.0
            c["end"] = min(c["start"] + 1.0, max(c["end"], nxt - 0.02))
            if c["end"] <= c["start"]:
                c["end"] = c["start"] + 0.5
    return merged


# ------------------------------------------------------------------ 入口
def run_batch(targets: list[str], cfg: Config, recursive: bool = False,
              out_dir: str | None = None, log=print) -> dict:
    """批量处理。返回统计。"""
    videos = collect_videos(targets, recursive)
    if not videos:
        log("没有找到视频文件。支持的格式：" + ", ".join(sorted(VIDEO_EXTS)))
        return {"total": 0, "ok": 0, "fail": 0, "skipped": 0}

    log(f"共 {len(videos)} 个视频，开始处理\n" + "=" * 60)
    job = VideoSubtitleJob(cfg, log=log)
    log("加载模型…")
    t0 = time.time()
    job.load_models()
    log(f"模型就绪（{time.time()-t0:.1f}s）")

    ok = fail = skip = 0
    for i, v in enumerate(videos, 1):
        base = os.path.splitext(os.path.basename(v))[0]
        existing = os.path.join(out_dir or os.path.dirname(v), base + ".ass")
        if cfg.skip_existing and os.path.exists(existing):
            log(f"\n[{i}/{len(videos)}] 跳过（已存在）: {base}")
            skip += 1
            continue
        log(f"\n[{i}/{len(videos)}] {base}")
        r = job.process(v, out_dir)
        if r:
            ok += 1
        else:
            fail += 1
    log("\n" + "=" * 60)
    log(f"完成：成功 {ok}，失败 {fail}，跳过 {skip}")
    return {"total": len(videos), "ok": ok, "fail": fail, "skipped": skip}
