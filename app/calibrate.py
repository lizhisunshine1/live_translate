"""用大模型校准字幕译文。

校准目标（按优先级）：
    1. 修正明显的错译、漏译
    2. 术语前后一致（同一词全文统一）
    3. 让中文更自然、符合字幕口语，但不偏离原意
    4. 不改动专有名词的写法

设计要点：
    - 分批（默认 20 句一批）送上下文，让模型看到前后文
    - 要求严格按 `序号|||译文` 格式返回，解析失败就不动这批，避免把好译文搞坏
    - 支持本地（Ollama/vLLM 等 OpenAI 兼容）与远程，复用 OpenAITranslator 的 _chat
    - 任何异常都退回原文，绝不因为校准失败丢字幕
"""
from __future__ import annotations

import json
import urllib.request

CALIB_SYSTEM = (
    "你是专业的影视字幕译者，负责校对英译中字幕。"
    "用户会给出一批带序号的英文原文和当前中文译文。\n"
    "请逐条校对译文，要求：\n"
    "1. 修正错译和漏译，确保意思与原文一致\n"
    "2. 术语与人名全文统一（同一英文词用同一中文译法）\n"
    "3. 中文要自然、简洁，符合字幕口语，避免翻译腔\n"
    "4. 不要添加原文没有的信息，不要扩写\n"
    "5. 译文长度尽量接近原译，不要变长太多\n\n"
    "输出格式（严格遵守）：每条一行，格式为\n"
    "序号|||校对后的中文\n"
    "不要输出解释、不要空行、不要加粗或列表符号。"
)

CALIB_USER = (
    "请校对这些字幕（共 {n} 条）：\n\n{body}"
)


class Calibrator:
    def __init__(self, cfg, log=None):
        self.cfg = cfg
        self.log = log or (lambda *_: None)
        self._caller = None
        # 复用远程翻译的请求实现；本地服务也是 OpenAI 协议，所以同一套代码
        from .remote_mt import OpenAITranslator
        self._client = OpenAITranslator(cfg, log=self.log)

    def _ensure(self):
        if self._caller is not None:
            return
        if not self.cfg.calibrate_base_url:
            # 没单独配校准端点，就用翻译那套配置
            self.cfg.calibrate_base_url = self.cfg.remote_base_url
            self.cfg.calibrate_model = self.cfg.calibrate_model or self.cfg.remote_model
            self.cfg.calibrate_api_key = self.cfg.calibrate_api_key or self.cfg.remote_api_key
        # 让内部 client 指向校准端点
        self._client.cfg = _CalibCfgView(self.cfg)
        self._caller = self._client

    def run(self, cues: list[dict], progress=None) -> int:
        """原地校准 cues 里的 zh。返回实际改动的条数。"""
        if not cues:
            return 0
        self._ensure()
        batch = max(5, int(self.cfg.calibrate_batch_size))
        changed = 0
        total = len(cues)
        done = 0

        for i in range(0, total, batch):
            chunk = cues[i:i + batch]
            try:
                n = self._calibrate_chunk(chunk, start_index=i)
                changed += n
            except Exception as e:
                self.log(f"      [校准异常，本批保持原样] {type(e).__name__}: {e}")
            done += len(chunk)
            if progress:
                progress(f"      校准进度 {done}/{total}（改动 {changed} 条）")
        return changed

    def _calibrate_chunk(self, chunk: list[dict], start_index: int) -> int:
        lines = []
        for k, c in enumerate(chunk, 1):
            zh = (c.get("zh") or "").strip()
            en = (c.get("en") or "").strip()
            if not zh:
                continue
            lines.append(f"{k}. EN: {en}\n   ZH: {zh}")
        if not lines:
            return 0

        user = CALIB_USER.format(n=len(lines), body="\n".join(lines))
        raw = self._caller._chat([
            {"role": "system", "content": CALIB_SYSTEM},
            {"role": "user", "content": user},
        ])
        parsed = _parse_calib(raw, len(chunk))
        if not parsed:
            self.log("      [校准] 返回格式无法解析，本批保持原样")
            return 0

        changed = 0
        for k, new_zh in parsed.items():
            idx = k - 1
            if not (0 <= idx < len(chunk)):
                continue
            new_zh = new_zh.strip()
            old = (chunk[idx].get("zh") or "").strip()
            if not new_zh:
                continue
            # 长度合理性检查：校准只是微调，不该大幅变长。
            # 允许 2 倍 + 12 字的余量（正常校正常在这个范围内浮动）。
            limit = max(int(len(old) * 2.0) + 12, len(old) + 24)
            if len(new_zh) > limit:
                continue
            # 也不能明显变短：模型偶尔只输出半句就停了
            # （实测「…正适合把」这种戛然而止），会直接写出残句字幕。
            if old and len(new_zh) < len(old) * 0.55:
                self.log(f"      [校准] 第{k}条过短，保留原译")
                continue
            # 原译有句末标点、新译没有且结尾是虚词/单字 = 被截断
            if _looks_truncated(old, new_zh):
                self.log(f"      [校准] 第{k}条疑似截断，保留原译")
                continue
            if new_zh != old:
                chunk[idx]["zh"] = new_zh
                changed += 1
        return changed


def _looks_truncated(old: str, new: str) -> bool:
    """判断校准结果是否是「被截断的半句」。

    模型校准时偶尔只输出前半句就停了（没有句末标点也就算了，
    还会停在「把」「的」「是」「和」这类必须接宾语的虚词上）。
    这种译文写进字幕就是一句没说完的话，比原译还糟。

    只在**原译是完整句**（有句末标点）时才判定——原译本身就不完整
    （被 whisper 切开的残句）时，新译没标点也正常。
    """
    END = ("。", "！", "？", "”", "…")
    old_s, new_s = (old or "").strip(), (new or "").strip()
    if not new_s:
        return True
    if not old_s.endswith(END):
        return False          # 原译本身就不完整，不做要求
    # 原译以句末标点收尾（完整），新译却是逗号/顿号收尾 = 没说完
    if new_s.endswith(("，", "、", "；", "：", ",")):
        return True
    if new_s.endswith(END):
        return False          # 新译正常收尾
    # 原译完整、新译完全没标点：
    #   - 结尾是虚词（必须接宾语）-> 一定截断
    #   - 否则仍可能只是模型省了句号，但既有「长度也明显变短」的风险，
    #     统一按截断处理更安全（保留原译并不损失什么）
    return True


def _parse_calib(raw: str, n: int) -> dict[int, str]:
    """解析 `序号|||译文` 格式。宽容处理各种小偏差。"""
    out: dict[int, str] = {}
    for ln in (raw or "").splitlines():
        ln = ln.strip()
        if not ln:
            continue
        # 去掉可能的前缀符号
        ln = ln.lstrip("-*• ").strip()
        if "|||" in ln:
            a, b = ln.split("|||", 1)
        elif "｜｜｜" in ln:          # 全角
            a, b = ln.split("｜｜｜", 1)
        else:
            continue
        a = a.strip().rstrip(".").replace("序号", "").strip()
        try:
            k = int(a)
        except ValueError:
            continue
        if 1 <= k <= n:
            out[k] = b.strip()
    return out


class _CalibCfgView:
    """把 cfg 适配成 OpenAITranslator 期望的字段名。

    这样能直接复用远程请求实现，而不用为校准再写一套 HTTP 代码。
    """

    def __init__(self, cfg):
        self._cfg = cfg
        self.remote_base_url = cfg.calibrate_base_url or cfg.remote_base_url
        self.remote_api_key = cfg.calibrate_api_key or cfg.remote_api_key
        self.remote_model = cfg.calibrate_model or cfg.remote_model
        self.remote_timeout = cfg.calibrate_timeout
        self.remote_retries = 2
        self.remote_temperature = cfg.calibrate_temperature
        self.remote_max_tokens = cfg.calibrate_max_tokens

    def __getattr__(self, name):
        return getattr(self._cfg, name)
