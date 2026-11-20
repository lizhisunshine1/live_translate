"""离线修补已生成的 ASS 字幕：合并残句 / 补句末标点 / 重新折行拆分。

不重跑识别与翻译（那要十几分钟），直接对已有 ass 做四步整理：
  1. 合并被 whisper 切在半句的残句（英文语法未完 且 中文也断在半句）
  2. 补中文句末标点
  3. 超长条目按标点拆成多条
  4. 按配置行宽重新折行

用法：
    python tools/polish_ass.py <目录或文件> [...]
    python tools/polish_ass.py "D:\\videos" --dry-run
    python tools/polish_ass.py "D:\\videos" --no-merge
"""
import io
import os
import re
import sys

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)

from app.batch_subs import (  # noqa: E402
    build_ass, _finalize_punct, _is_residual_en, _display_width,
)

# 中文接缝补逗号的触发词
_ZH_NEED_COMMA = ("这款", "那个", "这个", "这种", "那些", "这些")
_ZH_COMMA_HEAD = ("但", "不过", "可是", "所以", "而且", "然后", "因为", "如果",
                  "虽然", "而是", "还有", "或者")


def _t2s(s: str) -> float:
    h, m, rest = s.strip().split(":")
    sec, cs = rest.split(".")
    return int(h) * 3600 + int(m) * 60 + int(sec) + int(cs) / 100.0


def _parse_ass(path: str) -> tuple[list[dict], str]:
    """解析 ass 成 cue 列表。返回 (cues, eol)。"""
    raw = io.open(path, encoding="utf-8-sig").read()
    eol = "\r\n" if "\r\n" in raw else "\n"
    cues, pend = [], None
    for l in raw.splitlines():
        if not l.startswith("Dialogue"):
            continue
        parts = l.split(",", 9)
        if len(parts) < 10:
            continue
        style = parts[3].strip()
        txt = parts[9].replace("\\N", " ").strip()
        if style == "ZH":
            if pend:
                cues.append(pend)
            pend = {"start": _t2s(parts[1]), "end": _t2s(parts[2]),
                    "en": "", "zh": txt}
        elif style == "EN":
            if pend is None:
                pend = {"start": _t2s(parts[1]), "end": _t2s(parts[2]),
                        "en": txt, "zh": ""}
            else:
                pend["en"] = txt
    if pend:
        cues.append(pend)
    return cues, eol


def _join_zh(a: str, b: str) -> str:
    """中文拼接：清理接缝标点，必要时补逗号。"""
    a, b = (a or "").strip(), (b or "").strip()
    if not a:
        return b
    if not b:
        return a
    tail_comma = bool(re.search(r"[，、；：]$", a))
    a = re.sub(r"[，、；：]+$", "", a)
    if tail_comma or b.startswith(_ZH_COMMA_HEAD) or a.endswith(_ZH_NEED_COMMA):
        return a + "，" + b
    return a + b


def _join_en(a: str, b: str) -> str:
    a, b = (a or "").strip(), (b or "").strip()
    if not a:
        return b
    if not b:
        return a
    if a.endswith(("-", "—")):
        return a + b
    return a + " " + b


def polish(cues: list[dict], merge: bool = True) -> tuple[list[dict], dict]:
    """执行 合并 → 补标点 两步。返回 (cues, 统计)。"""
    merged_n = 0
    if merge:
        out = []
        for c in cues:
            if out:
                prev = out[-1]
                if _is_residual_en(prev["en"], c["en"]):
                    prev["en"] = _join_en(prev["en"], c["en"])
                    prev["zh"] = _join_zh(prev["zh"], c["zh"])
                    prev["end"] = max(prev["end"], c["end"])
                    merged_n += 1
                    continue
            out.append(dict(c))
        cues = out

    punct_n = 0
    for i, c in enumerate(cues):
        nxt = cues[i + 1]["en"] if i + 1 < len(cues) else ""
        new = _finalize_punct(c["zh"], c["en"], nxt)
        if new != c["zh"]:
            punct_n += 1
            c["zh"] = new
    return cues, {"merged": merged_n, "punct": punct_n}


def process_file(path: str, dry_run: bool = False, merge: bool = True) -> dict:
    from app.config import Config
    cfg = Config()
    cues, eol = _parse_ass(path)
    before = len(cues)
    cues, st = polish(cues, merge=merge)
    ass = build_ass(cues, title=os.path.splitext(os.path.basename(path))[0], cfg=cfg)

    # 校验：不应丢字
    lost = []
    for c in cues:
        if not c["zh"]:
            lost.append(c)

    if not dry_run:
        io.open(path, "w", encoding="utf-8-sig", newline=eol).write(ass)
    return {"before": before, "after": len(cues),
            "merged": st["merged"], "punct": st["punct"], "empty": len(lost)}


def iter_ass(targets):
    for t in targets:
        if os.path.isfile(t) and t.lower().endswith(".ass"):
            yield t
        elif os.path.isdir(t):
            for n in sorted(os.listdir(t)):
                if n.lower().endswith(".ass"):
                    yield os.path.join(t, n)


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    dry = "--dry-run" in sys.argv
    merge = "--no-merge" not in sys.argv
    if not args:
        print(__doc__)
        return 1
    files = list(iter_ass(args))
    if not files:
        print("没找到 .ass 文件")
        return 1
    for p in files:
        r = process_file(p, dry_run=dry, merge=merge)
        print("%s: %d -> %d 条（合并%d，补标点%d）%s"
              % (os.path.basename(p), r["before"], r["after"],
                 r["merged"], r["punct"], "（预览）" if dry else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
