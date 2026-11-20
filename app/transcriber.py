"""语音识别（faster-whisper）+ 英译中（MarianMT）本地引擎。

两个模型都是纯 CPU 小模型，一起约占 1.2GB 内存。
ASR 用 CTranslate2 后端（faster-whisper 自带），翻译用 torch 的 MarianMT。
"""
from __future__ import annotations

import os
import re
import threading
import time
from dataclasses import dataclass

import numpy as np


# ------------------------------------------------------------------ 文本清洗
_CJK = r"\u3400-\u4dbf\u4e00-\u9fff"
_HAN_RE = re.compile(f"[{_CJK}]")


def has_chinese(s: str) -> bool:
    return bool(_HAN_RE.search(s or ""))


def clean_source(text: str) -> str:
    """清洗识别出来的英文。"""
    t = (text or "").strip()
    # whisper 的常见幻觉
    t = re.sub(r"\[\s*(BLANK_AUDIO|MUSIC|APPLAUSE|SILENCE|NOISE|INAUDIBLE)\s*\]", " ", t, flags=re.I)
    t = re.sub(r"\(\s*(music|applause|laughter|silence)\s*\)", " ", t, flags=re.I)
    t = re.sub(r"\s+", " ", t).strip()
    # 去掉纯符号 / 重复字幕符
    if not re.search(r"[A-Za-z]", t):
        return ""
    return t


def clean_translation(text: str) -> str:
    """清洗译文：去重复、去中文字间空格、半角标点转全角。"""
    t = (text or "").strip()
    if not t:
        return ""
    # 折叠连续重复的短语（Marian 偶尔会循环输出）
    t = re.sub(r"(.{2,12}?)\1{2,}", r"\1", t)
    # 折叠重复标点
    t = re.sub(r"([，。、！？；：])\1+", r"\1", t)

    # 半角标点 -> 全角，更像字幕
    table = {",": "，", ".": "。", "?": "？", "!": "！", ";": "；", ":": "：",
             "(": "（", ")": "）"}
    t = "".join(table.get(ch, ch) for ch in t)

    # 中文字符之间的空格删掉（"过程中 实际" -> "过程中实际"），保留英文/数字间空格
    t = re.sub(f"(?<=[{_CJK}，。、！？；：（）])\\s+(?=[{_CJK}，。、！？；：（）])", "", t)
    t = re.sub(f"(?<=[{_CJK}])\\s+(?=[A-Za-z0-9])", "", t)
    t = re.sub(f"(?<=[A-Za-z0-9])\\s+(?=[{_CJK}])", "", t)
    t = re.sub(r"[ \t]{2,}", " ", t).strip()

    t = re.sub(r"^[，。、；：]+", "", t)
    return t.strip()


def looks_repetitive(text: str, min_repeat: int = 6) -> bool:
    """检测 whisper 的机械重复幻觉（同一片段被反复输出）。

    实时和批量都会遇到：纯音乐/掌声/噪声段落会让模型在窗口里不停重复
    「I'm not sure if...」「Mmm.」。实测实时模式出现过一条英文原文重复
    60 次的假字幕，比没有字幕更糟。

    判定：切词后看某个 n-gram 是否出现 ≥ min_repeat 次且覆盖全文 ≥50%。
    短句（<8 词）直接放行，避免误杀正常重复（如「Yeah yeah yeah」）。
    """
    words = re.findall(r"[A-Za-z']+", (text or "").lower())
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
    return (cnt * n) / max(1, len(words)) >= 0.5


def _dedupe_repeat(text: str) -> str:
    """压掉 Marian 的循环重复输出。

    `clean_translation` 里的 `(.{2,12}?)\\1{2,}` 只能处理**成段**重复，
    抓不到「会议排排排会议会会排排排编排会总会会」这种**单字轮换**的
    退化输出（实测出现过一条）。这里补两道：
      1. 连续 3+ 个相同字符压成 1 个（「排排排」→「排」）
      2. 若整句只有极少数几个字反复出现（多样性过低），判为垃圾直接丢弃
    """
    t = (text or "").strip()
    if not t:
        return ""
    t = re.sub(r"(.)\1{2,}", r"\1", t)

    cjk = [c for c in t if "\u4e00" <= c <= "\u9fff"]
    if len(cjk) >= 8:
        # 不同汉字占比过低 = 在同一个字上打转
        ratio = len(set(cjk)) / len(cjk)
        if ratio < 0.25:
            return ""
    return t


def strip_repeated_prefix(new: str, prev: str) -> str:
    """若新句子以旧句开头（whisper 重叠解码常见），去掉重复部分。"""
    if not prev:
        return new
    n = new.lower()
    p = prev.lower()
    if len(n) > len(p) and n.startswith(p):
        return new[len(prev):].strip()
    return new


# ------------------------------------------------------------------ ASR 引擎
@dataclass
class AsrResult:
    text: str
    no_speech: float
    avg_logprob: float
    ts: float


class AsrEngine:
    """faster-whisper 封装。懒加载，线程内复用。"""

    def __init__(self, cfg, log=None):
        self.cfg = cfg
        self.log = log or (lambda *_: None)
        self._model = None
        self._lock = threading.Lock()
        self.load_sec = 0.0

    def load(self):
        with self._lock:
            if self._model is not None:
                return self
            path = self.cfg.resolve(self.cfg.asr_model)
            if not os.path.isdir(path):
                raise FileNotFoundError(
                    f"识别模型不存在：{path}\n请先运行 tools/download_models.py 下载模型。")
            t0 = time.time()
            from faster_whisper import WhisperModel
            self._model = WhisperModel(
                path, device="cpu", compute_type=self.cfg.compute_type,
                cpu_threads=self.cfg.threads, num_workers=1,
            )
            self.load_sec = time.time() - t0
            self.log(f"识别模型加载完成（{os.path.basename(path)}, {self.cfg.compute_type}, "
                     f"{self.cfg.threads}线程, {self.load_sec:.1f}s）")
        return self

    def transcribe(self, audio: np.ndarray, language: str = "en") -> AsrResult:
        if self._model is None:
            self.load()
        audio = np.ascontiguousarray(audio, dtype=np.float32)
        segs, info = self._model.transcribe(
            audio,
            language=language,
            beam_size=self.cfg.asr_beam_size,
            vad_filter=False,
            condition_on_previous_text=False,
            word_timestamps=False,
            without_timestamps=True,
            temperature=0.0 if not self.cfg.asr_temperature_fallback else [0.0, 0.2, 0.4],
            initial_prompt=self.cfg.asr_initial_prompt or None,
            no_speech_threshold=self.cfg.asr_no_speech_threshold,
        )
        parts, nsp, logp = [], 0.0, 0.0
        for s in segs:
            parts.append(s.text)
            nsp = max(nsp, float(getattr(s, "no_speech_prob", 0.0) or 0.0))
            logp = min(logp, float(getattr(s, "avg_logprob", 0.0) or 0.0))
        text = clean_source(" ".join(parts))
        # 机械重复幻觉：整段丢弃，否则会翻出一条几十字的假字幕
        if looks_repetitive(text):
            text = ""
        return AsrResult(text=text, no_speech=nsp, avg_logprob=logp, ts=time.monotonic())


# ------------------------------------------------------------------ 翻译引擎
class TranslatorEngine:
    """MarianMT en->zh 封装（torch，本地推理）。"""

    def __init__(self, cfg, log=None):
        self.cfg = cfg
        self.log = log or (lambda *_: None)
        self._tok = None
        self._model = None
        self._torch = None
        self._lock = threading.Lock()
        self.load_sec = 0.0

    def load(self):
        with self._lock:
            if self._model is not None:
                return self
            path = self.cfg.resolve(self.cfg.mt_model)
            if not os.path.isdir(path):
                raise FileNotFoundError(
                    f"翻译模型不存在：{path}\n请先运行 tools/download_models.py 下载模型。")
            t0 = time.time()
            import torch
            torch.set_num_threads(max(1, self.cfg.threads // 2))
            from transformers import MarianMTModel, MarianTokenizer
            self._torch = torch
            self._tok = MarianTokenizer.from_pretrained(path, local_files_only=True)
            self._model = MarianMTModel.from_pretrained(path, local_files_only=True).eval()
            self.load_sec = time.time() - t0
            self.log(f"翻译模型加载完成（{os.path.basename(path)}, {self.load_sec:.1f}s）")
        return self

    def translate_batch(self, texts: list[str]) -> list[str]:
        texts = [t for t in texts if t.strip()]
        if not texts:
            return []
        if self._model is None:
            self.load()
        torch = self._torch
        with torch.inference_mode():
            batch = self._tok(texts, return_tensors="pt", padding=True,
                              truncation=True, max_length=400)
            # 输出上限跟着输入走：固定 220 token 时，短句/噪声输入会
            # 一直生成到上限，出现「会议排排排会议会会」这种重复幻觉
            # （实测出现过）。中文约英文 1.2~1.6 倍长度，留 3 倍足够。
            in_tokens = int(batch["input_ids"].shape[1])
            cap = min(int(self.cfg.mt_max_tokens), max(24, in_tokens * 3))
            out = self._model.generate(
                **batch,
                max_new_tokens=cap,
                num_beams=self.cfg.mt_beam_size,
                no_repeat_ngram_size=3,
                repetition_penalty=1.15,
            )
            raw = self._tok.batch_decode(out, skip_special_tokens=True)
        from .postprocess import apply_fixes
        return [_dedupe_repeat(apply_fixes(clean_translation(r))) for r in raw]

    def translate(self, text: str) -> str:
        r = self.translate_batch([text])
        return r[0] if r else ""


# ------------------------------------------------------------------ 合并小片段
def merge_short(segments: list[str], min_chars: int = 28, max_chars: int = 220) -> list[str]:
    """把过短的片段合并，避免逐词蹦字幕。"""
    out: list[str] = []
    buf = ""
    for s in segments:
        s = s.strip()
        if not s:
            continue
        if not buf:
            buf = s
        else:
            buf = (buf + " " + s).strip()
        # 以句末标点结尾则收束
        ends = buf.endswith((".", "?", "!", "…", '."', '?"', '!"'))
        if len(buf) >= min_chars and (ends or len(buf) >= max_chars):
            out.append(buf)
            buf = ""
    if buf and len(buf) >= 8:
        out.append(buf)
    return out
