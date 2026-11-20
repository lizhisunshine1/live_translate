"""测「说话结束 → 英文字幕出来」的延迟（不含翻译）。

实时字幕的延迟由几段组成，任何一段慢都会让用户觉得「字幕滞后」：

  ┌─ 语音结束
  │    ① VAD 等待静音确认     ← vad_silence_ms（回环 420ms / 麦克风 672ms）
  │    ② 片段排队 + 攒批       ← 采集线程 → 识别线程的转手
  │    ③ whisper 识别          ← base.en int8，随音频长度增长
  │    ④ 出字幕
  └─ 用户看到英文字幕

本脚本用真实录音完整跑一遍，把 ①②③ 分别打出来，并给出总延迟分布。
不加载翻译模型，所以测的是纯 ASR 延迟。

用法：
    python tools/measure_latency.py                 # 回环模式，测 8 段
    python tools/measure_latency.py mic             # 麦克风模式
    python tools/measure_latency.py loopback 12     # 测 12 段
"""
from __future__ import annotations

import glob
import os
import queue
import statistics
import sys
import threading
import time
import wave

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)

import numpy as np  # noqa: E402

from app.audio_capture import AudioCapture  # noqa: E402
from app.config import Config  # noqa: E402
from app.transcriber import AsrEngine  # noqa: E402

# 可用的中文测试音频（真实人声，来自历史录音）
WAV_DIRS = [
    os.path.join(BASE, "recordings", "2026-11-08"),
    os.path.join(BASE, "recordings", "2026-11-12"),
]


def load_wavs(limit: int) -> list[np.ndarray]:
    files: list[str] = []
    for d in WAV_DIRS:
        files.extend(sorted(glob.glob(os.path.join(d, "*.wav"))))
    files = files[:limit]
    out = []
    for f in files:
        try:
            with wave.open(f) as w:
                sr = w.getframerate()
                a = np.frombuffer(w.readframes(w.getnframes()),
                                  dtype=np.int16).astype(np.float32) / 32768.0
            if sr != 16000:
                import scipy.signal as ss
                a = ss.resample(a, int(len(a) * 16000 / sr)).astype(np.float32)
            if len(a) > 1000:
                out.append(a)
        except Exception:
            continue
    return out


def main() -> int:
    source = sys.argv[1] if len(sys.argv) > 1 else "loopback"
    if source not in ("loopback", "mic"):
        print("第一个参数只能是 loopback 或 mic")
        return 1
    n_target = int(sys.argv[2]) if len(sys.argv) > 2 else 8

    cfg = Config()
    cfg.audio_source = source
    cfg.verbose = True

    print("=" * 66)
    print("实时 ASR 延迟测量（说话结束 → 英文字幕，不含翻译）")
    print("=" * 66)
    print(f"音源        : {'麦克风' if source == 'mic' else '系统声音回环'}")
    print(f"识别模型    : {cfg.asr_model} ({cfg.compute_type}, {cfg.threads} 线程)")
    print(f"VAD 静音判定: {cfg.vad_silence_ms}ms"
          + ("（麦克风模式额外 +260ms）" if source == "mic" else ""))
    print()

    print("加载识别模型…")
    asr = AsrEngine(cfg)
    t0 = time.time()
    asr.load()
    print(f"就绪，用时 {time.time() - t0:.1f}s\n")

    wavs = load_wavs(n_target)
    if not wavs:
        print("没找到测试音频（recordings/ 下有 wav 才能测）")
        return 1
    print(f"用 {len(wavs)} 段真实录音，逐段走完整链路…\n")

    q: queue.Queue = queue.Queue()
    stop = threading.Event()
    cap = AudioCapture(cfg, q, stop, on_status=lambda m: None)
    cap._warmup_until = 0          # 跳过启动学习期，否则前几秒不判语音
    blk = cfg.block_frames

    rows = []
    print(f"{'#':>3} {'音频':>6} {'①VAD':>7} {'②排队':>7} {'③识别':>7} "
          f"{'总计':>7}  识别结果")
    print("-" * 66)

    for i, a in enumerate(wavs, 1):
        # 模拟麦克风低增益（真机阵列麦克风实测峰值只有 0.01 左右）
        x = a * 0.02 + np.random.randn(len(a)).astype(np.float32) * 2e-5 \
            if source == "mic" else a

        # 前 1.5s / 后 1.5s 环境音，模拟真实说话的停顿边界
        silence = np.random.randn(16000 * int(1.5)).astype(np.float32) * 2e-5
        sig = np.concatenate([silence, x, silence])

        # 逐块喂给 VAD，并**按真实时长节流**（每块 32ms 就睡 32ms）。
        # 必须真实节流，原因有二：
        #   1. VAD 内部用 time.monotonic() 判断静音持续时长，
        #      喂太快会瞬间攒够「静音 420ms」而误断句；
        #   2. 只有实时喂，测出的 ①VAD 延迟才是用户实际感受到的值。
        t_last_voiced = time.monotonic()
        blk_sec = blk / 16000.0
        t_next = time.monotonic()
        for j in range(0, len(sig) - blk, blk):
            cap._feed(sig[j:j + blk])
            if cap._speaking:
                t_last_voiced = time.monotonic()
            # 按块时长节流，模拟真实采集节奏
            t_next += blk_sec
            sleep_for = t_next - time.monotonic()
            if sleep_for > 0:
                time.sleep(sleep_for)

        segs = []
        while True:
            try:
                segs.append(q.get_nowait())
            except queue.Empty:
                break
        if not segs:
            print(f"{i:>3} {len(a)/16000:>5.1f}s  ✗ VAD 未切出片段")
            continue

        seg = segs[0]
        # ① VAD 等待：语音结束 -> 片段产出
        vad_wait = seg.end_ts - t_last_voiced
        # ② 排队：片段产出 -> 开始识别
        t_asr0 = time.monotonic()
        排队 = t_asr0 - seg.end_ts
        # ③ 识别
        r = asr.transcribe(seg.audio)
        asr_sec = time.monotonic() - t_asr0
        total = vad_wait + 排队 + asr_sec
        rows.append((len(a) / 16000, vad_wait, 排队, asr_sec, total))

        print(f"{i:>3} {len(a)/16000:>5.1f}s {vad_wait*1000:>6.0f}ms "
              f"{排队*1000:>6.0f}ms {asr_sec*1000:>6.0f}ms {total*1000:>6.0f}ms  "
              f"{(r.text or '')[:30]}")

    stop.set()
    cap.join(timeout=2)

    if not rows:
        print("\n没有成功测到数据。")
        return 1

    print("\n" + "=" * 66)
    print("统计（说话结束 → 英文字幕）")
    print("=" * 66)
    names = ["① VAD 静音确认", "② 排队转手", "③ whisper 识别", "总计"]
    for k, name in enumerate(names):
        vals = [r[k] * 1000 for r in rows]
        if name == "总计":
            print(f"  {name:<18} 平均 {statistics.mean(vals):6.0f}ms   "
                  f"中位 {statistics.median(vals):6.0f}ms   "
                  f"最大 {max(vals):6.0f}ms")
        else:
            print(f"  {name:<18} 平均 {statistics.mean(vals):6.0f}ms   "
                  f"中位 {statistics.median(vals):6.0f}ms   "
                  f"最大 {max(vals):6.0f}ms")
    print()
    avg_total = statistics.mean(r[4] for r in rows) * 1000
    print(f"  → 平均延迟约 {avg_total/1000:.2f} 秒（不含翻译）")
    print()
    print("  可优化项：")
    print("   · ① 占大头时，调小 app/config.py 的 vad_silence_ms"
          f"（当前 {cfg.vad_silence_ms}ms）")
    print("   · ③ 偏慢时，换更小的 asr_model（whisper-base.en → tiny.en）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
