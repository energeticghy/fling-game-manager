"""聚合扫描：按设置只扫开启的平台，去重、排序、汇总状态栏文案。"""

from __future__ import annotations

from typing import Callable

from ..logging_setup import get_logger
from ..models import PLATFORM_ORDER, Game, compact, normalize
from . import base, epic, gog, manual, steam

log = get_logger(__name__)

# (平台值, 中文名, 扫描函数, 配置开关名)
_PLATFORMS = (
    ("steam", "Steam", steam.scan, "scan_steam"),
    ("epic", "Epic", epic.scan, "scan_epic"),
    ("gog", "GOG", gog.scan, "scan_gog"),
)

_ALLOWED_PLATFORMS = frozenset(PLATFORM_ORDER)


def _dedupe(games: list[Game]) -> list[Game]:
    """同名同平台只留一条；同一安装目录也只留一条。"""
    out: list[Game] = []
    seen_name: set[tuple[str, str]] = set()
    seen_dir: set[str] = set()
    for game in games:
        if game.platform not in _ALLOWED_PLATFORMS:
            log.warning("忽略未知平台 %s 的游戏：%s", game.platform, game.name)
            continue
        name_key = (game.platform, compact(game.name))
        dir_key = base.path_key(game.install_dir) if game.install_dir else ""
        if name_key in seen_name:
            log.debug("去重（同名同平台）：%s", game.name)
            continue
        if dir_key and dir_key in seen_dir:
            log.debug("去重（同安装目录）：%s", game.install_dir)
            continue
        seen_name.add(name_key)
        if dir_key:
            seen_dir.add(dir_key)
        out.append(game)
    return out


def _sort_key(game: Game):
    try:
        platform_index = PLATFORM_ORDER.index(game.platform)
    except ValueError:
        platform_index = len(PLATFORM_ORDER)
    return (platform_index, normalize(game.sort_name), normalize(game.name))


def _scan_platform(
    label: str,
    scan_func,
    config,
    progress: Callable[[str], None] | None,
    progress_text: str = "",
):
    """调用单个平台扫描器：异常降级成中文提示，绝不让整次扫描失败。"""
    base_message = progress_text or f"正在扫描 {label} 游戏库…"
    if progress is not None:
        try:
            progress(base_message)
        except Exception:  # pragma: no cover - UI 回调异常
            log.debug("进度回调失败：%s", base_message, exc_info=True)
    try:
        games, messages = scan_func(config, progress)
    except Exception:
        log.exception("%s 扫描失败", label)
        return [], [f"{label}：扫描失败，已跳过（详情见日志）"]
    if not isinstance(games, list):
        games = []
    if not isinstance(messages, list):
        messages = []
    return games, messages


def scan_installed(config, progress=None) -> tuple[list[Game], list[str]]:
    """扫描本机已安装的游戏。

    只扫 ``config.scan_steam`` / ``config.scan_epic`` / ``config.scan_gog`` 开启的平台；
    配置了 ``manual_game_dirs`` 时顺带扫描自定义目录。返回去重、按平台+名称排序
    的游戏列表，以及给状态栏的中文单行提示列表。
    """
    if config is None:  # 允许不传配置（命令行/自检脚本）
        from ..config import Config

        config = Config()

    games: list[Game] = []
    messages: list[str] = []

    for platform, label, scan_func, enabled_key in _PLATFORMS:
        if not bool(config.get(enabled_key, True)):
            log.info("%s 扫描已在设置中关闭", label)
            continue
        found, platform_messages = _scan_platform(label, scan_func, config, progress)
        games.extend(found)
        messages.extend(platform_messages)

    if list(config.get("manual_game_dirs") or []):
        found, manual_messages = _scan_platform(
            "自定义目录", manual.scan, config, progress, "正在扫描自定义目录…"
        )
        games.extend(found)
        messages.extend(manual_messages)

    games = _dedupe(games)
    games.sort(key=_sort_key)

    summary = f"扫描完成，共找到 {len(games)} 个游戏"
    log.info(summary)
    messages.append(summary)
    return games, messages
