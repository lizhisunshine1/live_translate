"""验证 pipeline 用远程后端能跑通完整链路（mock 服务，不消耗额度）。"""
import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)

import numpy as np  # noqa: E402
import wave  # noqa: E402

from app.audio_capture import AudioCapture  # noqa: E402
from app.config import Config  # noqa: E402
from app.pipeline import Pipeline  # noqa: E402

SEEN = []


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        req = json.loads(self.rfile.read(n).decode("utf-8"))
        user = req["messages"][-1]["content"]
        SEEN.append(user)
        # 简单回一句可辨识的中文，验证链路通
        content = "远程译文"
        body = json.dumps({"choices": [{"message": {"content": content}}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def main():
    port = 18101
    srv = HTTPServer(("127.0.0.1", port), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    cfg = Config()
    cfg.mt_backend = "openai"
    cfg.remote_base_url = f"http://127.0.0.1:{port}/v1"
    cfg.remote_api_key = "k"
    cfg.remote_model = "m"
    cfg.remote_timeout = 5
    cfg.archive_dir = None       # 不归档，专心测翻译
    cfg.verbose = False

    with wave.open(os.path.join(BASE, "tools", "sample16k.wav"), "rb") as w:
        audio = np.frombuffer(w.readframes(w.getnframes()),
                              dtype=np.int16).astype(np.float32) / 32768.0

    rows = []
    pipe = Pipeline(cfg, on_subtitle=lambda s: rows.append(s))
    print("翻译后端:", type(pipe.mt).__name__)
    assert type(pipe.mt).__name__ == "OpenAITranslator", "应选用远程引擎"

    t0 = time.time()
    pipe.asr.load()
    pipe.mt.load()      # 远程 load 应瞬时返回
    print(f"加载耗时 {time.time()-t0:.1f}s（远程不应加载 37s 本地模型）")

    cap = AudioCapture(cfg, pipe.seg_q, pipe.stop_event)
    pipe._t_asr.start()
    pipe._t_mt.start()

    i = 0
    while i < len(audio):
        cap._feed(audio[i:i + cfg.block_frames]); i += cfg.block_frames
    for _ in range(25):
        cap._feed(np.zeros(cfg.block_frames, dtype=np.float32))
    time.sleep(10)
    pipe.stop_event.set()

    print(f"\n字幕 {len(rows)} 条，远程请求 {len(SEEN)} 次")
    for r in rows[:6]:
        print(f"  EN: {r.en[:52]}")
        print(f"  ZH: {r.zh}")
    ok = len(rows) > 0 and all(r.zh == "远程译文" for r in rows)
    print("\n结论:", "远程后端链路打通" if ok else "有问题")
    srv.shutdown()
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
