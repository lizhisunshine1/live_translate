"""测试记录窗口相关功能：存储、语境捕获、SM-2 排期、词典。

这些是新增功能，回归时最容易坏，所以单独固化。
不打开真实窗口（用 withdraw 的 root），保证能在无人值守下跑完。
"""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
import time
import tkinter as tk

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.dict import Dictionary                    # noqa: E402
from app.records import RecordStore, VocabStore    # noqa: E402
from app.records_ui import RecordsWindow           # noqa: E402
from app.review import DAY, schedule_next          # noqa: E402

fails: list[str] = []


def check(name: str, cond: bool, extra: str = "") -> None:
    print(f"  {'[OK]  ' if cond else '[失败]'} {name}"
          + (f"  {extra}" if extra else ""))
    if not cond:
        fails.append(name)


def main() -> int:
    tmp = tempfile.mkdtemp(prefix="rec_test_")
    try:
        print("1. 记录存储")
        rs = RecordStore(tmp)
        for en, zh in [("First sentence here.", "第一句"),
                       ("Second sentence here.", "第二句"),
                       ("I am really anxious about this.", "第三句"),
                       ("Fourth sentence here.", "第四句"),
                       ("Fifth sentence here.", "第五句"),
                       ("Sixth sentence here.", "第六句")]:
            rs.add(en, zh)
        check("写入 6 条", rs.count() == 6)
        check("按天分文件", len(rs.days()) == 1, str(rs.days()))
        day = rs.load_today()
        check("读回 6 条", len(day) == 6)
        check("中英都在", bool(day[0].get("en")) and bool(day[0].get("zh")))

        print("\n2. 生词本与语境捕获")
        vs = VocabStore(tmp)
        ctx = [day[i]["en"] for i in range(5)]
        vs.add("anxious", ctx, 2, day[2]["zh"])
        check("标记成功", vs.count() == 1)
        it = vs.items()[0]
        check("语境 5 句（前后各两句）", len(it["contexts"][0]) == 5,
              f"实际 {len(it['contexts'][0])}")
        check("目标句在下标 2", it["context_idx"] == 2)
        vs.add("anxious", ["另一段语境"], 0, "")
        check("重复标记不新增", vs.count() == 1)
        check("语境累积到 2 条", len(vs.items()[0]["contexts"]) == 2)

        print("\n3. SM-2 排期")
        item = {"word": "t", "ease": 2.5, "stage": 0, "reviews": []}
        now = 1_000_000.0
        schedule_next(item, 4, now)
        check("首次 1 天", abs(item["interval"] - DAY) < 1)
        now = item["next_due"]
        schedule_next(item, 4, now)
        check("第二次 6 天", abs(item["interval"] - 6 * DAY) < 1)
        now = item["next_due"]
        schedule_next(item, 4, now)
        check("第三次约 15 天", abs(item["interval"] - 15 * DAY) < 60)
        schedule_next(item, 2, now)
        check("忘了回到 10 分钟", item["interval"] < DAY / 10,
              f"{item['interval']:.0f}s")
        check("lapses 记录", item.get("lapses", 0) >= 1)

        print("\n4. 离线词典")
        d = Dictionary()
        r = d.lookup("anxious")
        check("查到 anxious", r is not None and "焦虑" in r["defs"][0])
        check("带音标", bool(r and r["phonetic"]))
        r2 = d.lookup("studies")
        check("词形还原 studies→study",
              r2 is not None and "学习" in r2["defs"][0])
        check("查不到返回 None", d.lookup("zzzqqqxxx") is None)
        check("近似音标非空", bool(d.approx_phonetic("flabbergasted")))

        print("\n5. 记录窗口")
        root = tk.Tk()
        root.withdraw()
        w = RecordsWindow(root, rs, vs, d)
        w.win.update()
        check("打开不报错", w.win.winfo_exists())
        check("列出 6 条", len(w._rows) == 6, f"实际 {len(w._rows)}")
        check("日期下拉有值", bool(w.day_box.cget("values")))
        # 模拟点词
        w._on_word_click("anxious", day[2]["en"])
        check("点词显示释义", "焦虑" in w.lb_def.cget("text"))
        check("语境预览 5 句", len(w._cur_ctx) == 5,
              f"实际 {len(w._cur_ctx)}")
        check("语境目标句正确", w._cur_ctx_idx == 2)
        # 生词本视图
        w.show_vocab()
        w.win.update()
        check("生词本视图不报错", True)
        w.close()
        root.destroy()

        print("\n6. 持久化")
        vs2 = VocabStore(tmp)
        check("生词本重新加载", vs2.count() == 1)
        rs2 = RecordStore(tmp)
        check("记录重新加载", len(rs2.load_today()) == 6)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    print("\n" + "=" * 58)
    if fails:
        print(f"有 {len(fails)} 项失败：")
        for f in fails:
            print("  -", f)
        return 1
    print("结论: 记录/生词/复习/词典 全部正常")
    return 0


if __name__ == "__main__":
    sys.exit(main())
