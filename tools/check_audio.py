"""采集自检：确认「系统声音」或「麦克风」到底有没有被收到。

用途：打开字幕程序后一直没字幕，先用这个判断是「没声音进来」
还是「程序有问题」。它会实时打印电平条，放视频/说话时电平应该跟着跳。

用法：
    python tools/check_audio.py                 # 默认系统声音，采 10 秒
    python tools/check_audio.py 30              # 采 30 秒
    python tools/check_audio.py 10 mic          # 测麦克风
    python tools/check_audio.py 10 mic 阵列      # 指定麦克风关键字
"""
from __future__ import annotations

import os
import sys
import time

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)

import numpy as np  # noqa: E402

from app.audio_capture import (  # noqa: E402
    SOURCE_MIC, list_input_devices, open_input)
from app.config import Config  # noqa: E402


def bar(level: float, peak: float, width: int = 40) -> str:
    """把 RMS 电平画成一条可读的方块进度条。"""
    # -70dB ~ 0dB 映射到 0~width
    db = 20 * np.log10(max(level, 1e-9))
    frac = min(1.0, max(0.0, (db + 70) / 70))
    n = int(frac * width)
    return "#" * n + "." * (width - n)


def main() -> int:
    sec = float(sys.argv[1]) if len(sys.argv) > 1 else 10.0
    # 第二个参数：mic 表示测麦克风，否则当设备关键字
    arg2 = sys.argv[2].lower() if len(sys.argv) > 2 else ""
    if arg2 in ("mic", "microphone", "麦克风"):
        source, kw = SOURCE_MIC, (sys.argv[3] if len(sys.argv) > 3 else "")
    else:
        source, kw = "loopback", arg2
    is_mic = source == SOURCE_MIC

    print("=" * 62)
    print(f"{'麦克风' if is_mic else '系统声音'}采集自检")
    print("=" * 62)

    devs = list_input_devices(source)
    print(f"可用{'麦克风' if is_mic else '回环'}设备：")
    for d in devs:
        print("   -", d)
    if not devs:
        if is_mic:
            print("\n[严重] 没找到麦克风。")
            print("  → 确认麦克风已连接；Windows 设置 → 隐私 → 麦克风 允许桌面应用访问。")
        else:
            print("\n[严重] 一个回环设备都没找到。")
            print("  → Windows 需要声音输出设备处于启用状态；")
            print("    如果用的是蓝牙耳机/USB 声卡，先播点声音让它激活再试。")
        return 1

    try:
        mic = open_input(kw, source)
    except Exception as e:
        print(f"\n[错误] 打开采集设备失败：{type(e).__name__}: {e}")
        return 1
    print(f"\n正在采集：{mic.name}")
    if is_mic:
        print(f"时长 {sec:.0f}s。**现在请正常说话**，观察下面的电平条。\n")
    else:
        print(f"时长 {sec:.0f}s。现在请播放一段有声音的视频，观察下面的电平条。\n")

    cfg = Config()
    sr, block = cfg.sample_rate, cfg.block_frames
    levels: list[float] = []
    t0 = time.time()
    try:
        with mic.recorder(samplerate=sr, channels=1, blocksize=block) as rec:
            while time.time() - t0 < sec:
                data = rec.record(numframes=block)
                if data is None or len(data) == 0:
                    continue
                mono = (data[:, 0] if data.ndim > 1 else data).astype(np.float32)
                rms = float(np.sqrt(np.mean(mono * mono) + 1e-12))
                peak = float(np.max(np.abs(mono)))
                levels.append(rms)
                db = 20 * np.log10(max(rms, 1e-9))
                print(f"\r  {bar(rms, peak)} {db:6.1f}dB peak={peak:.3f}",
                      end="", flush=True)
    except KeyboardInterrupt:
        print("\n\n（已手动停止）")
    except Exception as e:
        print(f"\n\n[错误] 采集中断：{type(e).__name__}: {e}")
        return 1

    print("\n")
    if not levels:
        print("[失败] 一帧音频都没读到。")
        return 1

    arr = np.array(levels)
    mx, mean = float(arr.max()), float(arr.mean())
    print("=" * 62)
    print(f"帧数 {len(arr)}｜最大 RMS {mx:.6f}｜平均 RMS {mean:.6f}")
    # 麦克风的原始电平本来就比系统回环小一个量级（实测峰值 0.01 很常见），
    # 用同一个 0.01 阈值判断会把正常的麦克风误报成「太弱」。
    weak = 0.002 if is_mic else 0.01
    if mx <= 1e-6:
        print("\n[结论] 全程静音（音频恒为 0）")
        print("  这就是「程序开着但永远没字幕」的原因。请依次检查：")
        if is_mic:
            print("   1. 真的在说话、且对着麦克风正常音量")
            print("   2. 麦克风是不是这个设备：", mic.name)
            print("   3. Windows 设置 → 隐私 → 麦克风，允许桌面应用访问")
            print("   4. 麦克风没有被静音、输入音量不是 0")
        else:
            print("   1. 视频真的在播放、且不是静音/音量 0")
            print("   2. 声音输出是不是这个设备：", mic.name)
            print("      （插了蓝牙耳机/USB 声卡时，声音会走那边，这里就采不到）")
            print("   3. Windows 设置 → 系统 → 声音，确认默认输出设备")
            print("   4. 浏览器标签页没有单独静音")
        return 2
    if mx < weak:
        print("\n[结论] 有信号但偏弱")
        if is_mic:
            print(f"  麦克风峰值 {mx:.6f}，低于常用的 {weak}。可在 Windows")
            print("  声音设置里调高「输入音量」，或靠近麦克风说话。")
        else:
            print("  可能系统音量太低，或只在放很轻的背景音。调大音量再看。")
        return 0
    print("\n[结论] 声音采集正常，程序可以正常工作。")
    print("  如果此时字幕程序还是没有字幕，问题在识别/翻译环节，")
    print("  用 python main.py -v 看详细日志。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
