"""间隔重复算法（SM-2，SuperMemo 2）。

为什么选 SM-2：
- 艾宾浩斯遗忘曲线的经典工程实现，Anki 早期就是这个
- 只需要一个难度因子 + 间隔，不需要大量数据就能跑
- 简单到可以手算，出问题容易调试

核心思想：
每次复习后按「记得程度」调整间隔。记得越牢，间隔指数增长；
忘了就重置回短间隔。难度因子(ease)会随表现微调，反映这个词
对你个人的难易。

标准 SM-2 的间隔序列（quality>=3 时）：
    第 1 次 -> 1 天
    第 2 次 -> 6 天
    之后   -> 上次间隔 × ease

ease 更新公式：
    ease += 0.1 - (5-q) * (0.08 + (5-q) * 0.02)
    ease 下限 1.3（再难也不会低于这个，避免彻底背不下来时无限密集复习）

这里按「天」为单位的秒数计算，并用 next_due 时间戳表示。
"""
from __future__ import annotations

import time

DAY = 86400.0

# 忘了之后的重学间隔（秒）：10 分钟后再来一次，而不是等到明天
RELEARN_SEC = 600.0

MIN_EASE = 1.3


def schedule_next(item: dict, quality: int = 4,
                  now: float | None = None) -> dict:
    """就地更新 item 的复习计划，返回同一个 dict。

    quality:
        5 = 完全记得（太简单）
        4 = 记得（默认）
        3 = 勉强想起
        2 及以下 = 忘了
    """
    now = now if now is not None else time.time()
    q = max(0, min(5, int(quality)))

    stage = int(item.get("stage", 0))
    ease = float(item.get("ease", 2.5))
    interval = float(item.get("interval", 0.0))

    if q < 3:
        # 忘了：回到第 0 阶段，10 分钟后重来。
        # 注意 ease 也要降，否则这个词永远被当作简单词。
        stage = 0
        interval = RELEARN_SEC
        ease = max(MIN_EASE, ease - 0.2)
        item["lapses"] = int(item.get("lapses", 0)) + 1
    else:
        # 记得：按 SM-2 推进阶段
        if stage == 0:
            interval = DAY              # 第一次：1 天
            stage = 1
        elif stage == 1:
            interval = 6 * DAY          # 第二次：6 天
            stage = 2
        else:
            interval = max(interval, DAY) * ease
            stage += 1
        # ease 微调（q=4 时不变；q=5 略升；q=3 略降）
        ease = max(MIN_EASE,
                   ease + 0.1 - (5 - q) * (0.08 + (5 - q) * 0.02))

    # 间隔上限：一年。再长就没意义了（也避免浮点溢出）
    interval = min(interval, 365 * DAY)

    item["stage"] = stage
    item["ease"] = round(ease, 3)
    item["interval"] = round(interval, 3)
    item["next_due"] = now + interval
    item.setdefault("reviews", []).append(round(now, 3))
    return item


def due_label(next_due: float, now: float | None = None) -> str:
    """把 next_due 变成人话：逾期 3 天 / 今天 / 5 天后。"""
    now = now if now is not None else time.time()
    d = next_due - now
    if d <= 0:
        days = int(-d // DAY)
        if days >= 1:
            return f"逾期 {days} 天"
        mins = int(-d // 60)
        return "现在该复习" if mins < 1 else f"逾期 {mins} 分钟"
    days = d / DAY
    if days < 1 / 24:
        return f"{int(d // 60)} 分钟后"
    if days < 1:
        return f"{int(days * 24)} 小时后"
    return f"{int(days)} 天后"


def stage_label(stage: int) -> str:
    """阶段的中文说明，给界面显示。"""
    if stage <= 0:
        return "新词"
    if stage == 1:
        return "学习中"
    if stage < 4:
        return "巩固中"
    return "已掌握"
