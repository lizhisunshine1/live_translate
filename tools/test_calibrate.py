"""用 mock LLM 验证校准功能（不消耗真实额度）。

检查：
  1. 校准请求带上了 system 提示和 EN/ZH 对
  2. 解析 `序号|||译文` 格式，正确替换
  3. 返回格式乱掉时不动原译文（不能把好的搞坏）
  4. 异常输出（空、超长）被拒绝
"""
import json
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)

from app.calibrate import Calibrator, _parse_calib  # noqa: E402
from app.config import Config  # noqa: E402

CALLS = []
MODE = {"m": "ok"}


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        req = json.loads(self.rfile.read(n).decode("utf-8"))
        CALLS.append(req)
        user = req["messages"][-1]["content"]

        if MODE["m"] == "garbage":
            content = "抱歉，我无法处理这个请求。"
        elif MODE["m"] == "badlen":
            content = "1.|||这个译文特别特别特别特别特别特别特别特别特别特别长完全不合理"
        else:
            # 正常：把每条改成「【校准】原文译文」
            import re
            pairs = re.findall(r"^(\d+)\. EN: .*?\n   ZH: (.*)$", user, re.M)
            content = "\n".join(f"{k}|||校准后：{zh}" for k, zh in pairs)

        body = json.dumps({"choices": [{"message": {"content": content}}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def mk_cfg(port):
    cfg = Config()
    cfg.calibrate = True
    cfg.calibrate_base_url = f"http://127.0.0.1:{port}/v1"
    cfg.calibrate_api_key = "k"
    cfg.calibrate_model = "mock-llm"
    cfg.calibrate_timeout = 10
    cfg.calibrate_batch_size = 5
    return cfg


def main():
    port = 18111
    srv = HTTPServer(("127.0.0.1", port), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    cfg = mk_cfg(port)
    cal = Calibrator(cfg, log=print)

    def make(n):
        return [{"start": i * 2.0, "end": i * 2.0 + 1.8,
                 "en": f"English sentence number {i}.",
                 "zh": f"中文译文{i}"} for i in range(n)]

    print("\n=== 1. 正常校准 ===")
    CALLS.clear(); MODE["m"] = "ok"
    cues = make(4)
    n = cal.run(cues)
    print(f"  改动 {n} 条")
    for c in cues:
        print(f"    {c['zh']}")
    ok = n == 4 and all("校准后" in c["zh"] for c in cues)
    print(f"  [{'OK ' if ok else 'BAD'}] 全部被校准")
    assert CALLS, "应发出请求"
    sysmsg = CALLS[0]["messages"][0]["content"]
    assert "字幕" in sysmsg and "术语" in sysmsg
    print("  [OK ] system 提示包含字幕/术语要求")

    print("\n=== 2. 分批：8 条应按 5 条一批发 2 次 ===")
    CALLS.clear()
    cues = make(8)
    cal.run(cues)
    print(f"  请求次数 {len(CALLS)}（batch_size=5，期望 2）")
    ok = len(CALLS) == 2
    print(f"  [{'OK ' if ok else 'BAD'}] 分批正确")

    print("\n=== 3. 返回乱码时不动原译文 ===")
    CALLS.clear(); MODE["m"] = "garbage"
    cues = make(3)
    before = [c["zh"] for c in cues]
    n = cal.run(cues)
    after = [c["zh"] for c in cues]
    ok = n == 0 and before == after
    print(f"  改动 {n} 条，原译文{'保持不变' if before == after else '被改了'}")
    print(f"  [{'OK ' if ok else 'BAD'}] 坏返回不影响原译文")

    print("\n=== 4. 超长异常输出被拒绝 ===")
    CALLS.clear(); MODE["m"] = "badlen"
    cues = make(1)
    before = cues[0]["zh"]
    n = cal.run(cues)
    ok = n == 0 and cues[0]["zh"] == before
    print(f"  改动 {n} 条，译文='{cues[0]['zh']}'")
    print(f"  [{'OK ' if ok else 'BAD'}] 异常长度被拒绝")

    print("\n=== 5. 解析器容错 ===")
    tests = [
        ("1|||你好", {1: "你好"}),
        ("1.|||你好", {1: "你好"}),
        ("- 2|||世界", {2: "世界"}),
        ("序号3|||测试", {3: "测试"}),
        ("1｜｜｜全角", {1: "全角"}),
        ("乱七八糟",),
        ("9|||超出范围",),
    ]
    allok = True
    for case in tests:
        raw = case[0]
        want = case[1] if len(case) > 1 else {}
        got = _parse_calib(raw, 5)
        good = got == want
        allok = allok and good
        print(f"  [{'OK ' if good else 'BAD'}] {raw!r} -> {got}")

    srv.shutdown()
    print("\n结论:", "校准功能正常" if ok and allok else "有问题")
    return 0 if (ok and allok) else 1


if __name__ == "__main__":
    sys.exit(main())
