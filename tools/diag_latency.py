"""测量「说话结束 → 英文上屏」的真实延迟，并诊断 VAD 是否把多句合并。

关键：要模拟真实对话节奏（一句接一句、中间只有短停顿），
而不是把一条长音频直接喂进去——后者无法暴露合并问题。

用法：python tools/diag_latency.py            # 默认回环音源
      python tools/diag_latency.py mic        # 麦克风音源
"""
from __future__ import annotations

import glob
import os
import queue
import sys
import threading
import time
import wave

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)

import numpy as np  # noqa: E402

from app.audio_capture import AudioCapture  # noqa: E402
from app.config import Config  # noqa: E402
from app.pipeline import Pipeline  # noqa: E402


def load_segments(n: int = 6) -> list[np.ndarray]:
    """取若干段真实语音，模拟「一句接一句」。"""
    files = sorted(glob.glob(os.path.join(BASE, "recordings", "2026-11-08", "*.wav")))
    out = []
    for f in files[:n]:
        try:
            with wave.open(f) as w:
                sr = w.getframerate()
                a = np.frombuffer(w.readframes(w.getnframes()),
                                  dtype=np.int16).astype(np.float32) / 32768.0
            if sr != 16000:
                import scipy.signal as ss
                a = ss.resample(a, int(len(a) * 16000 / sr)).astype(np.float32)
            nz = np.nonzero(np.abs(a) > 0.005)[0]
            if len(nz):
                a = a[:nz[-1] + 1]          # 裁到语音真正结束
            if len(a) > 8000:
                out.append(a)
        except Exception:
            continue
    return out


def main() -> int:
    src = "mic" if (len(sys.argv) > 1 and sys.argv[1] == "mic") else "loopback"
    cfg = Config()
    cfg.audio_source = src
    cfg.archive_dir = None

    segs = load_segments(5)
    if not segs:
        print("没有测试音频")
        return 1

    print("=" * 70)
    print("延迟诊断：说话结束 → 英文上屏")
    print("=" * 70)
    print(f"音源: {'麦克风' if src == 'mic' else '系统回环'}")
    print(f"vad_silence_ms={cfg.vad_silence_ms}  "
          f"max_segment_sec={cfg.max_segment_sec}  "
          f"pending_timeout={cfg.pending_timeout_sec}")
    print(f"测试音频: {len(segs)} 段，时长 "
          + ", ".join(f"{len(s)/16000:.1f}s" for s in segs))
    print()

    events: list[dict] = []
    lock = threading.Lock()

    def on_sub(s):
        with lock:
            events.append({
                "t": time.monotonic(), "idx": s.idx, "en": s.en,
                "zh": s.zh, "final": s.final,
            })

    p = Pipeline(cfg, on_subtitle=on_sub, on_status=lambda m: None,
                 log=lambda m: None)
    print("加载模型…")
    # 只加载模型，不启动真实采集线程——否则它会和我手动喂的数据抢同一个 VAD
    p.on_status("正在加载模型…")
    p.asr.load()
    mt_ready = threading.Event()

    def load_mt():
        try:
            p.mt.load()
        finally:
            mt_ready.set()
    threading.Thread(target=load_mt, daemon=True).start()
    mt_ready.wait(180)
    p._t_asr.start()
    p._t_mt.start()
    p._running = True
    p.capture._warmup_until = 0
    time.sleep(0.3)
    print("就绪\n")

    blk = cfg.block_frames
    blk_sec = blk / 16000

    print("按真实对话节奏喂入（每句之间 0.6s 停顿）…\n")
    marks: list[tuple[int, float]] = []   # (序号, 语音结束时刻)

    for k, a in enumerate(segs):
        # 前置短静音（模拟句间停顿），尾部也留一点
        pre = np.random.randn(int(16000 * 0.6)).astype(np.float32) * 1e-5
        post = np.random.randn(int(16000 * 0.8)).astype(np.float32) * 1e-5
        sig = np.concatenate([pre, a, post])

        t_next = time.monotonic()
        voice_end = None
        for j in range(0, len(sig) - blk, blk):
            p.capture._feed(sig[j:j + blk])
            # 记录「语音块真正结束」的那一时刻（音频层面，用样本位置判断）
            if j + blk <= len(pre) + len(a):
                voice_end = time.monotonic()
            t_next += blk_sec
            d = t_next - time.monotonic()
            if d > 0:
                time.sleep(d)
        marks.append((k + 1, voice_end or time.monotonic()))

    # 等剩余处理完
    time.sleep(3)
    p.stop()

    with lock:
        evs = list(events)

    print("-" * 70)
    print(f"{'句':>3} {'英文':>28} {'语音结束→上屏':>14}")
    print("-" * 70)

    used = set()
    rows = []
    for no, vend in marks:
        # 找这句话之后最早出现的英文中间态
        cand = [e for e in evs if not e["final"] and id(e) not in used
                and e["t"] >= vend - 0.1]
        if not cand:
            cand = [e for e in evs if not e["final"] and id(e) not in used]
        if not cand:
            print(f"{no:>3} {'（没出英文）':>28}")
            continue
        e = cand[0]
        used.add(id(e))
        dt = e["t"] - vend
        rows.append(dt)
        txt = (e["en"] or "")[:26]
        flag = "  ← 偏慢" if dt > 1.8 else ""
        print(f"{no:>3} {txt:>28} {dt*1000:>11.0f}ms{flag}")

    if rows:
        print("\n" + "=" * 70)
        print(f"平均 {np.mean(rows)*1000:.0f}ms  中位 {np.median(rows)*1000:.0f}ms  "
              f"最大 {max(rows)*1000:.0f}ms")
        print()
        print("拆解：vad_silence_ms 只占 "
              f"{cfg.vad_silence_ms}ms，识别约 1100ms，")
        print("      剩下的就是「被合并/暂存」吃掉的时间。")
        print("如果实测明显 > 1.6s，说明句子被 VAD 合并了，需要调小静音判定。")

    print("\n--- 事件流（看有没有一次吐出多句）---")
    for e in evs:
        tag = "英文" if not e["final"] else "中英"
        print(f"  [{tag}] idx={e['idx']:>2} {(e['en'] or '')[:50]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
