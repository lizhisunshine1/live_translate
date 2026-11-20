"""用本地 mock 服务器验证 OpenAI 协议实现（不消耗真实额度）。

起一个假的 /v1/chat/completions，检查：
  1. 请求头带 Authorization
  2. 请求体格式符合 OpenAI 规范
  3. 批量翻译按行对齐
  4. 行数不匹配时能退回逐句
  5. 4xx 不重试、429 重试
"""
import json
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)

from app.config import Config  # noqa: E402
from app.remote_mt import OpenAITranslator  # noqa: E402

CALLS = []
MODE = {"mode": "ok"}  # ok / bad_lines / err401 / err429


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        raw = self.rfile.read(n).decode("utf-8")
        req = json.loads(raw)
        CALLS.append({"path": self.path,
                      "auth": self.headers.get("Authorization"),
                      "body": req})

        mode = MODE["mode"]
        if mode == "err401":
            self.send_response(401)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"error":{"message":"invalid api key"}}')
            return
        if mode == "err429":
            self.send_response(429)
            self.end_headers()
            self.wfile.write(b'{"error":{"message":"rate limited"}}')
            return

        user = req["messages"][-1]["content"]
        if mode == "bad_lines":
            # 故意少返回一行
            content = "只有一行译文"
        elif "严格输出" in user:
            # 批量：按输入行数返回
            import re
            head = user.split("\n\n", 1)[0]
            m = re.search(r"严格输出\s*(\d+)\s*行", head)
            k = int(m.group(1)) if m else 1
            content = "\n".join(f"{i+1}. 译文{i+1}" for i in range(k))
        else:
            content = "单句译文：" + user[:10]

        resp = {"id": "x", "object": "chat.completion",
                "choices": [{"index": 0, "message": {"role": "assistant",
                                                     "content": content},
                             "finish_reason": "stop"}]}

        # 支持 SSE 流式：把完整内容按小块切片返回，模拟真实流式响应。
        # 这样同一套 mock 能同时验证 remote_stream=True/False 两条路径。
        if req.get("stream"):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            # 先发一个只有 role 的块（真实服务就是这样，必须跳过）
            head = {"id": "x", "object": "chat.completion.chunk",
                    "choices": [{"index": 0, "delta": {"role": "assistant"},
                                 "finish_reason": None}]}
            self.wfile.write(("data: " + json.dumps(head) + "\n\n").encode())
            step = 3
            for i in range(0, len(content), step):
                piece = {"id": "x", "object": "chat.completion.chunk",
                         "choices": [{"index": 0,
                                      "delta": {"content": content[i:i + step]},
                                      "finish_reason": None}]}
                self.wfile.write(("data: " + json.dumps(piece, ensure_ascii=False)
                                  + "\n\n").encode("utf-8"))
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()
            return

        body = json.dumps(resp).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def run_server(port):
    srv = HTTPServer(("127.0.0.1", port), Handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv


def make_cfg(port):
    cfg = Config()
    cfg.mt_backend = "openai"
    cfg.remote_base_url = f"http://127.0.0.1:{port}/v1"
    cfg.remote_api_key = "test-key-123"
    cfg.remote_model = "mock-model"
    cfg.remote_retries = 2
    cfg.remote_timeout = 5
    return cfg


def main():
    port = 18099
    srv = run_server(port)
    cfg = make_cfg(port)
    tr = OpenAITranslator(cfg, log=print)
    tr.load()

    print("\n=== 1. 单句翻译（默认流式） ===")
    CALLS.clear(); MODE["mode"] = "ok"
    r = tr.translate_one("Hello world.")
    print("  结果:", r)
    assert r, "单句翻译应返回内容"
    assert CALLS[0]["path"] == "/v1/chat/completions", CALLS[0]["path"]
    assert CALLS[0]["auth"] == "Bearer test-key-123", CALLS[0]["auth"]
    b = CALLS[0]["body"]
    assert b["model"] == "mock-model" and "messages" in b
    assert b["stream"] is True, "默认应走流式"
    print("  请求格式 OK: path/auth/model/messages/stream=True")

    print("\n=== 1b. 非流式也能用 ===")
    cfg_ns = make_cfg(port); cfg_ns.remote_stream = False
    tr_ns = OpenAITranslator(cfg_ns, log=print)
    tr_ns.load()
    CALLS.clear()
    r2 = tr_ns.translate_one("Hello again.")
    print("  结果:", r2)
    assert r2, "非流式也应返回内容"
    assert CALLS[0]["body"]["stream"] is False
    print("  非流式 OK")

    print("\n=== 2. 批量翻译按行对齐 ===")
    CALLS.clear()
    out = tr.translate_batch(["One.", "Two.", "Three."])
    print("  结果:", out)
    assert out == ["译文1", "译文2", "译文3"], out
    assert len(CALLS) == 1, f"批量应只发 1 次请求，实际 {len(CALLS)}"
    print("  批量 1 次请求、3 行正确对齐 OK")

    print("\n=== 3. 行数不匹配退回逐句 ===")
    CALLS.clear(); MODE["mode"] = "bad_lines"
    out = tr.translate_batch(["A.", "B."])
    print("  结果:", out, f"（共 {len(CALLS)} 次请求）")
    assert len(CALLS) == 3, f"应为 1 次批量失败 + 2 次逐句，实际 {len(CALLS)}"
    print("  退路生效 OK")

    print("\n=== 4. 401 不重试 ===")
    CALLS.clear(); MODE["mode"] = "err401"
    out = tr.translate_batch(["X."])
    print("  结果:", repr(out), f"（共 {len(CALLS)} 次请求）")
    assert len(CALLS) == 1, f"401 不应重试，实际 {len(CALLS)} 次"
    assert out == [""], f"失败应返回空串（由 pipeline 兜底成原文），实际 {out}"
    print("  401 一次即止 OK")

    print("\n=== 5. 429 会重试 ===")
    CALLS.clear(); MODE["mode"] = "err429"
    out = tr.translate_batch(["Y."])
    print(f"  共 {len(CALLS)} 次请求（重试 {cfg.remote_retries} 次）")
    assert len(CALLS) == cfg.remote_retries, f"应重试，实际 {len(CALLS)}"
    print("  429 重试 OK")

    print("\n=== 6. 批量超时走二分重试（不是直接逐句） ===")
    # 8 句批量失败时，正确做法是 4+4 二分，而不是退化成 8 次单句请求。
    # 实测直接逐句会让一部视频的翻译耗时从 50s 涨到 427s。
    CALLS.clear(); MODE["mode"] = "bad_lines"

    class CountingTranslator(OpenAITranslator):
        def __init__(self, cfg):
            super().__init__(cfg, log=print)
            self.batch_sizes = []

        def _batch_once(self, items):
            self.batch_sizes.append(len(items))
            return None          # 强制每次都失败

    cfg_b = make_cfg(port)
    cb = CountingTranslator(cfg_b)
    cb.load()
    out = cb.translate_batch(["a", "b", "c", "d", "e", "f", "g", "h"])
    print(f"  批量尝试规模: {cb.batch_sizes}")
    print(f"  最终 {len(out)} 条结果")
    assert cb.batch_sizes[0] == 8, "应先尝试 8 句"
    assert 4 in cb.batch_sizes, "应有 4 句的二分重试"
    assert cb.batch_sizes.count(8) == 1, "8 句只该试一次"
    assert len(out) == 8, f"结果条数应保持 8，实际 {len(out)}"
    print("  二分重试 OK（8 → 4+4 → 2+2 → 逐句）")

    srv.shutdown()
    print("\n全部通过")


if __name__ == "__main__":
    main()
