"""模型下载脚本。

从 ModelScope（国内可直连）拉取两个本地小模型到 models/ 目录。
本机已下载过就跳过，不会重复下载。

用法：
    python tools/download_models.py            # 下载默认（base.en + opus-mt）
    python tools/download_models.py --small    # 额外下载 small.en（更准，更慢）
"""
from __future__ import annotations

import argparse
import os
import sys
import urllib.request

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MODELS = os.path.join(BASE, "models")

MIRROR = "https://www.modelscope.cn/models/{repo}/resolve/master/{file}"

# froala: 每个模型需要哪些文件
WHISPER_FILES = ["config.json", "model.bin", "tokenizer.json", "vocabulary.txt"]
OPUS_FILES = ["config.json", "generation_config.json", "tokenizer_config.json",
              "vocab.json", "source.spm", "target.spm", "pytorch_model.bin"]

TARGETS = {
    "whisper-base-en": dict(
        repo="Systran/faster-whisper-base.en", files=WHISPER_FILES, size="141 MB",
        desc="识别模型 base.en（快，默认）"),
    "whisper-small-en": dict(
        repo="Systran/faster-whisper-small.en", files=WHISPER_FILES, size="483 MB",
        desc="识别模型 small.en（更准，每句多 1.4s 开销）"),
    "opus-mt-en-zh": dict(
        repo="Helsinki-NLP/opus-mt-en-zh", files=OPUS_FILES, size="313 MB",
        desc="翻译模型 en->zh"),
}


def download(url: str, dest: str):
    tmp = dest + ".part"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=120) as r, open(tmp, "wb") as f:
        total = int(r.headers.get("Content-Length") or 0)
        got = 0
        while True:
            chunk = r.read(1 << 20)
            if not chunk:
                break
            f.write(chunk)
            got += len(chunk)
            if total:
                pct = got * 100 // total
                print(f"\r    {os.path.basename(dest)} {pct:3d}% "
                      f"({got/1e6:.0f}/{total/1e6:.0f} MB)", end="", flush=True)
    print()
    os.replace(tmp, dest)


def fetch(name: str) -> bool:
    info = TARGETS[name]
    d = os.path.join(MODELS, name)
    os.makedirs(d, exist_ok=True)
    print(f"\n[{name}] {info['desc']}  ~{info['size']}")
    ok = True
    for fn in info["files"]:
        dest = os.path.join(d, fn)
        if os.path.exists(dest) and os.path.getsize(dest) > 1024:
            print(f"    已存在 {fn}")
            continue
        url = MIRROR.format(repo=info["repo"], file=fn)
        try:
            print(f"    下载 {fn} …")
            download(url, dest)
        except Exception as e:
            print(f"    [失败] {fn}: {e}")
            ok = False
    return ok


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--small", action="store_true", help="同时下载 small.en")
    ap.add_argument("--only", default=None, help="只下载指定模型")
    a = ap.parse_args()

    names = list(TARGETS)
    if not a.small:
        names = [n for n in names if n != "whisper-small-en"]
    if a.only:
        names = [a.only]

    os.makedirs(MODELS, exist_ok=True)
    result = {n: fetch(n) for n in names}

    print("\n" + "=" * 50)
    for n, ok in result.items():
        print(f"  {'OK  ' if ok else 'FAIL'} {n}")
    if not all(result.values()):
        print("\n有文件下载失败，请检查网络后重试。")
        return 1
    print("\n模型就绪，可以运行 main.py 了。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
