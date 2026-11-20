"""对比 whisper-base.en 与 SenseVoiceSmall 的速度和准确度。

为什么留着这个脚本：换识别模型是个反复出现的诱惑（比如看到某个模型
在中文聊天里很快），但「快」不等于「适合英文字幕」。这个脚本用同机同音频
给出可比数据，避免凭感觉换模型。

用法：
    python tools/compare_asr.py
    python tools/compare_asr.py /path/to/SenseVoiceSmall
"""
from __future__ import annotations

import glob
import os
import re
import sys
import time
import wave

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)

import numpy as np  # noqa: E402

# SenseVoice 模型路径：命令行参数 > 环境变量 > 常见默认位置
DEFAULT_SV = os.environ.get(
    "SENSEVOICE_DIR",
    os.path.join("models", "SenseVoiceSmall"),
)


def load(f: str) -> np.ndarray:
    with wave.open(f) as w:
        sr = w.getframerate()
        a = np.frombuffer(w.readframes(w.getnframes()),
                          dtype=np.int16).astype(np.float32) / 32768.0
    if sr != 16000:
        import scipy.signal as ss
        a = ss.resample(a, int(len(a) * 16000 / sr)).astype(np.float32)
    return a


def clean(t: str) -> str:
    return re.sub(r"<\|[^|]*\|>", "", t or "").strip()


def main() -> int:
    sv_path = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_SV
    if not os.path.isdir(sv_path):
        print(f"SenseVoice 模型不存在：{sv_path}")
        return 1

    from app.config import Config
    from app.transcriber import AsrEngine

    files = sorted(glob.glob(os.path.join(
        BASE, "recordings", "2026-11-08", "*.wav")))[:6]
    if not files:
        print("没有测试音频（recordings/2026-11-08/*.wav）")
        return 1
    audios = [(os.path.basename(f), load(f)) for f in files]

    print("加载 whisper-base.en…")
    w = AsrEngine(Config())
    w.load()

    print("加载 SenseVoiceSmall…")
    from funasr import AutoModel
    sv = AutoModel(model=sv_path, trust_remote_code=True, device="cpu",
                   disable_update=True, disable_pbar=True, log_level="ERROR")

    def run_sv(a: np.ndarray) -> str:
        r = sv.generate(input=a, language="en", use_itn=True, batch_size_s=60)
        return clean(r[0].get("text", "") if r else "")

    # 预热，排除库初始化的固定成本
    print("预热…\n")
    w.transcribe(audios[0][1])
    run_sv(audios[0][1])

    rows = []
    print("=" * 96)
    print(f"{'音频':>22} {'时长':>6} | {'whisper':>9} {'SenseVoice':>11}")
    print("=" * 96)
    for name, a in audios:
        t0 = time.monotonic()
        rw = w.transcribe(a)
        tw = (time.monotonic() - t0) * 1000

        t0 = time.monotonic()
        ts_text = run_sv(a)
        ts = (time.monotonic() - t0) * 1000

        rows.append((tw, ts))
        print(f"{name:>22} {len(a)/16000:>5.1f}s | {tw:>7.0f}ms {ts:>9.0f}ms")
        print(f"{'  whisper:':>22} {clean(rw.text)[:70]}")
        print(f"{'  sensevoice:':>22} {ts_text[:70]}")

    dw = np.array([r[0] for r in rows])
    ds = np.array([r[1] for r in rows])
    print("\n" + "=" * 96)
    print(f"whisper    平均 {dw.mean():.0f}ms  中位 {np.median(dw):.0f}ms  "
          f"最大 {dw.max():.0f}ms")
    print(f"SenseVoice 平均 {ds.mean():.0f}ms  中位 {np.median(ds):.0f}ms  "
          f"最大 {ds.max():.0f}ms")
    faster = "SenseVoice" if ds.mean() < dw.mean() else "whisper"
    ratio = max(dw.mean(), ds.mean()) / max(1e-6, min(dw.mean(), ds.mean()))
    print(f"\n→ {faster} 更快，约 {ratio:.2f}x")
    print("\n注意：速度只是一半，务必对比上面的识别文本。")
    print("实测结论（2026-11）：SenseVoice 快 15% 但英文错词漏句明显更多，")
    print("字幕场景仍建议 whisper-base.en。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
