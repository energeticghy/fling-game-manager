"""GOG 已安装游戏扫描。

识别链路（按可靠性排序）：
1. 注册表 ``HKCU\\Software\\GOG.com\\Games\\<id>`` 的 ``path`` / ``exe`` / ``gameName``
2. 常见 ``<盘>:\\GOG Games`` 目录（Galaxy 默认安装位置）
3. 注册表卸载项兜底（Publisher / InstallLocation / UninstallString 里带 GOG 的）

Galaxy 的 ``galaxy-2.0.db``（含未安装的库内游戏）由 ``flingmgr.library`` 负责，
这里只处理“本机已安装”。
"""

from __future__ import annotations

import os
from pathlib import Path

from ..logging_setup import get_logger
from ..models import Game, normalize
from . import base

log = get_logger(__name__)

_GOG_GAMES_KEY = r"Software\GOG.com\Games"
_UNINSTALL_KEYS = (
    (base.HKLM, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
    (base.HKLM, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
    (base.HKCU, r"Software\Microsoft\Windows\CurrentVersion\Uninstall"),
)
_GOG_COMMON_DIR_NAMES = ("GOG Games", "GOGGames", "GOG")


def _size_from_values(values: dict[str, str]) -> int:
    for key in ("size", "installed_size", "disksize"):
        raw = values.get(key)
        if not raw:
            continue
        try:
            return int(float(raw))
        except (TypeError, ValueError):
            continue
    return 0


def _exe_from_values(install_dir: Path, values: dict[str, str]) -> str:
    raw = values.get("exe") or values.get("executable") or values.get("launchcommand") or ""
    raw = raw.strip().strip('"')
    if raw:
        candidate = base.to_path(raw)
        if candidate is not None:
            if not candidate.is_absolute():
                candidate = install_dir / candidate
            if candidate.is_file():
                return str(candidate)
    return ""


def _registry_games() -> list[Game]:
    games: list[Game] = []
    for subkey in base.reg_subkeys(base.HKCU, _GOG_GAMES_KEY):
        key_path = _GOG_GAMES_KEY + "\\" + subkey
        values = base.reg_values(base.HKCU, key_path)
        install_dir = base.to_path(values.get("path") or values.get("installpath") or "")
        if install_dir is None or not install_dir.is_dir():
            log.info("GOG 注册表条目的目录不存在，跳过：%s", key_path)
            continue
        name = (values.get("gamename") or values.get("name") or install_dir.name).strip()
        app_id = (values.get("gameid") or subkey).strip()
        exe_path = _exe_from_values(install_dir, values) or base.pick_main_exe(install_dir, name)
        games.append(
            Game(
                name=name or install_dir.name,
                platform="gog",
                app_id=app_id,
                install_dir=str(install_dir),
                exe_path=exe_path,
                size_bytes=_size_from_values(values),
                installed=True,
                raw={"registry": "HKCU\\" + key_path},
            )
        )
    return games


def _drive_roots() -> list[Path]:
    """本机所有盘符根目录（优先用 os.listdrives，避免访问空光驱）。"""
    roots: list[Path] = []
    try:
        drives = list(os.listdrives())  # Python 3.12+（仅 Windows）
    except (AttributeError, OSError):
        drives = []
    if not drives:
        drives = [f"{letter}:\\" for letter in "CDEFGH"]
    for drive in drives:
        path = base.to_path(drive)
        if path is None:
            continue
        try:
            if path.is_dir():
                roots.append(path)
        except OSError:
            continue
    return roots


def _common_dir_games() -> list[Game]:
    roots: list[Path] = []
    for drive in _drive_roots():
        for dirname in _GOG_COMMON_DIR_NAMES:
            candidate = drive / dirname
            if candidate.is_dir():
                roots.append(candidate)
    games: list[Game] = []
    for root in base.unique_paths(roots):
        try:
            children = sorted(root.iterdir(), key=lambda p: p.name.lower())
        except OSError:
            continue
        for child in children:
            try:
                if not child.is_dir():
                    continue
            except OSError:
                continue
            exe_path = base.pick_main_exe(child)
            if not exe_path:
                log.debug("GOG 常见目录里没有可执行文件，跳过：%s", child)
                continue
            games.append(
                Game(
                    name=child.name,
                    platform="gog",
                    app_id="",
                    install_dir=str(child),
                    exe_path=exe_path,
                    size_bytes=base.dir_size(child),
                    installed=True,
                    raw={"dir": str(child)},
                )
            )
    return games


def _is_galaxy_client(name: str, install_dir: Path) -> bool:
    """GOG Galaxy 客户端本身不是游戏（卸载项里会出现 “GOG GALAXY”）。"""
    normalized = normalize(name)
    if not normalized:
        return True
    if normalized == "gog galaxy" or normalized.startswith("gog galaxy "):
        return True
    if normalized in ("gog.com", "gog"):
        return True
    parts = [part.lower() for part in install_dir.parts]
    return "gog galaxy" in parts


def _uninstall_games() -> list[Game]:
    """注册表卸载项兜底：只认卸载信息里明确带 GOG 标记的。"""
    games: list[Game] = []
    for hive, key in _UNINSTALL_KEYS:
        if hive is None:
            continue
        for subkey in base.reg_subkeys(hive, key, limit=1024):
            full_key = key + "\\" + subkey
            values = base.reg_values(hive, full_key)
            display_name = (values.get("displayname") or "").strip()
            install_location = (
                values.get("installlocation") or values.get("installpath") or values.get("displayicon") or ""
            ).strip().strip('"')
            if not display_name or not install_location:
                continue
            marker = " ".join(
                [
                    values.get("publisher") or "",
                    install_location,
                    values.get("uninstallstring") or "",
                    values.get("displayicon") or "",
                ]
            ).lower()
            if "gog" not in marker:
                continue
            install_dir = base.to_path(install_location)
            if install_dir is None:
                continue
            if install_dir.suffix.lower() == ".exe":
                install_dir = install_dir.parent
            if not install_dir.is_dir():
                continue
            if _is_galaxy_client(display_name, install_dir):
                log.debug("过滤 GOG 客户端/非游戏卸载项：%s", display_name)
                continue
            exe_path = ""
            display_icon = values.get("displayicon") or ""
            icon_path = base.to_path(display_icon.split(",")[0])
            if icon_path is not None and icon_path.is_file() and icon_path.suffix.lower() == ".exe":
                exe_path = str(icon_path)
            if not exe_path:
                exe_path = base.pick_main_exe(install_dir, display_name)
            games.append(
                Game(
                    name=display_name,
                    platform="gog",
                    app_id=(values.get("goggameid") or "").strip(),
                    install_dir=str(install_dir),
                    exe_path=exe_path,
                    size_bytes=0,
                    installed=True,
                    raw={"uninstall": f"{'HKLM' if hive == base.HKLM else 'HKCU'}\\{full_key}"},
                )
            )
    return games


def scan(config, progress=None) -> tuple[list[Game], list[str]]:
    """扫描本机已安装的 GOG 游戏，返回 (游戏列表, 中文提示列表)。"""
    try:
        return _scan(config, progress)
    except Exception:  # 兜底：扫描层不允许把异常抛给界面
        log.exception("GOG 扫描失败")
        return [], ["GOG：扫描失败（详情见日志）"]


def _scan(config, progress=None) -> tuple[list[Game], list[str]]:
    numbered: list[Game] = []
    try:
        numbered.extend(_registry_games())
    except Exception:  # 注册表读失败也不应中断扫描
        log.exception("读取 GOG 注册表失败")

    games = list(numbered)
    seen = {base.path_key(game.install_dir) for game in games}

    try:
        for game in _common_dir_games():
            key = base.path_key(game.install_dir)
            if key and key in seen:
                continue
            seen.add(key)
            games.append(game)
    except Exception:
        log.exception("扫描 GOG 常见目录失败")

    try:
        for game in _uninstall_games():
            key = base.path_key(game.install_dir)
            if key and key in seen:
                continue
            seen.add(key)
            games.append(game)
    except Exception:
        log.exception("扫描 GOG 卸载项失败")

    games.sort(key=lambda g: normalize(g.name))
    if not games:
        message = "GOG：未检测到 GOG 游戏"
    else:
        message = f"GOG：找到 {len(games)} 个游戏"
    log.info(message)
    return games, [message]
