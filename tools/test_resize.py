"""验证悬浮框边缘拖拽缩放。

不依赖真实鼠标：构造假的鼠标事件直接调用 overlay 的处理方法，
检查窗口几何是否按预期变化。
"""
import os
import sys
import tkinter as tk

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)

from app.config import Config  # noqa: E402
from app.overlay import SubtitleOverlay  # noqa: E402


class Evt:
    """假的鼠标事件。"""
    def __init__(self, x, y, x_root=None, y_root=None):
        self.x = x
        self.y = y
        self.x_root = x_root if x_root is not None else x
        self.y_root = y_root if y_root is not None else y


def main():
    cfg = Config()
    cfg.width_ratio = 0.62
    root = tk.Tk()
    ov = SubtitleOverlay(cfg, root)
    ov.quit_app = lambda: root.destroy()
    ov.toggle_english = lambda: None
    ov.push("这是一句测试字幕。", "This is a test subtitle.")
    for _ in range(3):
        ov._render(); root.update_idletasks(); root.update()

    W0, H0 = ov.w, ov.h
    X0, Y0 = root.winfo_x(), root.winfo_y()
    print(f"初始几何: {W0}x{H0} at ({X0},{Y0})  边缘阈值 {ov.EDGE_PX}px\n")

    ok = True

    # ---- 1. 边缘命中检测 ----
    print("1. 边缘命中检测")
    cases = [
        ((W0 // 2, 3), "n", "上边"),
        ((W0 // 2, H0 - 3), "s", "下边"),
        ((3, H0 // 2), "w", "左边"),
        ((W0 - 3, H0 // 2), "e", "右边"),
        ((3, 3), "nw", "左上角"),
        ((W0 - 3, 3), "ne", "右上角"),
        ((3, H0 - 3), "sw", "左下角"),
        ((W0 - 3, H0 - 3), "se", "右下角"),
        ((W0 // 2, H0 // 2), None, "中间"),
    ]
    for (mx, my), want, label in cases:
        got = ov._hit_edge(mx, my)
        good = got == want
        ok = ok and good
        print(f"   [{'OK ' if good else 'BAD'}] {label:6} ({mx:3d},{my:3d}) -> {got!r} (期望 {want!r})")

    # ---- 2. 拖右下角放大 ----
    print("\n2. 拖右下角放大 (+100, +50)")
    ov._on_press(Evt(W0 - 3, H0 - 3, W0 - 3, H0 - 3))
    assert ov._edge == "se", ov._edge
    ov._on_drag(Evt(W0 - 3 + 100, H0 - 3 + 50, W0 - 3 + 100, H0 - 3 + 50))
    root.update_idletasks()
    W1, H1 = ov.w, ov.h
    print(f"   尺寸 {W0}x{H0} -> {W1}x{H1}")
    good = (W1 == W0 + 100) and (H1 == H0 + 50)
    ok = ok and good
    print(f"   [{'OK ' if good else 'BAD'}] 期望 {W0+100}x{H0+50}")
    ov._on_release(Evt(0, 0))

    # ---- 3. 拖左上角缩小（位置也要跟着变）----
    print("\n3. 拖左上角 (+40, +30)：应缩小且左上角移动")
    before_w, before_h = ov.w, ov.h
    bx, by = root.winfo_x(), root.winfo_y()
    ov._on_press(Evt(3, 3, 3, 3))
    assert ov._edge == "nw", ov._edge
    ov._on_drag(Evt(3 + 40, 3 + 30, 43, 33))
    root.update_idletasks()
    after_w, after_h = ov.w, ov.h
    ax, ay = root.winfo_x(), root.winfo_y()
    print(f"   尺寸 {before_w}x{before_h} -> {after_w}x{after_h}")
    print(f"   位置 ({bx},{by}) -> ({ax},{ay})")
    good = (after_w == before_w - 40) and (after_h == before_h - 30) \
        and (ax == bx + 40) and (ay == by + 30)
    ok = ok and good
    print(f"   [{'OK ' if good else 'BAD'}] 尺寸缩小且位置右移下移")
    ov._on_release(Evt(0, 0))

    # ---- 4. 最小尺寸保护 ----
    print("\n4. 最小尺寸保护（猛拖左上角）")
    ov._on_press(Evt(3, 3, 3, 3))
    ov._on_drag(Evt(3000, 3000, 3000, 3000))
    root.update_idletasks()
    print(f"   尺寸 = {ov.w}x{ov.h}（下限应为 200x60）")
    good = ov.w >= 200 and ov.h >= 60
    ok = ok and good
    print(f"   [{'OK ' if good else 'BAD'}] 未小于最小值")
    ov._on_release(Evt(0, 0))

    # ---- 5. 手动尺寸不被内容重排覆盖 ----
    print("\n5. 手动尺寸是否被 _render 覆盖")
    ov._user_h = 200
    ov.h = 200
    ov._render()
    root.update_idletasks()
    good = ov.h == 200
    ok = ok and good
    print(f"   [{'OK ' if good else 'BAD'}] 手动高度 200 保持为 {ov.h}")

    # ---- 6. 恢复默认大小 ----
    print("\n6. 恢复默认大小")
    ov.reset_size()
    root.update_idletasks()
    expect_w = int(root.winfo_screenwidth() * cfg.width_ratio)
    good = ov.w == expect_w and ov._user_h is None
    ok = ok and good
    print(f"   [{'OK ' if good else 'BAD'}] 宽度回到 {ov.w}（期望 {expect_w}），手动高度已清除")

    print("\n结论:", "边缘缩放功能正常" if ok else "有问题")
    root.destroy()
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
