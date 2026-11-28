# -*- coding: utf-8 -*-
"""对话框冒烟：详情（风灵月影 / 小幸各一个）+ 手动绑定，截图后退出。

用法：FLINGMGR_HOME=C:\\FLYYGLQ python tools/ui_dialogs_test.py
"""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

OUT = ROOT / "shots"
OUT.mkdir(parents=True, exist_ok=True)


def grab(window_root, name: str) -> None:
    from PIL import ImageGrab

    # 等后台任务把结果投递回 Tk 主线程并渲染（必须真正跑事件循环，不能只 sleep）
    for _ in range(24):
        window_root.update_idletasks()
        window_root.update()
        time.sleep(0.05)
    x = window_root.winfo_rootx()
    y = window_root.winfo_rooty()
    w = window_root.winfo_width()
    h = window_root.winfo_height()
    path = OUT / f"dialog_{name}.png"
    ImageGrab.grab(bbox=(x, y, x + w, y + h)).save(path)
    print("saved:", path)


def main() -> int:
    from flingmgr import logging_setup, theme

    theme.init_dpi()
    logging_setup.setup_logging()
    from flingmgr.app import App
    from flingmgr.ui import BindDialog, DetailDialog, MainWindow

    app = App()
    window = MainWindow(app)
    root = window.root
    root.lift()
    try:
        root.attributes("-topmost", True)
    except Exception:
        pass

    deadline = time.time() + 40
    while time.time() < deadline and not app.entries():
        root.update()
        time.sleep(0.2)
    print("目录条目:", len(app.entries()), "游戏:", len(app.installed_games))

    def run() -> None:
        try:
            xiaoxing = next((e for e in app.entries() if e.source == "xiaoxing"), None)
            fling = next((e for e in app.entries() if e.source == "fling"), None)
            if xiaoxing is not None:
                dialog = DetailDialog(window, xiaoxing)
                grab(dialog.top, "detail_xiaoxing")
                dialog.top.destroy()
            if fling is not None:
                dialog = DetailDialog(window, fling)
                grab(dialog.top, "detail_fling")
                dialog.top.destroy()
            if app.installed_games:
                binder = BindDialog(window, app.installed_games[0])
                grab(binder.top, "bind")
                binder.top.destroy()
            grab(root, "main_after_dialogs")
        finally:
            root.after(300, root.destroy)

    root.after(1500, run)
    root.mainloop()
    print("done")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
