"""本地离线词典：单词的音标、释义、发音，全部不联网。

设计取舍：
- **不依赖任何在线 API**，也不依赖 nltk / wordfreq 等需要额外下载数据的包
  （实测那些数据包在这台机器上都没装，装了也要几百 MB 且首次要联网下载）。
- 内置一份「常用词 + 字幕高频词」的精编词表（data/dict_core.json），
  覆盖日常对话 3000 词左右，字幕场景命中率足够。
- 支持用户放自己的词典文件（data/dict_user.json 或 data/stardict.csv），
  格式简单，方便扩充或换成完整的 ECDICT。
- 音标：内置表里直接带；查不到时按规则生成一个近似 IPA（不保证精确，
  但比没有强），并标注为「近似」。
- 发音：用 Windows 自带 SAPI（有英文语音时），完全离线。

对外接口（给界面用）：
    d = Dictionary()
    d.lookup("anxious")  -> {word, phonetic, defs:[...], approx:bool} | None
    d.speak("anxious")   -> bool 是否成功触发发音
"""
from __future__ import annotations

import csv
import json
import os
import threading

APP_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT_DIR = os.path.dirname(APP_DIR)
DATA_DIR = os.path.join(ROOT_DIR, "data")

# 常见词尾的近似音标规则（兜底用，只在词表查不到时用）
_SUFFIX_IPA = [
    ("tion", "ʃən"), ("sion", "ʒən"), ("ough", "ʌf"), ("ight", "aɪt"),
    ("eigh", "eɪt"), ("ing", "ɪŋ"), ("tch", "tʃ"), ("dge", "dʒ"),
    ("ph", "f"), ("ck", "k"), ("qu", "kw"), ("th", "θ"),
    ("sh", "ʃ"), ("ch", "tʃ"), ("ee", "iː"), ("oo", "uː"),
    ("ai", "eɪ"), ("ay", "eɪ"), ("ea", "iː"), ("oa", "oʊ"),
    ("ou", "aʊ"), ("ow", "aʊ"), ("er", "ər"), ("ar", "ɑːr"),
    ("or", "ɔːr"), ("ir", "ɜːr"), ("ur", "ɜːr"),
]


class Dictionary:
    """离线词典（懒加载，线程安全）。"""

    def __init__(self, data_dir: str | None = None, log=None):
        self.dir = data_dir or DATA_DIR
        self.log = log or (lambda *_: None)
        self._lock = threading.Lock()
        self._core: dict[str, dict] = {}
        self._user: dict[str, dict] = {}
        self._loaded = False
        self._sapi = None
        self._sapi_ready = False

    # ---------------------------------------------------------------- 加载
    def _ensure(self):
        if self._loaded:
            return
        with self._lock:
            if self._loaded:
                return
            self._core = self._load_json("dict_core.json")
            self._user = self._load_json("dict_user.json")
            self._load_csv()
            self._loaded = True
            self.log(f"[词典] 已加载 {len(self._core)} 条内置词，"
                     f"{len(self._user)} 条自定义词")

    def _load_json(self, name: str) -> dict[str, dict]:
        path = os.path.join(self.dir, name)
        if not os.path.isfile(path):
            return {}
        try:
            with open(path, encoding="utf-8") as f:
                d = json.load(f)
            if isinstance(d, dict):
                return {k.lower(): v for k, v in d.items()}
            if isinstance(d, list):
                return {(x.get("word") or "").lower(): x
                        for x in d if x.get("word")}
        except Exception as e:
            self.log(f"[词典] 读取 {name} 失败: {e}")
        return {}

    def _load_csv(self):
        """支持 ECDICT 风格的 csv（word, phonetic, translation）。

        用户如果下载了完整的 ECDICT，直接放成 data/stardict.csv 就能用，
        不用改代码。
        """
        path = os.path.join(self.dir, "stardict.csv")
        if not os.path.isfile(path):
            return
        try:
            with open(path, encoding="utf-8", errors="replace",
                      newline="") as f:
                rd = csv.reader(f)
                head = next(rd, None)
                n = 0
                for row in rd:
                    if len(row) < 3:
                        continue
                    w = (row[0] or "").strip().lower()
                    if not w or w in self._user:
                        continue
                    self._user[w] = {
                        "phonetic": (row[1] or "").strip(),
                        "defs": [x.strip() for x in
                                 (row[2] or "").replace("\\n", "\n").split("\n")
                                 if x.strip()][:6],
                    }
                    n += 1
                    if n >= 200000:      # 上限，防止超大文件卡住启动
                        break
            if n:
                self.log(f"[词典] 已从 stardict.csv 载入 {n} 条")
        except Exception as e:
            self.log(f"[词典] 读取 csv 失败: {e}")

    # ---------------------------------------------------------------- 查询
    def lookup(self, word: str) -> dict | None:
        """查一个词。返回 None 表示完全查不到。"""
        self._ensure()
        w = (word or "").strip().strip(".,!?;:\"'()[]").lower()
        if not w or not w.isascii():
            return None

        ent = self._user.get(w) or self._core.get(w)
        # 复数/过去式等变形：去掉常见词尾再试一次
        if ent is None:
            for suf in ("ies", "ied", "es", "s", "ing", "ed", "er", "est", "ly"):
                if not (w.endswith(suf) and len(w) > len(suf) + 1):
                    continue
                stem = w[:-len(suf)]
                cand: list[str] = []
                if suf in ("ies", "ied"):
                    cand = [stem + "y"]              # studies -> study
                elif suf in ("ing", "ed", "er", "est"):
                    cand = [stem, stem + "e"]         # making -> mak(e)
                    if len(stem) > 1 and stem[-1] == stem[-2]:
                        cand.insert(0, stem[:-1])     # running -> run
                else:
                    cand = [stem, stem + "e"]
                for c in cand:
                    e2 = self._user.get(c) or self._core.get(c)
                    if e2:
                        ent = e2
                        break
                if ent:
                    break

        if ent is None:
            return None
        return {
            "word": w,
            "phonetic": (ent.get("phonetic") or "").strip(),
            "defs": list(ent.get("defs") or []),
            "pos": (ent.get("pos") or "").strip(),
            "approx": bool(ent.get("approx")),
        }

    def has(self, word: str) -> bool:
        return self.lookup(word) is not None

    def approx_phonetic(self, word: str) -> str:
        """按规则生成一个近似音标（仅在词表查不到时使用）。"""
        w = (word or "").lower()
        out = []
        i = 0
        while i < len(w):
            for suf, ipa in _SUFFIX_IPA:
                if w.startswith(suf, i):
                    out.append(ipa)
                    i += len(suf)
                    break
            else:
                ch = w[i]
                out.append(_SINGLE.get(ch, ch))
                i += 1
        return "/" + "".join(out) + "/"

    # ---------------------------------------------------------------- 发音
    def _init_sapi(self) -> bool:
        if self._sapi_ready:
            return self._sapi is not None
        self._sapi_ready = True
        try:
            import win32com.client as w
            v = w.Dispatch("SAPI.SpVoice")
            # 挑一个英文语音
            for i in range(v.GetVoices().Count):
                desc = v.GetVoices().Item(i).GetDescription()
                if "English" in desc or "Zira" in desc or "David" in desc:
                    v.Voice = v.GetVoices().Item(i)
                    break
            self._sapi = v
            return True
        except Exception as e:
            self.log(f"[词典] 发音不可用: {e}")
            self._sapi = None
            return False

    def speak(self, word: str) -> bool:
        """用系统 TTS 朗读。异步，不阻塞界面。"""
        if not self._init_sapi():
            return False
        try:
            self._sapi.Rate = 0
            self._sapi.Speak((word or "").strip(), 1)   # 1 = 异步
            return True
        except Exception:
            return False

    def speak_sync(self, word: str) -> bool:
        if not self._init_sapi():
            return False
        try:
            self._sapi.Rate = 0
            self._sapi.Speak((word or "").strip(), 0)   # 0 = 同步
            return True
        except Exception:
            return False


# 单字母/字母组合的近似发音（兜底用）
_SINGLE = {
    "a": "æ", "e": "e", "i": "ɪ", "o": "ɒ", "u": "ʌ",
    "b": "b", "c": "k", "d": "d", "f": "f", "g": "ɡ", "h": "h",
    "j": "dʒ", "k": "k", "l": "l", "m": "m", "n": "n", "p": "p",
    "r": "r", "s": "s", "t": "t", "v": "v", "w": "w", "x": "ks",
    "y": "j", "z": "z",
}
