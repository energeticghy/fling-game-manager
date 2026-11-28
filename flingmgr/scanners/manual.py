"""自定义目录（manual）扫描。

设置里添加任意目录后，向下找最多 3 层：
* 目录里直接有游戏 exe → 该目录就是一个游戏（名字取目录名）
* 目录本身没有 exe，但标准子目录（``bin/x64``、``bin/win64``、``Binaries/Win64``、
  ``Engine/Binaries/Win64``）或同名的子目录 exe 有主程序 → 该目录也是一个游戏

会跳过 bin/redist/engine 等纯工具子目录，避免把运行库、安装器、引擎工具识别成
独立游戏；已识别为游戏的目录不再向下展开。
"""

from __future__ import annotations

from pathlib import Path

from ..logging_setup import get_logger
from ..models import Game, normalize
from . import base

log = get_logger(__name__)

MAX_DEPTH = 3

# 展开时要跳过的子目录名（这些目录里的 exe 是工具/运行库，不是独立游戏）
_SKIP_SUBDIRS = {
    "bin",
    "binaries",
    "engine",
    "redist",
    "redists",
    "redistributables",
    "_commonredist",
    "commonredist",
    "directx",
    "vcredist",
    "dotnet",
    "support",
    "thirdparty",
    "tools",
    "crashreporters",
    "crashpad",
    "installers",
}


def _direct_exes(directory: Path) -> list[Path]:
    """目录里“看起来像游戏”的直接 exe 文件。"""
    exes: list[Path] = []
    try:
        entries = sorted(directory.iterdir(), key=lambda p: p.name.lower())
    except OSError:
        return exes
    for entry in entries:
        try:
            if entry.is_file() and entry.suffix.lower() == ".exe" and base.is_game_exe_name(entry.stem):
                exes.append(entry)
        except OSError:
            continue
    return exes


def _known_subdir_exe(directory: Path, name: str) -> str:
    """目录里没有直接 exe 时，从标准子目录/同名 exe 里找主程序。"""
    for relative in (
        ("bin", "x64"),
        ("bin", "win64"),
        ("Binaries", "Win64"),
    ):
        target = directory.joinpath(*relative)
        if not target.is_dir():
            continue
        exe = base.pick_main_exe(target, name)
        if exe:
            return exe
    hint = normalize(name)
    if hint:
        try:
            for path, depth in base.iter_exes(directory, max_depth=2):
                if depth == 0:
                    continue
                if normalize(path.stem).startswith(hint):
                    return str(path)
        except Exception:  # pragma: no cover - 防御性
            pass
    return ""


def _walk_dirs(root: Path):
    """按层序遍历 root 下 1..MAX_DEPTH 层的目录（不进入 _SKIP_SUBDIRS）。"""
    current: list[Path] = [root]
    for depth in range(1, MAX_DEPTH + 1):
        next_level: list[Path] = []
        for directory in current:
            try:
                children = sorted(directory.iterdir(), key=lambda p: p.name.lower())
            except OSError:
                continue
            for child in children:
                try:
                    if not child.is_dir() or child.name.lower() in _SKIP_SUBDIRS:
                        continue
                except OSError:
                    continue
                yield child, depth
                next_level.append(child)
        current = next_level


def _make_game(directory: Path, root: Path, exe_path: str) -> Game:
    return Game(
        name=directory.name,
        platform="manual",
        app_id="",
        install_dir=str(directory),
        exe_path=exe_path,
        size_bytes=base.dir_size(directory),
        installed=True,
        raw={"root": str(root)},
    )


def _scan_root(root: Path) -> list[Game]:
    games: list[Game] = []
    for directory, _depth in _walk_dirs(root):
        # 已经识别为游戏的目录，不再把它的子目录当游戏（例如 Game\\data\\...）
        if any(base.path_key(directory).startswith(base.path_key(game.install_dir) + "\\") for game in games):
            continue
        direct = _direct_exes(directory)
        if direct:
            exe_path = base.pick_main_exe(directory, directory.name)
            if not exe_path:
                exe_path = str(direct[0])
        else:
            exe_path = _known_subdir_exe(directory, directory.name)
            if not exe_path:
                continue
        games.append(_make_game(directory, root, exe_path))
    return games


def scan(config, progress=None) -> tuple[list[Game], list[str]]:
    """扫描 config.manual_game_dirs 里配置的自定义目录。"""
    try:
        return _scan(config, progress)
    except Exception:  # 兜底：扫描层不允许把异常抛给界面
        log.exception("自定义目录扫描失败")
        return [], ["自定义目录：扫描失败（详情见日志）"]


def _scan(config, progress=None) -> tuple[list[Game], list[str]]:
    raw_dirs = list(config.get("manual_game_dirs") or [])
    roots = [path for path in (base.to_path(raw) for raw in raw_dirs) if path is not None]
    if not roots:
        return [], ["自定义目录：未设置"]

    messages: list[str] = []
    games: list[Game] = []
    seen: set[str] = set()
    scanned = 0
    for root in roots:
        if not root.is_dir():
            message = f"自定义目录：{root} 不存在，已跳过"
            log.warning(message)
            messages.append(message)
            continue
        scanned += 1
        base.notify(progress, f"正在扫描自定义目录：{root.name or root}…")
        root_games = _scan_root(root)
        if not root_games:
            # 用户直接添加的就是游戏目录（目录本身或其 bin/x64 里有主 exe）时也识别出来
            direct = _direct_exes(root)
            exe_path = str(direct[0]) if direct else ""
            if not exe_path:
                exe_path = _known_subdir_exe(root, root.name)
            if exe_path:
                root_games = [_make_game(root, root, exe_path)]
        for game in root_games:
            key = base.path_key(game.install_dir)
            if not key or key in seen:
                continue
            seen.add(key)
            games.append(game)

    games.sort(key=lambda g: normalize(g.name))
    summary = f"自定义目录：{scanned} 个目录，找到 {len(games)} 个游戏"
    log.info(summary)
    messages.append(summary)
    return games, messages
