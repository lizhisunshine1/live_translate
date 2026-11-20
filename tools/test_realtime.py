"""真实速率端到端测试：按实时速度喂音频，测真实延迟。

这个测试才是真正反映使用体验的：音频 1:1 速率播放，
VAD 边切边识别边翻译，测每句字幕延迟。
"""
import os
import queue
import sys
import threading
import time
import wave

import numpy as np

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)

from app.audio_capture import AudioCapture  # noqa: E402
from app.config import Config  # noqa: E402
from app.pipeline import Pipeline  # noqa: E402


def load_wav(path):
    with wave.open(path, "rb") as w:
        return np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0


def main():
    cfg = Config()
    cfg.verbose = False

    audio = load_wav(os.path.join(BASE, "tools", "sample16k.wav"))
    sr = cfg.sample_rate
    print(f"音频 {len(audio)/sr:.1f}s，按 {1.0:.1f}x 实时速率播放\n")

    rows = []

    def on_sub(sub):
        rows.append(sub)
        bar = "█" * int(min(sub.latency, 6) * 6)
        print(f"  [{sub.latency:4.2f}s] {bar:<36} {sub.zh}")

    pipe = Pipeline(cfg, on_subtitle=on_sub, log=print)
    t0 = time.time()
    pipe.asr.load()
    pipe.mt.load()
    print(f"（模型加载 {time.time()-t0:.0f}s，真实使用时界面早已显示）\n")

    cap = AudioCapture(cfg, pipe.seg_q, pipe.stop_event)
    pipe._t_asr.start()
    pipe._t_mt.start()

    # 真实速率喂入
    blk = cfg.block_frames
    t_start = time.monotonic()
    i = 0
    while i < len(audio):
        cap._feed(audio[i:i + blk])
        i += blk
        # 用挂钟对齐，模拟实时
        target = t_start + i / sr
        now = time.monotonic()
        if target > now:
            time.sleep(target - now)

    # 尾部静音收尾
    for _ in range(30):
        cap._feed(np.zeros(blk, dtype=np.float32))
        time.sleep(blk / sr)

    # 等排空
    deadline = time.time() + 20
    while time.time() < deadline:
        if pipe.seg_q.empty() and pipe.text_q.empty():
            time.sleep(0.8)
            if pipe.seg_q.empty() and pipe.text_q.empty():
                break
        time.sleep(0.2)

    pipe.stop_event.set()
    time.sleep(0.3)

    print(f"\n=== {len(rows)} 条字幕 ===")
    if rows:
        lat = np.array([r.latency for r in rows])
        print(f"延迟  平均 {lat.mean():.2f}s  中位 {np.median(lat):.2f}s  最大 {lat.max():.2f}s")
    a, b = pipe.stats["asr_sec"], pipe.stats["audio_sec"]
    print(f"识别 RTF {a/max(b,1e-9):.3f}（<1 才追得上实时）")
    print(f"翻译平均 {pipe.stats['mt_sec']/max(len(rows),1)*1000:.0f}ms/句")


if __name__ == "__main__":
    main()
