"""测「每段短音频」的识别开销：whisper 内部固定跑 30s 窗口，
所以短句的单位成本远高于长音频。这个测试决定分段策略。"""
import os
import sys
import time
import wave

import numpy as np

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def load_wav(path):
    with wave.open(path, "rb") as w:
        return np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0


def main():
    from faster_whisper import WhisperModel
    audio = load_wav(os.path.join(BASE, "tools", "sample16k.wav"))

    # 截取不同长度的片段
    clips = {
        "2s": audio[0:32000],
        "4.3s": audio[0:68800],
        "6s": audio[0:96000],
        "9s": audio[0:144000],
        "30s": audio[0:480000],
    }

    for name, ct in [("whisper-base-en", "int8"), ("whisper-small-en", "int8")]:
        p = os.path.join(BASE, "models", name)
        if not os.path.exists(os.path.join(p, "model.bin")):
            continue
        t0 = time.time()
        m = WhisperModel(p, device="cpu", compute_type=ct, cpu_threads=6, num_workers=1)
        load = time.time() - t0
        # warmup
        for _ in range(2):
            list(m.transcribe(audio[:32000], language="en", beam_size=1,
                              without_timestamps=True, condition_on_previous_text=False)[0])
        print(f"\n### {name} (load {load:.1f}s)")
        for cname, clip in clips.items():
            ts = []
            for _ in range(3):
                t0 = time.time()
                segs, _ = m.transcribe(clip, language="en", beam_size=1,
                                       without_timestamps=True,
                                       condition_on_previous_text=False,
                                       vad_filter=False)
                txt = " ".join(s.text for s in segs)
                ts.append(time.time() - t0)
            dur = len(clip) / 16000
            print(f"  {cname:>6}: {np.median(ts)*1000:6.0f}ms  (音频 {dur:.1f}s, RTF {np.median(ts)/dur:.2f})")
        del m


if __name__ == "__main__":
    main()
