"""日志：写数据目录 logs/app.log，不可写时退回临时目录，绝不让日志把程序弄崩。"""

from __future__ import annotations

import logging
import logging.handlers
import os
import sys
import tempfile
from pathlib import Path

from . import paths

_LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"
_configured = False


def _ensure_std_streams() -> None:
    """--windowed 打包后 sys.stdout/stderr 是 None，库代码写它不会崩。"""
    if sys.stdout is None:
        try:
            sys.stdout = open(os.devnull, "w", encoding="utf-8")
        except Exception:
            pass
    if sys.stderr is None:
        try:
            sys.stderr = open(os.devnull, "w", encoding="utf-8")
        except Exception:
            pass


def setup_logging(level: int = logging.INFO) -> Path:
    global _configured
    _ensure_std_streams()
    if _configured:
        return paths.log_path()
    handlers: list[logging.Handler] = []
    target = paths.log_path()
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        handlers.append(
            logging.handlers.RotatingFileHandler(
                target, maxBytes=2 * 1024 * 1024, backupCount=3, encoding="utf-8"
            )
        )
    except Exception:
        target = Path(tempfile.gettempdir()) / "FLiNG-Game-Manager" / "app.log"
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            handlers.append(
                logging.handlers.RotatingFileHandler(
                    target, maxBytes=2 * 1024 * 1024, backupCount=2, encoding="utf-8"
                )
            )
        except Exception:
            handlers.append(logging.NullHandler())
    logging.basicConfig(level=level, format=_LOG_FORMAT, handlers=handlers, force=True)
    logging.getLogger("urllib3").setLevel(logging.WARNING)
    _configured = True
    return target


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(name)
