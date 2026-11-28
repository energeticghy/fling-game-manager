"""Epic 已安装游戏扫描。

数据来源：
* ``%PROGRAMDATA%\\Epic\\UnrealEngineLauncher\\LauncherInstalled.dat``（JSON）
* ``%PROGRAMDATA%\\Epic\\EpicGamesLauncher\\Data\\Manifests\\*.item``（JSON，
  能给出可显示名 DisplayName 与启动 exe LaunchExecutable）

跳过 Unreal Engine（UE_5.x）、Epic 启动器自身、空 InstallLocation、目录不存在、
以及明显不是游戏的条目。读不到时记日志并返回中文提示，绝不抛异常。
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from ..logging_setup import get_logger
from ..models import Game, normalize
from . import base

log = get_logger(__name__)

_NON_GAME_APP_NAMES = {
    "epicgameslauncher",
    "unrealenginelauncher",
    "epiconlineservices",
    "epicgameslauncherwin64",
    "launcher",
}
_NON_GAME_DISPLAY_PREFIXES = (
    "unreal engine",
    "epic games launcher",
    "epic online services",
    "epic games store",
)


def _programdata_dirs() -> list[Path]:
    """ProgramData 目录的候选（兼容环境变量被改写 / 大小写差异）。"""
    candidates: list[Path | None] = [
        base.to_path(os.environ.get("PROGRAMDATA")),
        base.to_path(os.environ.get("ALLUSERSPROFILE")),
        base.to_path(r"C:\ProgramData"),
    ]
    return [path for path in base.unique_paths(candidates) if path.is_dir()]


def _launcher_dat_paths(programdata: Path) -> list[Path]:
    return [programdata / "Epic" / "UnrealEngineLauncher" / "LauncherInstalled.dat"]


def _manifest_dirs(programdata: Path) -> list[Path]:
    return [
        programdata / "Epic" / "EpicGamesLauncher" / "Data" / "Manifests",
        programdata / "Epic" / "UnrealEngineLauncher" / "Manifests",
    ]


def _load_json(path: Path) -> dict:
    text = base.read_text(path)
    if not text.strip():
        return {}
    try:
        data = json.loads(text)
    except (json.JSONDecodeError, TypeError):
        log.warning("Epic JSON 解析失败：%s", path)
        return {}
    return data if isinstance(data, dict) else {}


def _json_value(data: dict, *names: str) -> str:
    """大小写不敏感地取 JSON 字段。"""
    for name in names:
        if name in data and data[name] is not None:
            return str(data[name]).strip()
    lowered = {str(key).lower(): value for key, value in data.items()}
    for name in names:
        value = lowered.get(name.lower())
        if value is not None:
            return str(value).strip()
    return ""


def _is_non_game(app_name: str, display_name: str) -> bool:
    app = (app_name or "").strip().lower()
    if not app and not display_name:
        return True
    if app in _NON_GAME_APP_NAMES:
        return True
    if app.startswith("ue_") or app.startswith("unrealengine") or "unrealengine" in app:
        return True
    normalized = normalize(display_name)
    if not normalized:
        return False
    if normalized in ("unreal engine",):
        return True
    return any(normalized.startswith(prefix) for prefix in _NON_GAME_DISPLAY_PREFIXES)


def _looks_like_guid(text: str) -> bool:
    stripped = (text or "").strip()
    if len(stripped) == 32 and all(ch in "0123456789abcdefABCDEF" for ch in stripped):
        return True
    return len(stripped) >= 8 and stripped.count("-") == 4 and all(
        ch in "0123456789abcdefABCDEF-" for ch in stripped.lower()
    )


def _game_from_entry(
    app_name: str,
    display_name: str,
    install_location: str,
    launch_executable: str,
    install_size: str,
    raw: dict,
) -> Game | None:
    install_dir = base.to_path(install_location)
    if install_dir is None:
        return None
    if not install_dir.is_dir():
        log.info("Epic 条目目录不存在，跳过：%s", install_dir)
        return None
    if _is_non_game(app_name, display_name):
        log.debug("过滤非游戏 Epic 条目：%s / %s", app_name, display_name)
        return None

    name = display_name.strip()
    if not name or _looks_like_guid(name):
        name = install_dir.name
    if not name:
        return None

    exe_path = ""
    launcher_exe = (launch_executable or "").strip().replace("/", "\\")
    if launcher_exe:
        candidate = install_dir / launcher_exe
        if candidate.is_file():
            exe_path = str(candidate)
    if not exe_path:
        exe_path = base.pick_main_exe(install_dir, name)

    try:
        size_bytes = int(float(install_size)) if install_size else 0
    except (TypeError, ValueError):
        size_bytes = 0

    return Game(
        name=name,
        platform="epic",
        app_id=app_name or "",
        install_dir=str(install_dir),
        exe_path=exe_path,
        size_bytes=size_bytes,
        installed=True,
        raw=raw,
    )


def _manifest_games(manifest_dir: Path) -> list[Game]:
    games: list[Game] = []
    try:
        items = sorted(manifest_dir.glob("*.item"))
    except OSError:
        return games
    for item in items:
        data = _load_json(item)
        if not data:
            continue
        game = _game_from_entry(
            app_name=_json_value(data, "AppName", "AppNameString"),
            display_name=_json_value(data, "DisplayName"),
            install_location=_json_value(data, "InstallLocation"),
            launch_executable=_json_value(data, "LaunchExecutable"),
            install_size=_json_value(data, "InstallSize", "ExpectedInstallSize"),
            raw={"manifest": str(item)},
        )
        if game is not None:
            games.append(game)
    return games


def _launcher_games(launcher_dat: Path) -> list[Game]:
    data = _load_json(launcher_dat)
    installs = data.get("InstallationList")
    if not isinstance(installs, list):
        log.warning("LauncherInstalled.dat 结构异常：%s", launcher_dat)
        return []
    games: list[Game] = []
    for entry in installs:
        if not isinstance(entry, dict):
            continue
        game = _game_from_entry(
            app_name=_json_value(entry, "AppName"),
            display_name="",
            install_location=_json_value(entry, "InstallLocation"),
            launch_executable="",
            install_size="",
            raw={"launcher": str(launcher_dat)},
        )
        if game is not None:
            games.append(game)
    return games


def scan(config, progress=None) -> tuple[list[Game], list[str]]:
    """扫描本机已安装的 Epic 游戏，返回 (游戏列表, 中文提示列表)。"""
    try:
        return _scan(config, progress)
    except Exception:  # 兜底：扫描层不允许把异常抛给界面
        log.exception("Epic 扫描失败")
        return [], ["Epic：扫描失败（详情见日志）"]


def _scan(config, progress=None) -> tuple[list[Game], list[str]]:
    programdata_dirs = _programdata_dirs()
    if not programdata_dirs:
        log.info("没有找到 ProgramData 目录，跳过 Epic 扫描")
        return [], ["Epic：未找到 ProgramData 目录，跳过扫描"]

    launcher_files: list[Path] = []
    manifest_dirs: list[Path] = []
    for programdata in programdata_dirs:
        launcher_files.extend(path for path in _launcher_dat_paths(programdata) if path.is_file())
        manifest_dirs.extend(path for path in _manifest_dirs(programdata) if path.is_dir())

    if not launcher_files and not manifest_dirs:
        log.info("未检测到 Epic 安装记录（LauncherInstalled.dat / Manifests 均不存在）")
        return [], ["Epic：未检测到 Epic 平台数据（LauncherInstalled.dat / Manifests 均不存在）"]

    games: list[Game] = []
    for manifest_dir in base.unique_paths(manifest_dirs):
        games.extend(_manifest_games(manifest_dir))
    for launcher_dat in base.unique_paths(launcher_files):
        games.extend(_launcher_games(launcher_dat))

    # 去重：同一安装目录只留一条（Manifests 的信息更全，先到先留）
    unique: list[Game] = []
    seen: set[str] = set()
    for game in games:
        key = base.path_key(game.install_dir) or normalize(game.name)
        if not key or key in seen:
            continue
        seen.add(key)
        unique.append(game)

    unique.sort(key=lambda g: normalize(g.name))
    message = f"Epic：找到 {len(unique)} 个游戏"
    log.info(message)
    return unique, [message]
