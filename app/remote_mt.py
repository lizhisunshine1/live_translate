"""OpenAI 协议（/chat/completions）远程翻译引擎。

与本地 TranslatorEngine 接口完全一致（load / translate / translate_batch），
所以 pipeline 里换个实例即可，其余代码不用动。

兼容任何 OpenAI 格式的服务：OpenAI 官方、DeepSeek、Moonshot、通义、vLLM、
Ollama（/v1）、OpenRouter、各类中转站等。
"""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.request

SYSTEM_PROMPT = (
    "你是专业的英译中字幕翻译。把用户给的英文翻译成简体中文，要求：\n"
    "1. 只输出译文本身，不要任何解释、引号或原文\n"
    "2. 保持口语自然流畅，符合中文字幕习惯\n"
    "3. 保留人名、产品名等专有名词，不要硬译\n"
    "4. 若原文已是中文或没有实际语义，原样返回"
)

# 一句话一批时用的 user 提示（要求按行返回，便于批量对齐）
BATCH_TEMPLATE = (
    "把下面 {n} 行英文逐行翻译成中文，"
    "严格输出 {n} 行，每行对应一行的译文，不要加编号、不要空行：\n\n{body}"
)


class OpenAITranslator:
    """远程翻译。接口与本地 TranslatorEngine 一致。"""

    def __init__(self, cfg, log=None):
        self.cfg = cfg
        self.log = log or (lambda *_: None)
        self.load_sec = 0.0
        self._loaded = False

    # ------------------------------------------------------------ 生命周期
    def load(self):
        """远程服务无需加载模型，只做配置校验。"""
        if self._loaded:
            return self
        if not self.cfg.remote_api_key:
            self.log("[远程翻译] 警告：未配置 API Key，请求可能被拒绝")
        self._loaded = True
        self.log(f"[远程翻译] 使用 {self.cfg.remote_base_url} 模型 {self.cfg.remote_model}")
        return self

    # ------------------------------------------------------------ 请求
    def _chat(self, messages: list[dict], timeout: float | None = None) -> str:
        """一次 chat 请求。按配置走流式或非流式，两者返回同样的完整文本。"""
        if getattr(self.cfg, "remote_stream", False):
            return self._chat_stream(messages, timeout=timeout)
        return self._chat_once(messages, timeout=timeout)

    def _build_payload(self, messages: list[dict], stream: bool) -> dict:
        payload = {
            "model": self.cfg.remote_model,
            "messages": messages,
            "temperature": self.cfg.remote_temperature,
            "stream": stream,
        }
        if self.cfg.remote_max_tokens:
            payload["max_tokens"] = self.cfg.remote_max_tokens
        return payload

    def _chat_once(self, messages: list[dict], timeout: float | None = None) -> str:
        """非流式：一次拿完整响应。"""
        url = self.cfg.remote_base_url.rstrip("/") + "/chat/completions"
        payload = self._build_payload(messages, stream=False)

        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self.cfg.remote_api_key}",
        }
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(url, data=data, headers=headers, method="POST")

        with urllib.request.urlopen(req, timeout=timeout or self.cfg.remote_timeout) as r:
            body = r.read().decode("utf-8", errors="replace")
        obj = json.loads(body)
        try:
            return (obj["choices"][0]["message"]["content"] or "").strip()
        except (KeyError, IndexError, TypeError):
            raise RuntimeError(f"响应格式异常: {body[:200]}")

    def _chat_stream(self, messages: list[dict], timeout: float | None = None) -> str:
        """流式（SSE）：逐块读 `data: {...}`，拼出最终文本。

        流式的好处不是「显示打字机效果」，而是：
          - 首字延迟低，长 batch 不会在等第一个字节时就被超时掐掉
          - 代理侧也不会因为一次性生成太久而 504（实测遇到过）
        解析要宽容：有的服务发 `data: [DONE]` 结束，有的直接断流；
        缺 delta.content 的块（只有 role / usage）要跳过。
        """
        url = self.cfg.remote_base_url.rstrip("/") + "/chat/completions"
        payload = self._build_payload(messages, stream=True)

        headers = {
            "Content-Type": "application/json",
            "Accept": "text/event-stream",
            "Authorization": f"Bearer {self.cfg.remote_api_key}",
        }
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(url, data=data, headers=headers, method="POST")

        chunks: list[str] = []
        with urllib.request.urlopen(req, timeout=timeout or self.cfg.remote_timeout) as r:
            for raw_line in r:
                line = raw_line.decode("utf-8", errors="replace").strip()
                if not line or not line.startswith("data:"):
                    continue
                body = line[5:].strip()
                if body == "[DONE]":
                    break
                try:
                    obj = json.loads(body)
                except json.JSONDecodeError:
                    continue          # 半个包/心跳，跳过
                choices = obj.get("choices") or []
                if not choices:
                    continue
                delta = choices[0].get("delta") or {}
                piece = delta.get("content")
                if piece:
                    chunks.append(piece)

        text = "".join(chunks).strip()
        if not text:
            # 有的代理不支持 stream，会退化成普通 JSON 一次性返回
            try:
                obj = json.loads("".join(chunks)) if chunks else None
            except Exception:
                obj = None
            if isinstance(obj, dict):
                try:
                    return (obj["choices"][0]["message"]["content"] or "").strip()
                except (KeyError, IndexError, TypeError):
                    pass
            raise RuntimeError("流式响应为空（服务端可能不支持 stream）")
        return text

    # ------------------------------------------------------------ 翻译
    def translate_batch(self, texts: list[str]) -> list[str]:
        """批量翻译。一次请求翻多句，失败或行数对不上就退回逐句。"""
        items = [t for t in texts if t and t.strip()]
        if not items:
            return []
        if not self._loaded:
            self.load()

        out = self._batch_once(items)
        if out is not None:
            return out
        # 批量失败 -> 先减半重试（二分），最后才逐句。
        # 直接逐句的话，8 句要发 8 次请求；实测某次超时导致 50s 变 427s。
        if len(items) > 2:
            mid = len(items) // 2
            head = self.translate_batch(items[:mid])
            tail = self.translate_batch(items[mid:])
            return head + tail
        # 已缩到 2 句仍失败 -> 逐句兜底，保证字幕不断
        return [self.translate_one(t) for t in items]

    def _batch_once(self, items: list[str]) -> list[str] | None:
        """一次请求翻多行。返回 None 表示不可用，需退回逐句。"""
        if len(items) == 1:
            r = self.translate_one(items[0])
            return [r]

        body = "\n".join(f"{i+1}. {t}" for i, t in enumerate(items))
        user = BATCH_TEMPLATE.format(n=len(items), body=body)
        try:
            raw = self._chat([
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": user},
            ])
        except Exception as e:
            self.log(f"[远程翻译] 批量请求失败，改逐句: {type(e).__name__}: {e}")
            return None

        lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
        # 去掉模型可能加的行号前缀 "1. " / "1、"
        cleaned = []
        for ln in lines:
            for sep in (". ", "、", ") ", "．"):
                head = ln.split(sep, 1)
                if len(head) == 2 and head[0].isdigit() and len(head[0]) <= 3:
                    ln = head[1].strip()
                    break
            cleaned.append(ln)

        if len(cleaned) != len(items):
            self.log(f"[远程翻译] 行数不匹配（{len(cleaned)}≠{len(items)}），改逐句")
            return None
        return cleaned

    def translate_one(self, text: str) -> str:
        """单句翻译，带重试。"""
        if not text or not text.strip():
            return ""
        last = None
        for attempt in range(max(1, self.cfg.remote_retries)):
            try:
                r = self._chat([
                    {"role": "system", "content": SYSTEM_PROMPT},
                    {"role": "user", "content": text},
                ])
                r = _strip_wrapping(r)
                if r:
                    return r
            except urllib.error.HTTPError as e:
                detail = ""
                try:
                    detail = e.read().decode("utf-8", errors="replace")[:200]
                except Exception:
                    pass
                last = f"HTTP {e.code} {detail}"
                # 4xx 多半是 key/模型名/额度问题，重试没意义
                if 400 <= e.code < 500 and e.code not in (408, 429):
                    break
            except Exception as e:
                last = f"{type(e).__name__}: {e}"
            if attempt + 1 < self.cfg.remote_retries:
                time.sleep(min(0.4 * (attempt + 1), 1.5))
        if last:
            self.log(f"[远程翻译] 失败: {last}")
        return ""

    def translate(self, text: str) -> str:
        return self.translate_one(text)


def _strip_wrapping(s: str) -> str:
    """去掉模型可能包的引号/代码块/「译文：」前缀。"""
    s = (s or "").strip()
    if s.startswith("```"):
        lines = [ln for ln in s.splitlines() if not ln.strip().startswith("```")]
        s = "\n".join(lines).strip()
    for prefix in ("译文：", "译文:", "中文：", "中文:"):
        if s.startswith(prefix):
            s = s[len(prefix):].strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in "\"'“”「」":
        s = s[1:-1].strip()
    return s
