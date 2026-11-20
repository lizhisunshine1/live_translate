"""免 API Key 的在线翻译后端（对标 FluentRead 的「免费翻译服务」）。

## 为什么要有这个后端

FluentRead 确实用的是**免 API Key 的网页接口**，不是官方云 API。它内置了一条
9~13 个候选的降级链：微软 Edge → 腾讯 TranSmart → 火山 → Google → 有道 →
金山词霸 → Yandex → DeepLX → MyMemory，按成功率/延迟动态调度。

但那些端点**都是各翻译网站自家网页在用的非公开接口**，随时会改或封。
2026-11 实测（本机网络）：
    微软 edge.microsoft.com/translate/auth  → 404（端点已下线）
    Google translate.googleapis.com         → 超时（需代理）
    Google translate.google.com             → 502（需代理）
    腾讯 transmart.qq.com/api/imt           → Auth-Failed（client_key 已失效）
    火山 translate.volcengine.com           → 404
    有道 / 金山词霸                          → 返回格式已变
    Lingva 公共实例                          → 全部不可达
    LibreTranslate 公共实例                  → 全部不可达
    **MyMemory api.mymemory.translated.net  → 可用，1.9s**

所以本模块**以 MyMemory 为主**（唯一官方 API、匿名每天 5000 字符、
填邮箱可到 50000），其余候选保留实现但默认关闭——哪天某个端点恢复了，
把它的 enabled 改成 True 即可，不用改代码结构。

## 设计要点

- **多候选 + 自动降级**：一个失败就换下一个，和 FluentRead 一个思路。
- **失败要冷却**：某个源连续失败就临时拉黑，避免每句都白等超时。
- **绝不阻塞实时链路**：超时给得短（默认 4s），失败就返回空串，
  由上层退回本地模型或原文，字幕不能因为翻译挂了就断。
"""
from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
       "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")


def _get(url: str, timeout: float) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": _UA, "Accept": "*/*"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def _post_json(url: str, body: dict, timeout: float, referer: str = "") -> dict:
    data = json.dumps(body).encode("utf-8")
    h = {"Content-Type": "application/json", "User-Agent": _UA, "Accept": "*/*"}
    if referer:
        h["Referer"] = referer
        h["Origin"] = referer.rstrip("/")
    req = urllib.request.Request(url, data=data, method="POST", headers=h)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", errors="replace"))


# ---------------------------------------------------------------- 各个翻译源
def _has_cjk(s: str) -> bool:
    """是否含中日韩字符。"""
    return any("\u4e00" <= ch <= "\u9fff" for ch in (s or ""))


def _looks_untranslated(src: str, out: str) -> bool:
    """判断译文是否没真正翻译（原样返回 / 回译 / 仍是英文）。

    实测踩过：把中文「测试句子 0」送进 en|zh 接口，MyMemory 原样返回
    「测试句子 0」。这种结果会让字幕显示一句等于原文的废话，
    不如当作失败去换源，或退回上层处理。
    """
    a = (src or "").strip().lower()
    b = (out or "").strip().lower()
    if not b:
        return True
    if a == b:
        return True
    # 原文是英文、译文却完全不含中文 -> 没翻译
    src_has_cjk = _has_cjk(a)
    if not src_has_cjk and not _has_cjk(b):
        # 纯英文输出，且不是数字/符号类文本
        if any(ch.isalpha() for ch in b):
            return True
    return False


def _tr_bilibili(text: str, timeout: float) -> str:
    """B 站 Index-Translate 免费公网 API（OpenAI 兼容格式）。

    官方开源了 Index-Translate 翻译模型家族并开放免费公网 API，
    不需要申请 key（上游不校验，随便填一个即可）。

    两个必须注意的点（实测踩过）：
    1. **必须带 `chat_template_kwargs.enable_thinking=False`**，
       否则模型输出的是思维链推理文字而不是译文。
    2. **必须明确告诉它「翻译成中文」**。只把英文丢进去，它会把
       内容当成聊天并反问你（实测返回了 "It sounds like you're
       summarizing a system..."）。用 system 提示最稳、也最快。

    实测速度 0.65~1.1s，译文质量明显优于 MyMemory。
    """
    url = "https://index-translate.bilibili.com/v1/chat/completions"
    body = {
        "model": "Index-Translate-35B-A3B",
        "messages": [
            {"role": "system",
             "content": "你是翻译引擎。把用户给的英文翻译成简体中文，"
                        "只输出译文，不要任何解释。"},
            {"role": "user", "content": text},
        ],
        "temperature": 0,
        "max_tokens": 512,
        "chat_template_kwargs": {"enable_thinking": False},
    }
    data = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(url, data=data, method="POST", headers={
        "Content-Type": "application/json",
        "User-Agent": _UA,
        "Authorization": "Bearer index",   # 上游不校验，占位即可
        "Accept": "application/json",
    })
    with urllib.request.urlopen(req, timeout=timeout) as r:
        d = json.loads(r.read().decode("utf-8", errors="replace"))
    choices = d.get("choices") or []
    msg = (choices[0].get("message") or {}) if choices else {}
    out = msg.get("content") or ""
    return out.strip()


def _tr_mymemory(text: str, timeout: float) -> str:
    """MyMemory 官方免费 API。匿名 5000 字符/天，填邮箱 50000。
    限制：单次 q 最多 500 字节，超了要分段（这里由调用方保证句子不长）。
    """
    url = ("https://api.mymemory.translated.net/get?q="
           + urllib.parse.quote(text) + "&langpair=en|zh-CN")
    d = json.loads(_get(url, timeout).decode("utf-8", errors="replace"))
    rd = d.get("responseData") or {}
    t = rd.get("translatedText") or ""
    # MyMemory 偶尔会把错误塞进译文里
    if "MYMEMORY WARNING" in t.upper():
        raise RuntimeError(t[:80])
    return t.strip()


def _tr_lingva(text: str, timeout: float) -> str:
    """Lingva：Google 翻译的开源代理，多个公共实例轮询。"""
    hosts = ["lingva.ml", "lingva.garudalinux.org", "translate.plausibility.cloud"]
    last = ""
    for h in hosts:
        try:
            url = f"https://{h}/api/v1/en/zh/{urllib.parse.quote(text)}"
            d = json.loads(_get(url, timeout).decode("utf-8", errors="replace"))
            if d.get("translation"):
                return str(d["translation"]).strip()
        except Exception as e:
            last = f"{h}: {type(e).__name__}"
    raise RuntimeError(last or "Lingva 全部实例失败")


def _tr_microsoft(text: str, timeout: float) -> str:
    """微软 Edge 网页翻译。2026-11 实测 auth 端点已 404，默认关闭。
    保留实现：若官方恢复 / 换成可用 token 源，打开开关即可。
    """
    tok = _get("https://edge.microsoft.com/translate/auth", timeout).decode().strip()
    url = ("https://api-edge.cognitive.microsofttranslator.com/translate"
           "?from=en&to=zh-Hans&api-version=3.0")
    data = json.dumps([{"Text": text}]).encode("utf-8")
    req = urllib.request.Request(url, data=data, method="POST", headers={
        "Content-Type": "application/json",
        "Authorization": "Bearer " + tok,
        "User-Agent": _UA,
    })
    with urllib.request.urlopen(req, timeout=timeout) as r:
        d = json.loads(r.read().decode("utf-8", errors="replace"))
    return d[0]["translations"][0]["text"].strip()


def _tr_google(text: str, timeout: float) -> str:
    """Google 免费网页接口。国内网络通常需要代理，默认关闭。"""
    url = ("https://translate.googleapis.com/translate_a/single?client=gtx"
           "&sl=en&tl=zh-CN&dt=t&q=" + urllib.parse.quote(text))
    d = json.loads(_get(url, timeout).decode("utf-8", errors="replace"))
    return "".join(x[0] for x in d[0] if x and x[0]).strip()


def _tr_libretranslate(text: str, timeout: float) -> str:
    """LibreTranslate 公共实例，默认关闭（实例常挂）。"""
    hosts = ["libretranslate.com", "translate.terraprint.co", "lt.vern.cc"]
    last = ""
    for h in hosts:
        try:
            body = urllib.parse.urlencode({
                "q": text, "source": "en", "target": "zh", "format": "text",
            }).encode()
            req = urllib.request.Request(
                f"https://{h}/translate", data=body, method="POST",
                headers={"Content-Type": "application/x-www-form-urlencoded",
                         "User-Agent": _UA})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                d = json.loads(r.read().decode("utf-8", errors="replace"))
            if d.get("translatedText"):
                return str(d["translatedText"]).strip()
        except Exception as e:
            last = f"{h}: {type(e).__name__}"
    raise RuntimeError(last or "LibreTranslate 全部实例失败")


# id -> (显示名, 函数, 是否默认启用)
PROVIDERS: dict[str, tuple[str, object, bool]] = {
    "bilibili": ("B站 Index-Translate（免费 35B）", _tr_bilibili, True),
    "mymemory": ("MyMemory（官方免费 API）", _tr_mymemory, True),
    "lingva": ("Lingva（Google 代理）", _tr_lingva, False),
    "libre": ("LibreTranslate（公共实例）", _tr_libretranslate, False),
    "microsoft": ("微软 Edge 网页接口", _tr_microsoft, False),
    "google": ("Google 免费接口", _tr_google, False),
}


class FreeWebTranslator:
    """免 Key 在线翻译，带多源降级与失败冷却。

    接口与 OpenAITranslator / TranslatorEngine 一致（load / translate_batch），
    所以 pipeline 不需要任何特殊处理。
    """

    def __init__(self, cfg, log=None):
        self.cfg = cfg
        self.log = log or (lambda *_: None)
        self.timeout = float(getattr(cfg, "free_mt_timeout", 3.0))
        # 按 cfg.free_mt_order 排序候选；不在列表里的用默认启用状态
        order = list(getattr(cfg, "free_mt_order", []) or [])
        self.chain = [k for k in order if k in PROVIDERS]
        for k, (_n, _f, on) in PROVIDERS.items():
            if k not in self.chain and on:
                self.chain.append(k)
        if not self.chain:
            self.chain = ["mymemory"]

        # 失败冷却。实时场景下冷却不能太长，否则一次网络抖动会废掉很久：
        # 首次失败冷却 30s，连续失败递增（30→60→120，封顶 120）。
        self._cooldown: dict[str, float] = {}
        self._fail_streak: dict[str, int] = {}
        self._cooldown_base = float(getattr(cfg, "free_mt_cooldown", 30.0))
        self._cooldown_max = 120.0
        self._lock = threading.Lock()
        self.load_sec = 0.0
        self.last_provider = ""

    def load(self):
        """无模型可加载，仅探测一下链路（不阻塞启动）。"""
        self.log(f"[免Key翻译] 候选顺序: {' → '.join(self.chain)}")
        return self

    # ------------------------------------------------------------ 内部
    def _available(self) -> list[str]:
        now = time.monotonic()
        with self._lock:
            alive = [k for k in self.chain if self._cooldown.get(k, 0.0) <= now]
        return alive or self.chain   # 全在冷却也硬试一次，避免永久卡死

    def _hit(self, provider: str, text: str) -> str:
        name, fn, _on = PROVIDERS[provider]
        try:
            out = fn(text, self.timeout)
            if not out:
                raise RuntimeError("返回空")
            # 原样返回 / 仍是英文 = 这个源没真正翻译，换下一个
            if _looks_untranslated(text, out):
                raise RuntimeError(f"疑似未翻译：{out[:30]}")
            with self._lock:
                self._fail_streak[provider] = 0
            return out
        except Exception as e:
            with self._lock:
                streak = self._fail_streak.get(provider, 0) + 1
                self._fail_streak[provider] = streak
                # 指数冷却：30 → 60 → 120（封顶）
                cool = min(self._cooldown_base * (2 ** (streak - 1)),
                           self._cooldown_max)
                self._cooldown[provider] = time.monotonic() + cool
            self.log(f"[免Key翻译] {name} 失败(第{streak}次)，冷却 {cool:.0f}s："
                     f"{type(e).__name__}: {e}")
            raise

    # ------------------------------------------------------------ 对外
    def translate_one(self, text: str) -> str:
        text = (text or "").strip()
        if not text:
            return ""
        # 总预算：实时字幕里一句译文最多等这么久，超了就放弃（上层退回原文）。
        # 否则某个源卡住 3s + 换源再 3s，一句就拖 6s 以上，字幕会严重滞后。
        budget = float(getattr(self.cfg, "free_mt_budget", 5.0))
        deadline = time.monotonic() + budget

        last_err: Exception | None = None
        for p in self._available():
            if time.monotonic() >= deadline:
                self.log("[免Key翻译] 超出总预算，本句跳过")
                break
            try:
                out = self._hit(p, text)
                self.last_provider = p
                return out
            except Exception as e:
                last_err = e
                continue
        if last_err:
            self.log(f"[免Key翻译] 全部候选失败：{type(last_err).__name__}")
        return ""

    def translate_batch(self, texts: list[str]) -> list[str]:
        """逐句翻（免 Key 接口基本都不支持可靠的批量），失败返回空串。"""
        return [self.translate_one(t) for t in texts]
