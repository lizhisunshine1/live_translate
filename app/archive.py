"""按日期归档：原始音频 + 英文原文 + 中文译文。

目录结构：
    <archive_dir>/
        2026-11-08/
            000001_103512.wav      原始音频片段
            000001_103512.txt      该段的英文原文 + 中文译文
            transcript.txt         当天全部记录，按时间顺序追加
            2026-11-08.md          同样的内容，合并成一份可读文稿

文件名前缀是递增序号 + 时分秒，所以按文件名排序天然就是时间顺序。
"""
from __future__ import annotations

import os
import threading
import time
import wave
from datetime import datetime

import numpy as np


class Archive:
    """线程安全的按日期归档器。"""

    def __init__(self, root_dir: str, sample_rate: int = 16000,
                 save_audio: bool = True, save_lines: bool = True,
                 log=None):
        self.root = os.path.abspath(root_dir)
        self.sample_rate = sample_rate
        self.save_audio = save_audio
        self.save_lines = save_lines
        self.log = log or (lambda *_: None)
        self._lock = threading.Lock()

        self._seq = 0
        self._day = ""          # 当前日期字符串 2026-11-08
        self._day_dir = ""      # 当前日期目录绝对路径
        self._all_days: list[str] = []   # 本次运行用过的所有日期目录（跨天收尾用）
        self._session0 = 0.0    # 本次启动的 monotonic 起点

    # ---------------------------------------------------------------- 内部
    def _ensure_day_dir(self, now: datetime) -> str:
        """按当前日期返回目录，跨天时自动切换。"""
        day = now.strftime("%Y-%m-%d")
        if day != self._day:
            # 切换日期前，先把上一天整理成文稿（跨天时不丢前一天的 md）
            if self._day_dir:
                self._write_markdown(self._day, self._day_dir)
            self._day = day
            self._day_dir = os.path.join(self.root, day)
            os.makedirs(self._day_dir, exist_ok=True)
            if self._day_dir not in self._all_days:
                self._all_days.append(self._day_dir)
            self.log(f"[归档] 使用目录 {self._day_dir}")
        return self._day_dir

    def _write_wav(self, path: str, audio: np.ndarray):
        """float32 [-1,1] -> 16bit PCM WAV。"""
        pcm = np.clip(audio, -1.0, 1.0)
        pcm = (pcm * 32767.0).astype(np.int16)
        with wave.open(path, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(self.sample_rate)
            w.writeframes(pcm.tobytes())

    # ---------------------------------------------------------------- 对外
    def save(self, en: str, zh: str, audio: np.ndarray | None = None,
             wall_ts: float | None = None) -> str | None:
        """保存一条记录。返回该段的文本文件路径（失败返回 None）。

        en/zh   : 英文原文 / 中文译文
        audio   : 该段音频（float32, 16k, mono），None 则不存音频
        wall_ts : 这一段的挂钟时间戳（time.time()），None 用当前时间
        """
        if not self.root:
            return None
        try:
            now = datetime.fromtimestamp(wall_ts) if wall_ts else datetime.now()
            with self._lock:
                day_dir = self._ensure_day_dir(now)
                self._seq += 1
                # 文件名：序号_时分秒，保证按名排序即时间顺序
                stem = f"{self._seq:06d}_{now.strftime('%H%M%S')}"

                wav_name = f"{stem}.wav"
                if self.save_audio and audio is not None and len(audio) > 0:
                    try:
                        self._write_wav(os.path.join(day_dir, wav_name), audio)
                    except Exception as e:
                        self.log(f"[归档] 写音频失败: {e}")
                        wav_name = ""

                txt_path = os.path.join(day_dir, f"{stem}.txt")
                if self.save_lines:
                    with open(txt_path, "w", encoding="utf-8") as f:
                        f.write(f"时间: {now.strftime('%Y-%m-%d %H:%M:%S')}\n")
                        if wav_name:
                            f.write(f"音频: {wav_name}\n")
                        f.write(f"\n[EN] {en}\n[ZH] {zh}\n")

                # 当天汇总，按时间顺序追加
                with open(os.path.join(day_dir, "transcript.txt"), "a",
                          encoding="utf-8") as f:
                    f.write(f"[{now.strftime('%H:%M:%S')}] {en}\n"
                            f"            {zh}\n")

                if self.save_audio and wav_name:
                    return txt_path
                return txt_path
        except Exception as e:
            self.log(f"[归档] 保存失败: {e}")
            return None

    def _write_markdown(self, day: str, day_dir: str):
        """把某一天的 transcript.txt 整理成 Markdown 文稿。"""
        src = os.path.join(day_dir, "transcript.txt")
        if not os.path.exists(src):
            return
        try:
            with open(src, encoding="utf-8") as f:
                lines = f.read().strip().splitlines()
            md_path = os.path.join(day_dir, f"{day}.md")
            with open(md_path, "w", encoding="utf-8") as f:
                f.write(f"# {day} 实时字幕记录\n\n")
                for ln in lines:
                    if ln.startswith("["):
                        # 时间行 -> 加粗时间
                        t, txt = ln.split("]", 1)
                        f.write(f"\n**{t[1:]}**  {txt.strip()}\n")
                    else:
                        f.write(f"\n> {ln.strip()}\n")
            self.log(f"[归档] 已整理文稿 {md_path}")
        except Exception as e:
            self.log(f"[归档] 生成文稿失败: {e}")

    def close(self):
        """结束时把用过的每一天都整理成 Markdown 文稿。"""
        with self._lock:
            days = list(self._all_days)
            if self._day_dir and self._day_dir not in days:
                days.append(self._day_dir)
        for d in days:
            if os.path.isdir(d):
                self._write_markdown(os.path.basename(d), d)
