"""入口：图形界面（默认）或命令行（--console ...）。"""

from __future__ import annotations

import os
import sys


def _fix_streams() -> None:
    """--windowed 打包后 stdout/stderr 是 None；某些库会写它，先兜住。"""
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    _fix_streams()
    argv = list(sys.argv[1:] if argv is None else argv)

    from . import logging_setup, theme

    theme.init_dpi()
    logfile = logging_setup.setup_logging()
    import logging

    log = logging.getLogger("__main__")
    from . import __version__

    log.info("风灵月影游戏管理器 v%s 启动，日志：%s", __version__, logfile)

    if "--console" in argv or "--cli" in argv:
        from .cli import run

        return run([a for a in argv if a not in ("--console", "--cli")])

    from .ui import run_app

    return run_app(argv)


if __name__ == "__main__":
    raise SystemExit(main())
