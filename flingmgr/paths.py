"""路径解析：便携模式优先，只读目录自动回退到 %LOCALAPPDATA%。

数据目录选择顺序：
1. 环境变量 ``FLINGMGR_HOME``（显式指定，填父目录或数据目录本身都能识别）
2. 程序所在文件夹（打包后 = exe 目录，源码运行 = 项目根目录）
3. ``%LOCALAPPDATA%\\FLiNG-Game-Manager``（程序目录不可写时）
"""

from __future__ import annotations

import os
import sys
import tempfile
from functools import lru_cache
from pathlib import Path

APP_NAME = "风灵月影游戏管理器"
APP_DIR_NAME = "FLiNG-Game-Manager"
ENTRY_EXE_NAME = "FlingGameManager.exe"


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def app_root() -> Path:
    """程序根目录：打包后是 exe 所在目录，源码运行是项目根目录。"""
    if is_frozen():
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def resource_root() -> Path:
    """只读资源根目录（打包后是 PyInstaller 解包目录）。"""
    base = getattr(sys, "_MEIPASS", None)
    if base:
        return Path(base)
    return app_root()


def resource(*parts: str) -> Path:
    return resource_root().joinpath(*parts)


def _writable(path: Path) -> bool:
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe = path / ".write_probe"
        probe.write_text("1", encoding="utf-8")
        probe.unlink()
        return True
    except Exception:
        return False


@lru_cache(maxsize=1)
def data_dir() -> Path:
    env = os.environ.get("FLINGMGR_HOME", "").strip().strip('"')
    if env:
        p = Path(env).expanduser()
        # 允许填父目录：父目录下已有同名数据目录就进去
        if p.name.lower() != APP_DIR_NAME.lower() and (p / APP_DIR_NAME).exists():
            return (p / APP_DIR_NAME).resolve()
        return p.resolve()
    candidates = [app_root()]
    local = os.environ.get("LOCALAPPDATA", "")
    if local:
        candidates.append(Path(local) / APP_DIR_NAME)
    else:
        candidates.append(Path(tempfile.gettempdir()) / APP_DIR_NAME)
    for cand in candidates:
        if _writable(cand):
            return cand.resolve()
    fallback = Path(tempfile.gettempdir()) / APP_DIR_NAME
    fallback.mkdir(parents=True, exist_ok=True)
    return fallback.resolve()


def config_path() -> Path:
    return data_dir() / "config.json"


def library_path() -> Path:
    return data_dir() / "library.json"


def installed_path() -> Path:
    return data_dir() / "installed_trainers.json"


def aliases_path() -> Path:
    return data_dir() / "aliases.json"


def translations_path() -> Path:
    return data_dir() / "translations_zh.json"


def cache_dir() -> Path:
    return data_dir() / "cache"


def pages_cache_dir() -> Path:
    return cache_dir() / "pages"


def trainers_dir() -> Path:
    return data_dir() / "trainers"


def logs_dir() -> Path:
    return data_dir() / "logs"


def log_path() -> Path:
    return logs_dir() / "app.log"


def bundled_json(name: str) -> Path:
    """打包进 exe 的只读数据（data/ 目录）。"""
    p = resource("data", name)
    if p.exists():
        return p
    return app_root() / "data" / name


def ensure_dirs() -> None:
    for p in (data_dir(), cache_dir(), pages_cache_dir(), trainers_dir(), logs_dir()):
        try:
            p.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass


def icon_paths() -> list[Path]:
    """候选图标：exe 目录 data/ → 打包资源 data/ → 项目 data/。"""
    out: list[Path] = []
    for base in (app_root(), resource_root(), app_root() / "data"):
        for name in ("app.ico", "data/app.ico", "app_icon.png", "data/app_icon.png"):
            p = base / name
            if p.exists() and p not in out:
                out.append(p)
    return out


def background_image_path() -> Path:
    """默认壁纸：优先 data/background.jpg（v2.0.1 起），兼容旧版的 background.png。"""
    names = ("background.jpg", "background.jpeg", "background.webp", "background.png")
    for base in (resource("data"), app_root() / "data"):
        for name in names:
            candidate = base / name
            if candidate.exists():
                return candidate
    return app_root() / "data" / "background.jpg"


def is_portable() -> bool:
    """数据是否写在程序目录（便携模式）。"""
    try:
        return data_dir() == app_root().resolve()
    except OSError:
        return False
