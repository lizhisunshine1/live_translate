"""单独调试 VAD 断句：看每段切多长、切几句。"""
import os
import sys
import wave
import queue

import numpy as np

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)

from app.audio_capture import AudioCapture  # noqa: E402
from app.config import Config  # noqa: E402


def load_wav(p):
    with wave.open(p, "rb") as w:
        return np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0


def main():
    cfg = Config()
    q = queue.Queue()
    import threading
    stop = threading.Event()
    cap = AudioCapture(cfg, q, stop)
    print(f"block_ms={cap.block_ms} silence_blocks={cap.silence_blocks} "
          f"max_blocks={cap.max_blocks} min_samples={cap.min_samples} "
          f"pre={cap.pre_blocks} post={cap.post_blocks}")

    audio = load_wav(os.path.join(BASE, "tools", "sample16k.wav"))
    n = 0
    for i in range(0, len(audio), 1600):
        cap._feed(audio[i:i + 1600])
        n += 1
        if i % 16000 == 0:
            st, en = cap._thresholds()
            rms = float(np.sqrt(np.mean(audio[i:i+1600]**2)))
            print(f"  t={i/16000:5.1f}s rms={rms:.4f} nf={cap._noise_floor:.4f} "
                  f"th={st:.4f}/{en:.4f} speaking={cap._speaking} "
                  f"cur_len={cap._cur_len} segs={q.qsize()}")
    for _ in range(13):
        cap._feed(np.zeros(1600, dtype=np.float32))

    print(f"\n共切出 {q.qsize()} 段：")
    while not q.empty():
        s = q.get()
        print(f"  {s.duration:.2f}s  samples={len(s.audio)}")


if __name__ == "__main__":
    main()
