"""Steam 已安装游戏扫描。

识别链路：
1. 注册表找 Steam 安装目录（HKCU ``SteamPath`` / HKLM ``InstallPath`` 兜底）
2. ``steamapps/libraryfolders.vdf``（新旧两种格式都支持）找出全部库目录
3. 每个库的 ``steamapps/appmanifest_*.acf`` 解析游戏名、appid、安装目录、大小
4. 额外补上设置里手工添加的 Steam 库（``config.extra_steam_libraries``，
   填库根目录或 ``...\\steamapps`` 都能识别）
5. 过滤 Steamworks Common Redistributables / Proton / Steam Linux Runtime / SteamVR
   之类的运行库/工具，并尽量定位游戏主 exe
"""

from __future__ import annotations

from pathlib import Path

from ..logging_setup import get_logger
from ..models import Game, normalize
from . import base

log = get_logger(__name__)

# 这些 appid 是 Steam 自带工具/运行库，不是游戏
_NON_GAME_APPIDS = {"228980"}

# 游戏名归一化后包含这些片段就当作运行库/工具过滤掉
_NON_GAME_NAME_PARTS = (
    "steamworks common redistributables",
    "steamworks shared",
    "steamworks sdk",
    "steam controller configs",
    "steam linux runtime",
    "steamvr",
    "proton",
    "steam audio",
)

_VDF_RELATIVE = (
    ("steamapps", "libraryfolders.vdf"),
    ("config", "libraryfolders.vdf"),
)


def find_steam_path() -> Path | None:
    """从注册表找 Steam 安装目录；找不到返回 None。"""
    raw_candidates = [
        base.reg_value(base.HKCU, r"Software\Valve\Steam", "SteamPath"),
        base.reg_value(base.HKLM, r"SOFTWARE\WOW6432Node\Valve\Steam", "InstallPath"),
        base.reg_value(base.HKLM, r"SOFTWARE\Valve\Steam", "InstallPath"),
        base.reg_value(base.HKCU, r"Software\Valve\Steam", "SteamExe"),
    ]
    fallbacks: list[Path] = []
    for raw in raw_candidates:
        path = base.to_path(raw)
        if path is None:
            continue
        if path.suffix.lower() == ".exe":
            path = path.parent
        if path not in fallbacks:
            fallbacks.append(path)
    # 有 steamapps 的优先
    for path in fallbacks:
        if (path / "steamapps").is_dir():
            return path
    for path in fallbacks:
        if path.is_dir():
            return path
    return None


def _vdf_library_paths(text: str) -> list[Path]:
    """从 libraryfolders.vdf 文本里取出库目录（兼容新旧格式）。"""
    data = base.parse_vdf(text)
    root = base.vdf_get(data, "libraryfolders")
    if not isinstance(root, dict):
        return []
    paths: list[Path] = []
    for key, value in root.items():
        if not str(key).isdigit():
            continue
        # 新格式： "0" { "path" "C:\\..." ... }；旧格式： "1" "D:\\SteamLibrary"
        raw = base.vdf_get(value, "path") if isinstance(value, dict) else value
        if not isinstance(raw, str) or not raw.strip():
            continue
        path = base.to_path(raw)
        if path is not None:
            paths.append(path)
    return paths


def _library_root(path: Path) -> Path:
    """把“库根目录”或“库的 steamapps 目录”统一成库根目录。"""
    if path.name.lower() == "steamapps":
        return path.parent
    return path


def _candidate_libraries(steam_path: Path, config) -> list[Path]:
    paths: list[Path] = []
    for relative in _VDF_RELATIVE:
        vdf_path = steam_path.joinpath(*relative)
        if not vdf_path.is_file():
            continue
        paths.extend(_vdf_library_paths(base.read_text(vdf_path)))
    if not paths:
        log.info("没有找到可用的 libraryfolders.vdf，只扫描 Steam 主目录")
    paths.append(steam_path)
    for raw in list(config.get("extra_steam_libraries") or []):
        extra = base.to_path(raw)
        if extra is not None:
            paths.append(extra)
    libraries = [_library_root(path) for path in base.unique_paths(paths)]
    libraries = base.unique_paths(libraries)
    return [library for library in libraries if (library / "steamapps").is_dir()]


def _state_value(state: dict, key: str, default: str = "") -> str:
    value = base.vdf_get(state, key)
    if value is None or isinstance(value, dict):
        return default
    return str(value).strip()


def _is_non_game(name: str, install_dir_name: str, app_id: str) -> bool:
    if app_id in _NON_GAME_APPIDS:
        return True
    normalized = normalize(name)
    if any(part in normalized for part in _NON_GAME_NAME_PARTS):
        return True
    folder = normalize(install_dir_name)
    return any(part in folder for part in _NON_GAME_NAME_PARTS)


def _game_from_manifest(acf: Path, library: Path) -> Game | None:
    """解析一个 appmanifest_*.acf；不合格返回 None。"""
    data = base.parse_vdf(base.read_text(acf))
    state = base.vdf_get(data, "AppState")
    if not isinstance(state, dict):
        log.warning("Steam 清单解析失败：%s", acf)
        return None

    app_id = _state_value(state, "appid")
    name = _state_value(state, "name")
    install_dir_name = _state_value(state, "installdir")
    if not app_id or not install_dir_name:
        log.warning("Steam 清单缺少 appid/installdir：%s", acf)
        return None
    if not name:
        name = install_dir_name
    if _is_non_game(name, install_dir_name, app_id):
        log.debug("过滤非游戏 Steam 清单：%s（%s）", name, app_id)
        return None

    install_dir = library / "steamapps" / "common" / install_dir_name
    if not install_dir.is_dir():
        log.info("Steam 清单指向的游戏目录不存在，跳过：%s", install_dir)
        return None

    try:
        size_bytes = int(_state_value(state, "SizeOnDisk", "0") or 0)
    except ValueError:
        size_bytes = 0

    exe_path = base.pick_main_exe(install_dir, name)
    return Game(
        name=name,
        platform="steam",
        app_id=app_id,
        install_dir=str(install_dir),
        exe_path=exe_path,
        size_bytes=size_bytes,
        installed=True,
        raw={"acf": str(acf)},
    )


def scan(config, progress=None) -> tuple[list[Game], list[str]]:
    """扫描本机已安装的 Steam 游戏，返回 (游戏列表, 中文提示列表)。"""
    try:
        return _scan(config, progress)
    except Exception:  # 兜底：扫描层不允许把异常抛给界面
        log.exception("Steam 扫描失败")
        return [], ["Steam：扫描失败（详情见日志）"]


def _scan(config, progress=None) -> tuple[list[Game], list[str]]:
    steam_path = find_steam_path()
    if steam_path is None:
        log.info("未检测到 Steam 安装")
        return [], ["Steam：未检测到 Steam 安装"]

    libraries = _candidate_libraries(steam_path, config)
    if not libraries:
        log.info("Steam 安装目录存在，但没有可用的游戏库：%s", steam_path)
        return [], ["Steam：未检测到 Steam 游戏库"]

    games: list[Game] = []
    seen: set[str] = set()
    for library in libraries:
        steamapps = library / "steamapps"
        try:
            manifests = sorted(steamapps.glob("appmanifest_*.acf"))
        except OSError:
            continue
        for acf in manifests:
            try:
                game = _game_from_manifest(acf, library)
            except Exception:  # 单条损坏不应中断整次扫描
                log.exception("解析 Steam 清单失败：%s", acf)
                continue
            if game is None:
                continue
            key = base.path_key(game.install_dir) or game.app_id
            if key in seen:
                continue
            seen.add(key)
            games.append(game)

    games.sort(key=lambda g: normalize(g.name))
    message = f"Steam：{len(libraries)} 个库，找到 {len(games)} 个游戏"
    log.info(message)
    return games, [message]
