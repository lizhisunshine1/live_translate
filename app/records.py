"""结构化记录存储：给「记录浏览窗口」用的数据层。

为什么不复用 archive.py：
`archive.py` 面向「人翻文件夹」，一个句子散成 .txt + .wav 两个文件，
要读全部内容得 glob 一堆小文件；而记录窗口需要**按时间顺序快速列出、
支持“本次会话”和“历史某天”两种视图**，JSONL 一条一行最合适：

    records/
        2026-11-21.jsonl        当天全部记录，逐行一个 JSON
        vocab.json              生词本（跨天累积）

JSONL 的好处：
- 追加写、断点安全（崩了也只有最后一行坏）
- 一行一条，`tail -n 50` 就能看最近的
- 不需要数据库依赖，用户可以直接用文本编辑器打开

每条记录的字段：
    ts      挂钟时间戳（time.time()）
    en      英文原文
    zh      中文译文
    t0/t1   该段在会话内的起止秒数（可选，用于按音频定位）
"""
from __future__ import annotations

import json
import os
import threading
import time
from datetime import datetime


class RecordStore:
    """线程安全的记录存储（JSONL 按天分文件）。"""

    def __init__(self, root_dir: str, log=None):
        self.root = os.path.abspath(root_dir)
        self.log = log or (lambda *_: None)
        self._lock = threading.Lock()
        self._count = 0
        os.makedirs(self.root, exist_ok=True)

    # ---------------------------------------------------------------- 写入
    def add(self, en: str, zh: str, ts: float | None = None,
            audio: str | None = None) -> dict | None:
        """追加一条记录。返回写入的 dict（失败返回 None）。"""
        en = (en or "").strip()
        zh = (zh or "").strip()
        if not en:
            return None
        ts = ts if ts is not None else time.time()
        rec = {
            "ts": round(ts, 3),
            "en": en,
            "zh": zh,
        }
        if audio:
            rec["audio"] = audio
        try:
            day = datetime.fromtimestamp(ts).strftime("%Y-%m-%d")
            path = os.path.join(self.root, f"{day}.jsonl")
            with self._lock:
                with open(path, "a", encoding="utf-8") as f:
                    f.write(json.dumps(rec, ensure_ascii=False) + "\n")
                self._count += 1
            return rec
        except Exception as e:
            self.log(f"[记录] 写入失败: {e}")
            return None

    # ---------------------------------------------------------------- 读取
    def days(self) -> list[str]:
        """所有有记录的日期，最新在前。"""
        try:
            names = [f[:-6] for f in os.listdir(self.root)
                     if f.endswith(".jsonl")]
            return sorted(names, reverse=True)
        except Exception:
            return []

    def load_day(self, day: str) -> list[dict]:
        """读某一天的全部记录（按时间顺序）。"""
        path = os.path.join(self.root, f"{day}.jsonl")
        out: list[dict] = []
        if not os.path.isfile(path):
            return out
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                for ln in f:
                    ln = ln.strip()
                    if not ln:
                        continue
                    try:
                        d = json.loads(ln)
                    except Exception:
                        continue          # 跳过损坏行，不影响其他记录
                    if d.get("en"):
                        out.append(d)
        except Exception as e:
            self.log(f"[记录] 读取失败 {day}: {e}")
        return out

    def load_today(self) -> list[dict]:
        return self.load_day(datetime.now().strftime("%Y-%m-%d"))

    def count(self) -> int:
        return self._count


class VocabStore:
    """生词本：保存被标记的单词及其语境句子。

    数据存在 `vocab.json`（一个数组），结构：
        {
          "word":        "anxious",
          "lemma":       "anxious",        # 小写化，用于去重
          "added":       1795149136.0,
          "context":     ["前两句", "前一句", "所在句", "后一句", "后两句"],
          "context_idx": 2,                # 所在句在 context 里的下标
          "zh":          "所在句的中文",
          "reviews":     [],               # 复习时间戳列表
          "stage":       0,                # 复习阶段（间隔重复）
          "next_due":    1795152736.0,     # 下次该复习的时间
          "ease":        2.5,              # SM-2 难度因子
        }
    """

    def __init__(self, root_dir: str, log=None):
        self.path = os.path.join(os.path.abspath(root_dir), "vocab.json")
        self.log = log or (lambda *_: None)
        self._lock = threading.Lock()
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        self._items: list[dict] = self._load()

    def _load(self) -> list[dict]:
        if not os.path.isfile(self.path):
            return []
        try:
            with open(self.path, encoding="utf-8") as f:
                d = json.load(f)
            return d if isinstance(d, list) else []
        except Exception as e:
            self.log(f"[生词] 读取失败: {e}")
            return []

    def _save(self):
        try:
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self._items, f, ensure_ascii=False, indent=1)
            os.replace(tmp, self.path)     # 原子替换，避免写坏
        except Exception as e:
            self.log(f"[生词] 保存失败: {e}")

    # ---------------------------------------------------------------- 对外
    def add(self, word: str, context: list[str], context_idx: int,
            zh: str = "") -> dict | None:
        """标记一个生词。同词已存在则只更新语境，不重复添加。"""
        word = (word or "").strip().strip(".,!?;:\"'()[]")
        if not word:
            return None
        lemma = word.lower()
        now = time.time()
        with self._lock:
            for it in self._items:
                if it.get("lemma") == lemma:
                    # 已存在：补一条语境（同一个词在不同句子里出现很有价值）
                    ctxs = it.setdefault("contexts", [])
                    if context and context not in ctxs:
                        ctxs.append(context)
                    self._save()
                    return it
            item = {
                "word": word,
                "lemma": lemma,
                "added": now,
                "contexts": [context] if context else [],
                "context_idx": context_idx,
                "zh": zh,
                "reviews": [],
                "stage": 0,
                "ease": 2.5,
                "next_due": now,          # 新词立刻到期，先学一遍
            }
            self._items.append(item)
            self._save()
            return item

    def items(self) -> list[dict]:
        with self._lock:
            return list(self._items)

    def due(self, now: float | None = None) -> list[dict]:
        now = now if now is not None else time.time()
        with self._lock:
            return [it for it in self._items
                    if float(it.get("next_due", 0)) <= now]

    def review(self, lemma: str, quality: int = 4) -> dict | None:
        """按 SM-2 算法更新一个词的复习计划。

        quality: 0-5，>=3 表示记得。这里只做二分会话（记得/忘了），
        默认给 4 分，配合算法里的 ease 调整足够用。
        """
        from .review import schedule_next
        with self._lock:
            for it in self._items:
                if it.get("lemma") == lemma:
                    schedule_next(it, quality)
                    self._save()
                    return it
        return None

    def remove(self, lemma: str):
        with self._lock:
            self._items = [it for it in self._items
                           if it.get("lemma") != lemma]
            self._save()

    def count(self) -> int:
        with self._lock:
            return len(self._items)
