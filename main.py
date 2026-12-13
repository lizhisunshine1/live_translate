"""程序入口：桌面悬浮字幕。

用法：
    python main.py                # 默认参数启动
    python main.py --en           # 同时显示英文原文
    python main.py --list-devices # 列出可采集的设备
    python main.py --device 扬声器 # 指定采集设备
"""
from __future__ import annotations

import argparse
import os
import sys
import threading
import time
import tkinter as tk
import warnings

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

# 屏蔽第三方库的噪音警告：soundcard 的回环采集会持续刷 "data discontinuity"，
# transformers 会提示装 sacremoses，这些对用户没有意义，还会淹没真正的错误信息。
_IGNORE_PATTERNS = (
    "data discontinuity",
    "sacremoses",
    "max_new_tokens",
    "torch_dtype",
    "Loading weights",
    "Recommended: pip install",
)
_orig_showwarning = warnings.showwarning


def _quiet_showwarning(message, category, filename, lineno, file=None, line=None):
    text = f"{category.__name__}: {message}"
    if any(p in text for p in _IGNORE_PATTERNS):
        return
    _orig_showwarning(message, category, filename, lineno, file, line)


warnings.showwarning = _quiet_showwarning
warnings.filterwarnings("ignore", category=FutureWarning)

from app.config import Config  # noqa: E402
from app.overlay import SubtitleOverlay  # noqa: E402
from app.pipeline import Pipeline, Subtitle  # noqa: E402


def build_args():
    p = argparse.ArgumentParser(description="实时英语语音/视频 → 中文悬浮字幕（全本地）")
    p.add_argument("--device", default="", help="采集设备名关键字，默认用系统默认设备")
    p.add_argument("--source", choices=["both", "loopback", "mic"], default=None,
                   help="音源：both=系统声音+麦克风同时采集（默认），"
                        "loopback=只听电脑播放的声音，mic=只听麦克风")
    p.add_argument("--asr", default=None, help="识别模型目录名（默认 whisper-base-en）")
    p.add_argument("--en", dest="en", action="store_true", default=None,
                   help="显示英文原文（默认已开启，双字幕）")
    p.add_argument("--no-en", dest="en", action="store_false",
                   help="只显示中文字幕，不显示英文原文")
    p.add_argument("--no-en-first", dest="en_first", action="store_false",
                   default=None,
                   help="关闭「英文先上屏」：等译文一起出（默认是识别完就先显示英文，"
                        "译文到了再原地补中文）")
    p.add_argument("--font", type=int, default=None, help="中文字号，默认 26")
    p.add_argument("--font-en", type=int, default=None, help="英文字号，默认 20")
    p.add_argument("--bottom", type=int, default=None, help="距屏幕底部像素，默认 90")
    p.add_argument("--width", type=float, default=None, help="窗口宽度占屏比，默认 0.62")
    p.add_argument("--width-px", type=int, default=None, help="窗口固定宽度像素（优先于 --width）")
    p.add_argument("--height-px", type=int, default=None, help="窗口固定高度像素（0=自动）")
    p.add_argument("--no-remember-size", action="store_true",
                   help="不记住手动拖出的窗口尺寸")
    p.add_argument("--lines", type=int, default=None, help="同时显示几行，默认 3")
    p.add_argument("--threads", type=int, default=None, help="CPU 线程数")

    # ---- 翻译后端（本地 / 远程 OpenAI 协议）----
    p.add_argument("--mt", choices=["local", "openai", "free"], default=None,
                   help="翻译后端：local=本地模型，openai=大模型，"
                        "free=免Key在线接口(MyMemory等)。"
                        "实时默认 local，批量默认 openai")
    p.add_argument("--free-list", action="store_true",
                   help="列出免Key翻译候选并逐个测连通性后退出")
    p.add_argument("--api-base", default=None, metavar="URL",
                   help="远程 base_url，如 https://api.openai.com/v1")
    p.add_argument("--api-key", default=None, help="远程 API Key（也可用环境变量 OPENAI_API_KEY）")
    p.add_argument("--api-model", default=None, help="远程模型名，如 gpt-4o-mini / deepseek-chat")
    p.add_argument("--api-timeout", type=float, default=None, help="远程请求超时秒数，默认 12")

    p.add_argument("--list-devices", action="store_true",
                   help="列出可采集的设备（回环 + 麦克风）后退出")

    # ---- 批量视频转 ASS 字幕 ----
    p.add_argument("--batch", nargs="+", metavar="PATH", default=None,
                   help="批量模式：给视频文件或目录，转成同名 .ass 字幕后退出")
    p.add_argument("--recursive", "-r", action="store_true",
                   help="批量模式下递归子目录")
    p.add_argument("--out-dir", default=None, metavar="DIR",
                   help="字幕输出目录（默认与视频同目录）")
    p.add_argument("--overwrite", action="store_true",
                   help="批量模式下覆盖已有 .ass（默认跳过）")

    # ---- 大模型校准 ----
    p.add_argument("--calibrate", dest="calibrate", action="store_true", default=None,
                   help="启用大模型校准译文（批量模式默认启用）")
    p.add_argument("--no-calibrate", dest="calibrate", action="store_false",
                   help="不校准，直接用原始译文")
    p.add_argument("--calib-base", default=None, metavar="URL",
                   help="校准用的 base_url（默认复用 --api-base）")
    p.add_argument("--calib-key", default=None, help="校准用的 API Key")
    p.add_argument("--calib-model", default=None, help="校准用的模型名")
    p.add_argument("--calib-batch", type=int, default=None,
                   help="每批校准条数，默认 20")

    p.add_argument("--log", default=None, help="另存一份单文件日志（制表符分隔）")
    p.add_argument("--archive", default=None, metavar="DIR",
                   help="按日期归档的根目录（默认 ./recordings）")
    p.add_argument("--no-archive", action="store_true", help="不归档音频和文本")
    p.add_argument("--no-audio", action="store_true", help="归档时不保存音频，只存文本")
    p.add_argument("-v", "--verbose", action="store_true", help="打印详细日志")
    p.add_argument("--bench", action="store_true", help="只测模型速度，不启动界面")
    p.add_argument("--selftest", type=float, nargs="?", const=6.0, default=None,
                   metavar="SEC", help="自检模式：模型就绪后 SEC 秒自动退出（默认6）")
    return p.parse_args()


def apply_args(cfg: Config, a):
    if a.device:
        cfg.device_keyword = a.device
    if a.source:
        cfg.audio_source = a.source
    if a.en_first is not None:
        cfg.en_first = a.en_first
    if a.asr:
        cfg.asr_model = a.asr

    # 字号：默认按中文字号推导英文字号（0.77 倍视觉上最协调）
    if a.font:
        cfg.font_size_zh = a.font
    if a.font_en is not None:
        cfg.font_size_en = a.font_en
    elif a.font:
        cfg.font_size_en = max(11, int(cfg.font_size_zh * 0.77))

    # --no-en：只显示中文
    if a.en is False:
        cfg.font_size_en = 0

    if a.bottom is not None:
        cfg.bottom_margin = a.bottom
    if a.width is not None:
        cfg.width_ratio = a.width
    if a.width_px is not None:
        cfg.width_px = a.width_px
    if a.height_px is not None:
        cfg.height_px = a.height_px
    if a.no_remember_size:
        cfg.remember_window_size = False
    if a.lines:
        cfg.max_lines = max(1, a.lines)
    if a.threads:
        cfg.cpu_threads = a.threads
    if a.log:
        cfg.transcript_log = a.log

    # 按日期归档
    if a.no_archive:
        cfg.archive_dir = None
    elif a.archive:
        cfg.archive_dir = a.archive
    if a.no_audio:
        cfg.archive_audio = False

    # 翻译后端：本地 / 远程 OpenAI 协议
    if a.mt:
        cfg.mt_backend = a.mt
    if a.api_base:
        cfg.remote_base_url = a.api_base
    if a.api_model:
        cfg.remote_model = a.api_model
    if a.api_timeout is not None:
        cfg.remote_timeout = a.api_timeout
    # API Key 优先用命令行，其次环境变量（避免把密钥写进 bat）
    cfg.remote_api_key = (a.api_key
                          or os.environ.get("OPENAI_API_KEY")
                          or cfg.remote_api_key)
    # 只给了 api-key/model 但没显式 --mt，就自动切到远程，省得用户还要多打一个参数
    if not a.mt and (a.api_key or a.api_model or a.api_base):
        cfg.mt_backend = "openai"

    # 大模型校准
    if a.calibrate is not None:
        cfg.calibrate = a.calibrate
    if a.calib_base:
        cfg.calibrate_base_url = a.calib_base
    if a.calib_key:
        cfg.calibrate_api_key = a.calib_key
    if a.calib_model:
        cfg.calibrate_model = a.calib_model
    if a.calib_batch:
        cfg.calibrate_batch_size = max(1, a.calib_batch)
    # 校准也支持环境变量
    if not cfg.calibrate_api_key:
        cfg.calibrate_api_key = os.environ.get("OPENAI_API_KEY", "")
    if a.overwrite:
        cfg.skip_existing = False

    if a.selftest is not None:
        cfg.selftest_sec = a.selftest
    cfg.verbose = a.verbose
    return cfg


def main():
    a = build_args()

    if a.free_list:
        from app.free_mt import PROVIDERS, FreeWebTranslator
        from app.config import Config as _C
        c = _C()
        tr = FreeWebTranslator(c)
        print("免 Key 翻译候选（直接实测连通性）：\n")
        sample = "Hello, this is a test of the translation service."
        for pid, (name, fn, default_on) in PROVIDERS.items():
            mark = "默认启用" if default_on else "默认关闭"
            t0 = time.time()
            try:
                fn(sample, c.free_mt_timeout)
                print(f"  [可用] {name:<26} {time.time()-t0:5.2f}s  ({mark})")
            except Exception as e:
                print(f"  [不可用] {name:<24} {time.time()-t0:5.2f}s  "
                      f"({mark}) {type(e).__name__}")
        print("\n用法：--mt free（自动按顺序降级）")
        return 0

    if a.list_devices:
        from app.audio_capture import list_loopback_devices, list_mic_devices
        loops = list_loopback_devices()
        mics = list_mic_devices()
        print("系统声音回环（--source loopback，默认）：")
        if loops:
            for n in loops:
                print("  -", n)
        else:
            print("  （无）")
        print("\n麦克风（--source mic）：")
        if mics:
            for n in mics:
                print("  -", n)
        else:
            print("  （无，未检测到录音设备）")
        print("\n默认同时采集两者（--source both），无需任何参数。")
        print("只想听一种：--source loopback（仅系统声音）/ --source mic（仅麦克风）")
        return 0

    cfg = apply_args(Config(), a)

    if a.bench:
        return run_bench(cfg)

    # 批量视频转字幕模式（不开界面）
    if a.batch:
        from app.batch_subs import run_batch
        stats = run_batch(a.batch, cfg, recursive=a.recursive,
                          out_dir=a.out_dir, log=print)
        return 0 if stats["fail"] == 0 else 1

    # 实时悬浮字幕模式。
    # 实时场景每句都要同步等翻译，用远程大模型一旦代理抖动就是「一卡一卡」，
    # 所以**默认走本地模型**（单句 140–450ms，稳定）。想用远程可显式
    # 加 --mt openai（或给 --api-* 参数），并会保留自动降级兜底。
    if not a.mt and not (a.api_key or a.api_model or a.api_base):
        cfg.mt_backend = "local"
        cfg.remote_stream = True     # 显式指定远程时仍然默认流式

    return run_gui(cfg)


def run_bench(cfg: Config):
    """不显示界面，直接测模型加载与推理速度。"""
    import time
    import numpy as np
    from app.transcriber import AsrEngine, TranslatorEngine

    print(f"CPU 线程数: {cfg.threads}")
    asr = AsrEngine(cfg, log=print)
    mt = TranslatorEngine(cfg, log=print)

    t0 = time.time()
    asr.load()
    print(f"ASR 加载 {time.time()-t0:.1f}s")
    t0 = time.time()
    mt.load()
    print(f"MT  加载 {time.time()-t0:.1f}s")

    print("\n翻译测试：")
    sents = [
        "So this is basically how the whole system works.",
        "The results were surprising, to say the least.",
        "We need to understand what the encoder actually does.",
    ]
    t0 = time.time()
    zhs = mt.translate_batch(sents)
    dt = time.time() - t0
    for s, z in zip(sents, zhs):
        print(f"  EN {s}\n  ZH {z}")
    print(f"  批量翻译 {dt*1000:.0f}ms / {dt/len(sents)*1000:.0f}ms 每句")

    print("\n识别速度测试（用合成音频）：")
    import wave
    wav = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                       "tools", "sample16k.wav")
    if os.path.exists(wav):
        with wave.open(wav, "rb") as w:
            audio = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0
        t0 = time.time()
        r = asr.transcribe(audio)
        dt = time.time() - t0
        dur = len(audio) / 16000
        print(f"  音频 {dur:.1f}s → 识别 {dt:.2f}s  RTF={dt/dur:.3f}")
        print(f"  结果: {r.text}")
    else:
        print("  缺少测试音频，跳过")
    return 0


def run_gui(cfg: Config):
    import app.pipeline as pl_mod
    from app.overlay import SubtitleOverlay as _Ov

    root = tk.Tk()
    root.title("实时中文字幕")
    ov = _Ov(cfg, root)

    status = {"text": "正在启动…"}

    def on_subtitle(sub: Subtitle):
        # 从工作线程安全地丢回 UI 线程。
        # final=False 是「只有英文」的中间态，先占位显示；
        # final=True 且 idx 已存在时走 update_zh 原地补中文，不新增一行。
        if sub.final:
            root.after(0, lambda: ov.update_zh(sub.idx, sub.zh, sub.en))
        else:
            root.after(0, lambda: ov.push(sub.zh, sub.en, idx=sub.idx,
                                          final=False))

    def on_status(msg: str):
        status["text"] = msg
        if cfg.verbose:
            print("[状态]", msg)
        # 启动阶段把状态显示在字幕条上，让用户看到进度。
        # 「没收到声音」这类诊断必须强制显示——否则一旦有过字幕，
        # set_status 会被跳过，用户就完全看不到为什么不工作。
        if not msg:
            return
        urgent = ("没收到" in msg) or ("采集" in msg and "失败" in msg) \
            or ("中断" in msg) or ("不可用" in msg) or ("失败" in msg)
        root.after(0, lambda: ov.set_status(msg, force=urgent))

    pipeline = Pipeline(cfg, on_subtitle=on_subtitle, on_status=on_status,
                        log=lambda m: print(m) if cfg.verbose else None)

    def quit_app():
        pipeline.stop()
        try:
            root.destroy()
        except Exception:
            pass

    ov.quit_app = quit_app

    # 记录窗口：点击悬浮窗右上角的小按钮打开。
    # 延迟到第一次点击才创建（构造窗口要读磁盘、建控件，不拖慢启动）。
    _rec_win = {"obj": None}
    _dict = {"obj": None}

    def show_records():
        if pipeline.records is None:
            ov.push("记录功能未启用（records_dir 为空）", "")
            return
        from app.records_ui import RecordsWindow
        from app.dict import Dictionary
        if _dict["obj"] is None:
            _dict["obj"] = Dictionary(log=print if cfg.verbose else None)
        inst = RecordsWindow.open(
            root, pipeline.records, pipeline.vocab, _dict["obj"],
            log=print if cfg.verbose else None)
        _rec_win["obj"] = inst

    ov.show_records = show_records
    ov.toggle_english = lambda: (
        setattr(cfg, "font_size_en",
                0 if cfg.font_size_en > 0 else max(11, int(cfg.font_size_zh * 0.77))),
        ov.refont(0),
    )

    # 启动流水线（模型加载在后台，避免界面卡住）
    def boot():
        try:
            pipeline.start()
            if cfg.selftest_sec:
                # 等两个模型都真正就绪后再开始计时。
                # wait_ready 返回 False = 没等到（模型坏了/超时），
                # 不能照样打印「模型就绪」——那会误导成一切都好。
                if not pipeline.wait_ready(timeout=180):
                    print(f"[自检] 模型未就绪：{pipeline.fatal_error or '等待超时'}")
                    root.after(0, quit_app)
                    return
                print(f"[自检] 模型就绪，{cfg.selftest_sec}s 后自动退出")
                root.after(int(cfg.selftest_sec * 1000),
                           lambda: (print("[自检] 正常退出"), quit_app()))
                return
            # 识别模型加载失败 = 程序不可能出字幕。之前只把原因写在状态栏，
            # 窗口继续留着、采集继续跑，用户看到的就是「一直没字幕」，
            # 完全猜不到是报错（真实踩过：tokenizers 坏掉卡了一分钟以上）。
            # 这里停留一会儿让用户读完提示，然后主动退出。
            if pipeline.fatal_error:
                print("[启动失败]", pipeline.fatal_error)
                root.after(8000, quit_app)
        except Exception as e:
            print("[启动失败]", type(e).__name__, e)
            root.after(0, lambda: ov.push(f"启动失败：{e}", ""))
            root.after(8000, quit_app)

    threading.Thread(target=boot, daemon=True).start()

    # 快捷键：Esc 隐藏，Ctrl+Q 退出
    root.bind("<Escape>", lambda e: ov.hide())
    root.bind("<Control-q>", lambda e: quit_app())

    root.mainloop()
    pipeline.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main() or 0)
