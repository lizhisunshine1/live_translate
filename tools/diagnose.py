"""一键体检：搞清楚「打开程序但看不到字幕」到底是哪一环的问题。

检查顺序（从底到顶，逐层排除）：
  1. Python / 依赖库是否齐
  2. 模型文件是否完整
  3. 有没有可用的回环采集设备
  4. 采集到的音频是不是全静音  ← 最常见的原因
  5. 显示配置是否会把字幕关掉（英文字号 0 等）

用法：python tools/diagnose.py
"""
from __future__ import annotations

import os
import sys

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)

OK = "[OK]  "
BAD = "[问题]"
WARN = "[注意]"
probs: list[str] = []


def line(tag: str, msg: str) -> None:
    print(f"  {tag} {msg}")


def section(title: str) -> None:
    print("\n" + "-" * 60)
    print(title)
    print("-" * 60)


def main() -> int:
    print("=" * 60)
    print("实时中文字幕 · 一键体检")
    print("=" * 60)
    print("提示：默认同时检查系统声音和麦克风；"
          "只看一种用 python tools/diagnose.py mic 或 loopback")

    # ---------------- 1. 依赖 ----------------
    section("1. 运行环境")
    line(OK, f"Python {sys.version.split()[0]}")
    missing = []
    for mod, pkg in [("numpy", "numpy"), ("faster_whisper", "faster-whisper"),
                     ("soundcard", "soundcard"), ("torch", "torch"),
                     ("transformers", "transformers"), ("tkinter", "tkinter")]:
        try:
            __import__(mod)
        except Exception:
            missing.append(pkg)
    if missing:
        line(BAD, "缺少依赖：" + ", ".join(missing))
        probs.append("安装依赖：pip install -r requirements.txt")
    else:
        line(OK, "依赖库齐全")

    # ---------------- 2. 模型 ----------------
    section("2. 模型文件")
    from app.config import Config
    cfg = Config()
    # 命令行第一个参数可指定音源：python diagnose.py mic / loopback / both
    _arg = sys.argv[1].lower() if len(sys.argv) > 1 else ""
    if _arg in ("mic", "microphone", "麦克风"):
        cfg.audio_source = "mic"
    elif _arg in ("both", "all", "两个", "同时"):
        cfg.audio_source = "both"
    elif _arg in ("loopback", "speaker", "扬声器", "系统声音"):
        cfg.audio_source = "loopback"
    for name, key in [("识别模型", cfg.asr_model), ("翻译模型", cfg.mt_model)]:
        p = cfg.resolve(key)
        if os.path.isdir(p) and os.listdir(p):
            size = sum(os.path.getsize(os.path.join(p, f))
                       for f in os.listdir(p)
                       if os.path.isfile(os.path.join(p, f)))
            line(OK, f"{name}：{key}（{size / 1048576:.0f} MB）")
        else:
            line(BAD, f"{name}缺失：{p}")
            probs.append("运行 tools/download_models.py 下载模型")

    # ---------------- 3. 采集设备 ----------------
    src = getattr(cfg, "audio_source", "loopback")
    is_mic = src == "mic"
    _title = {"mic": "真实麦克风", "both": "系统声音 + 麦克风"}.get(
        src, "系统声音回环")
    section(f"3. 采集设备（{_title}）")
    try:
        from app.audio_capture import list_input_devices
        devs = list_input_devices(src)
    except Exception as e:
        devs = []
        line(BAD, f"枚举设备失败：{type(e).__name__}: {e}")
    if devs:
        for d in devs:
            line(OK, d)
    else:
        line(BAD, "没有可用的设备" + ("（未检测到录音设备）" if is_mic else ""))
        probs.append("确认麦克风已连接并启用" if is_mic
                     else "确认声音输出设备已启用（蓝牙耳机要先放点声音激活）")

    # ---------------- 4. 实际音量 ----------------
    section("4. 音频输入电平（关键）")

    def probe(source_name: str, seconds: float):
        """采集某一路，返回 (最大电平, 设备名)。"""
        import numpy as np
        import time as _t
        from app.audio_capture import open_input
        dev = open_input("", source_name)
        lv = []
        t0 = _t.time()
        with dev.recorder(samplerate=cfg.sample_rate, channels=1,
                          blocksize=cfg.block_frames) as rec:
            while _t.time() - t0 < seconds:
                d = rec.record(numframes=cfg.block_frames)
                if d is None or len(d) == 0:
                    continue
                m = (d[:, 0] if d.ndim > 1 else d).astype(np.float32)
                lv.append(float(np.sqrt(np.mean(m * m) + 1e-12)))
        return (max(lv) if lv else 0.0), dev.name

    if src == "both":
        print("  分别采集两路各 3 秒。**请同时播放视频并说话**，两路都应有电平。\n")
        try:
            sys_lv, sys_name = probe("loopback", 3.0)
            print(f"    系统声音  {sys_name}")
            print(f"             最大电平 {sys_lv:.6f}")
            mic_lv, mic_name = probe("mic", 3.0)
            print(f"    麦克风    {mic_name}")
            print(f"             最大电平 {mic_lv:.6f}")
            print()
            sys_ok = sys_lv > 1e-6
            mic_ok = mic_lv > 1e-6
            if sys_ok and mic_ok:
                line(OK, "两路都有声音，混合采集正常")
            elif sys_ok:
                line(WARN, "系统声音正常；麦克风没有声音")
                print("        → 检查 Windows「隐私 → 麦克风」是否允许桌面应用")
                print("        → 说话时靠近麦克风，或调高输入音量")
                probs.append("麦克风没有采集到声音（系统声音可用）")
            elif mic_ok:
                line(WARN, "麦克风正常；系统声音没有声音")
                print("        → 视频没播 / 静音 / 走了别的输出设备（蓝牙耳机等）")
                probs.append("系统声音没有采集到（麦克风可用）")
            else:
                line(BAD, "两路都是静音")
                probs.append("系统声音和麦克风都没有收到声音")
        except Exception as e:
            line(BAD, f"采集失败：{type(e).__name__}: {e}")
            probs.append("采集设备被占用或无权限")
    else:
        if is_mic:
            print("  下面会采集 4 秒。**请现在正常说话**（说什么都行）。")
        else:
            print("  下面会采集 4 秒。**请现在播放一段有声音的视频**。")
        print("  如果电平一直是 -120dB / 0.000，说明没有声音进来。\n")
        try:
            mx, dev_name = probe(src, 4.0)
            if mx <= 1e-6:
                line(BAD, f"全程静音（最大电平 {mx:.6f}）")
                print("\n      这就是「程序开着但永远没字幕」的直接原因。请检查：")
                if is_mic:
                    print("        a) 真的在说话？对着麦克风正常音量说几句")
                    print(f"        b) 麦克风是不是这个：{dev_name}")
                    print("        c) Windows「设置 → 隐私 → 麦克风」允许桌面应用访问")
                    print("        d) 麦克风没有被静音、输入音量不是 0")
                else:
                    print("        a) 视频真的在播放？音量不是 0 / 没静音？")
                    print(f"        b) 声音输出设备是不是这个：{dev_name}")
                    print("           （插了蓝牙耳机 / USB 声卡时，声音走那边，这里采不到）")
                    print("        c) Windows「设置 → 系统 → 声音」确认默认输出")
                    print("        d) 浏览器标签页没有单独静音")
                probs.append("当前没有声音被采集到")
            elif mx < (0.002 if is_mic else 0.01):
                line(WARN, f"有信号但偏弱（最大电平 {mx:.6f}）")
                if is_mic:
                    print("        麦克风增益偏低时，可在 Windows 声音设置里调高输入音量，")
                    print("        或靠近麦克风说话。识别仍可能可用，先试跑一下。")
                else:
                    probs.append("采集音量偏低，可能听不清")
            else:
                line(OK, f"采集正常（最大电平 {mx:.4f}）")
        except Exception as e:
            line(BAD, f"采集失败：{type(e).__name__}: {e}")
            probs.append("采集设备被占用或无权限")

    # ---------------- 5. 显示配置 ----------------
    section("5. 显示配置")
    line(OK if cfg.font_size_en > 0 else WARN,
         f"英文字号 {cfg.font_size_en}"
         + ("（0 = 不显示英文原文）" if cfg.font_size_en <= 0 else ""))
    line(OK, f"中文字号 {cfg.font_size_zh}｜同屏 {cfg.max_lines} 行")
    line(OK, f"字幕条透明度 {cfg.bg_opacity}｜距底部 {cfg.bottom_margin}px")
    if cfg.font_size_en <= 0:
        probs.append("英文字号是 0，所以只显示中文。想看到英文改成 20")

    # ---------------- 结论 ----------------
    print("\n" + "=" * 60)
    if probs:
        print("体检发现以下问题：")
        for i, p in enumerate(probs, 1):
            print(f"  {i}. {p}")
        print("\n提示：新版本在「长时间收不到声音」时会直接在字幕条上")
        print("      显示提醒，不会让你对着空窗口等。")
    else:
        print("全部正常！如果字幕仍不出现，用详细日志看：")
        print("    python main.py -v")
    print("=" * 60)
    return 0 if not probs else 2


if __name__ == "__main__":
    sys.exit(main())
