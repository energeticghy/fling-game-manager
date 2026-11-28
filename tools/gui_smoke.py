"""GUI 冒烟测试：真实建窗、切标签页、截图，然后退出。

用法：
    python tools/gui_smoke.py                  # 用隔离数据目录，跑完留截图
    python tools/gui_smoke.py --real           # 用真实数据目录（默认 workspace 项目目录）
    python tools/gui_smoke.py --seconds 12      # 窗口停留秒数

截图存到 shots/gui_smoke_*.png。
"""

from __future__ import annotations

import argparse
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--real", action="store_true")
    parser.add_argument("--seconds", type=float, default=8.0)
    parser.add_argument("--out", default=os.path.join(ROOT, "shots"))
    args = parser.parse_args()

    if not args.real:
        os.environ.setdefault("FLINGMGR_HOME", os.path.join(ROOT, "shots", "smoke_data"))

    os.makedirs(args.out, exist_ok=True)
    from flingmgr import logging_setup, theme

    theme.init_dpi()
    logging_setup.setup_logging()
    import tkinter as tk

    from PIL import ImageGrab

    from flingmgr.app import App
    from flingmgr.ui import MainWindow

    app = App()
    window = MainWindow(app)
    root = window.root
    shots: list[str] = []

    def grab(name: str) -> None:
        try:
            root.lift()
            root.attributes("-topmost", True)
            root.focus_force()
        except Exception:
            pass
        root.update_idletasks()
        root.update()
        time.sleep(0.4)
        x = root.winfo_rootx()
        y = root.winfo_rooty()
        w = root.winfo_width()
        h = root.winfo_height()
        image = ImageGrab.grab(bbox=(x, y, x + w, y + h))
        path = os.path.join(args.out, f"gui_smoke_{name}.png")
        image.save(path)
        shots.append(path)
        print("saved:", path)

    def script() -> None:
        grab("games")
        window.show_page("library")
        grab("library")
        window.show_page("catalog")
        grab("catalog")
        window.show_page("settings")
        grab("settings")
        window.show_page("games")
        print("tabs ok, shutting down")
        root.after(300, root.destroy)

    def start() -> None:
        # 等首屏后台任务（载入目录）跑一会儿
        root.after(int(args.seconds * 1000), script)

    start()
    try:
        root.mainloop()
    except Exception as exc:  # 让脚本以非零码退出，方便 CI
        print("GUI 冒烟失败：", exc)
        return 1
    print(f"完成，截图 {len(shots)} 张")
    return 0 if shots else 1


if __name__ == "__main__":
    raise SystemExit(main())
