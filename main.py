"""风灵月影游戏管理器 入口（源码运行：python main.py；打包入口也是这里）。"""

from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from flingmgr.main import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
