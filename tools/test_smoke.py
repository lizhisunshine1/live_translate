"""主程序冒烟测试：启动 GUI + 模型，播放合成音频，确认字幕真的出现。

用 WASAPI 回放 sample16k.wav 到默认扬声器，程序从回环采集，
形成完整闭环验证（这正是用户真实使用路径）。
"""
import os
import sys
import threading
import time

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)


def play_wav_async(path, stop_evt):
    """用 soundcard 把 wav 播到默认扬声器。"""
    import soundcard as sc
    import numpy as np
    import wave

    with wave.open(path, "rb") as w:
        sr = w.getframerate()
        data = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0
    spk = sc.default_speaker()
    with spk.player(samplerate=sr, channels=1) as p:
        i = 0
        blk = 1024
        while i < len(data) and not stop_evt.is_set():
            p.play(data[i:i + blk])
            i += blk
    return True


def main():
    import tkinter as tk
    from app.config import Config
    from app.overlay import SubtitleOverlay
    from app.pipeline import Pipeline

    cfg = Config()
    cfg.verbose = True
    cfg.max_lines = 3
    cfg.font_size_en = 15

    root = tk.Tk()
    root.title("smoke")
    ov = SubtitleOverlay(cfg, root)
    ov.quit_app = lambda: root.destroy()
    ov.toggle_english = lambda: None

    seen = []

    def on_sub(sub):
        seen.append(sub)
        root.after(0, lambda: ov.push(sub.zh, sub.en))
        print(f"  >>> [{sub.latency:.2f}s] {sub.zh}")

    pipe = Pipeline(cfg, on_subtitle=on_sub, log=print)

    def boot():
        try:
            print("加载模型…")
            pipe.start()
            print("模型就绪，开始播放测试音频")
            stop = threading.Event()
            threading.Thread(target=play_wav_async, daemon=True,
                             args=(os.path.join(BASE, "tools", "sample16k.wav"), stop)).start()
            root.after(0, lambda: schedule_stop(stop))
        except Exception as e:
            print("启动失败:", type(e).__name__, e)
            root.after(0, root.destroy)

    def schedule_stop(stop):
        def fin():
            stop.set()
            time.sleep(1.0)
            pipe.stop()
            print(f"\n共 {len(seen)} 条字幕")
            root.destroy()
        root.after(30000, fin)

    threading.Thread(target=boot, daemon=True).start()
    root.mainloop()


if __name__ == "__main__":
    main()
