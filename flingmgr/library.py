"""GOG Galaxy 库内游戏（含未安装）+ 本机已安装状态合并。

Galaxy 2.0 的本地数据库 ``%ProgramData%\\GOG.com\\Galaxy\\storage\\galaxy-2.0.db``
记录了绑定到 Galaxy 的各平台库（Steam / Epic / GOG 等，未安装的也有）：

* ``LibraryReleases``：一行一个库内游戏，``releaseKey`` 形如 ``steam_555000`` /
  ``epic_xxx`` / ``gog_1207658924``，前缀即平台
* ``GamePieces``：``gamePieceTypeId = 1134`` 的行是标题（value 就是游戏名）
* ``ReleaseProperties.isDlc``：为真表示 DLC，需要过滤

没有 Galaxy（或数据库被锁/损坏）时优雅降级：只返回本机已安装的游戏，并在
状态栏说明原因。
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import tempfile
from pathlib import Path

from .logging_setup import get_logger
from .models import PLATFORM_ORDER, Game, normalize
from .scanners import all as all_scanner
from .scanners import base

log = get_logger(__name__)

GALAXY_DB_NAME = "galaxy-2.0.db"
GALAXY_STORAGE = ("GOG.com", "Galaxy", "storage")
# Galaxy 不同版本里“标题”这个 piece 类型的 id 不一样（v1 是 1134，当前版本是 1666），
# 所以按 GamePieceTypes.type='title' 动态查，查不到再用内置候选值。
TITLE_PIECE_TYPE_FALLBACKS = (1666, 1134)
_TITLE_JSON_KEYS = ("title", "name", "displayName", "localizedTitle")
_PLATFORM_LABEL_ZH = {"steam": "Steam", "epic": "Epic", "gog": "GOG"}


def _title_piece_types(connection: sqlite3.Connection, tables: dict[str, str]) -> list[int]:
    """返回所有可能的“标题” GamePieceType id。"""
    ids: list[int] = []
    types_table = tables.get("gamepiecetypes")
    if types_table:
        columns = _columns(connection, types_table)
        id_column = _pick_column(columns, "id", "gamePieceTypeId")
        name_column = _pick_column(columns, "type", "name")
        if id_column and name_column:
            try:
                query = f'SELECT "{id_column}", "{name_column}" FROM "{types_table}"'
                for row in connection.execute(query):
                    kind = str(row[1] or "").strip().lower()
                    if kind not in ("title", "storetitle", "gametitle"):
                        continue
                    try:
                        value = int(row[0])
                    except (TypeError, ValueError):
                        continue
                    if value not in ids:
                        ids.append(value)
            except sqlite3.Error:
                log.warning("读取 GamePieceTypes 失败，改用内置标题类型", exc_info=True)
    for value in TITLE_PIECE_TYPE_FALLBACKS:
        if value not in ids:
            ids.append(value)
    return ids


def _clean_piece_value(value: str) -> str:
    """GamePieces.value 可能是纯文本，也可能是 {"title": "..."} 这种 JSON。"""
    text = str(value or "").strip()
    if not text:
        return ""
    if text.startswith("{") or text.startswith("["):
        try:
            data = json.loads(text)
        except (TypeError, ValueError):
            return ""
        if isinstance(data, dict):
            for key in _TITLE_JSON_KEYS:
                candidate = data.get(key)
                if isinstance(candidate, str) and candidate.strip():
                    return candidate.strip()
        return ""
    return text


def _connected_platforms(connection: sqlite3.Connection, tables: dict[str, str]) -> list[str]:
    """Galaxy 里已连接的外部平台（steam / epic / xboxone ...）。"""
    table = tables.get("platformconnections")
    if not table:
        return []
    columns = _columns(connection, table)
    platform_column = _pick_column(columns, "platform", "name")
    state_column = _pick_column(columns, "connectionState", "state")
    if not platform_column or not state_column:
        return []
    out: list[str] = []
    try:
        query = f'SELECT "{platform_column}", "{state_column}" FROM "{table}"'
        for row in connection.execute(query):
            platform = str(row[0] or "").strip().lower()
            state = str(row[1] or "").strip().lower()
            if platform and state == "connected" and platform not in out:
                out.append(platform)
    except sqlite3.Error:
        log.debug("读取 PlatformConnections 失败", exc_info=True)
    return out
_PLATFORM_BY_PREFIX = {"steam": "steam", "epic": "epic", "gog": "gog"}


class GalaxyError(Exception):
    """Galaxy 数据库结构/读取错误（用中文消息给状态栏）。"""


# ---------------------------------------------------------------- 数据库定位
def _programdata_dirs() -> list[Path]:
    candidates: list[Path | None] = [
        base.to_path(os.environ.get("PROGRAMDATA")),
        base.to_path(os.environ.get("ALLUSERSPROFILE")),
        base.to_path(r"C:\ProgramData"),
    ]
    return [path for path in base.unique_paths(candidates) if path.is_dir()]


def _user_profile_dirs() -> list[Path]:
    """多用户目录：其他用户也可能装过 Galaxy（本机数据库在 ProgramData，
    但部分版本/便携安装会写到用户目录）。"""
    profiles: list[Path] = []
    for env in ("LOCALAPPDATA", "APPDATA"):
        path = base.to_path(os.environ.get(env))
        if path is not None:
            profiles.append(path)
    users_root = base.to_path(os.path.join(os.environ.get("SystemDrive", "C:"), "Users"))
    if users_root is not None and users_root.is_dir():
        try:
            for child in users_root.iterdir():
                if not child.is_dir():
                    continue
                profiles.append(child / "AppData" / "Local")
                profiles.append(child / "AppData" / "Roaming")
        except OSError:
            pass
    return profiles


def galaxy_db_candidates() -> list[Path]:
    """所有可能的 galaxy-2.0.db 路径（ProgramData 变体 + 多用户目录）。"""
    candidates: list[Path | None] = []
    for programdata in _programdata_dirs():
        candidates.append(programdata.joinpath(*GALAXY_STORAGE, GALAXY_DB_NAME))
    for profile in _user_profile_dirs():
        candidates.append(profile.joinpath(*GALAXY_STORAGE, GALAXY_DB_NAME))
    return base.unique_paths(candidates)


def find_galaxy_db() -> Path | None:
    for path in galaxy_db_candidates():
        try:
            if path.is_file():
                return path
        except OSError:
            continue
    return None


def galaxy_available() -> bool:
    """本机是否有可读取的 GOG Galaxy 数据库。"""
    return find_galaxy_db() is not None


# ---------------------------------------------------------------- 数据库读取
def _table_names(connection: sqlite3.Connection) -> dict[str, str]:
    names: dict[str, str] = {}
    for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'"):
        name = str(row[0] or "")
        if name:
            names[name.lower()] = name
    return names


def _columns(connection: sqlite3.Connection, table: str) -> dict[str, str]:
    columns: dict[str, str] = {}
    try:
        rows = connection.execute(f'PRAGMA table_info("{table}")').fetchall()
    except sqlite3.Error as exc:
        raise GalaxyError(f"无法读取 {table} 表结构：{exc}") from exc
    for row in rows:
        name = str(row[1] or "")
        if name:
            columns[name.lower()] = name
    return columns


def _pick_column(columns: dict[str, str], *names: str) -> str:
    for name in names:
        found = columns.get(name.lower())
        if found:
            return found
    return ""


def _read_rows(
    connection: sqlite3.Connection,
) -> tuple[list[str], dict[str, str], set[str], list[str]]:
    """读出 (库内 releaseKey 列表, releaseKey→标题, DLC releaseKey 集合)。"""
    tables = _table_names(connection)
    library_table = tables.get("libraryreleases")
    if not library_table:
        raise GalaxyError("数据库缺少 LibraryReleases 表")

    release_columns = _columns(connection, library_table)
    release_column = _pick_column(release_columns, "releaseKey", "gameReleaseKey")
    if not release_column:
        raise GalaxyError("LibraryReleases 表缺少 releaseKey 列")
    release_keys: list[str] = []
    try:
        for row in connection.execute(f'SELECT "{release_column}" FROM "{library_table}"'):
            key = str(row[0] or "").strip()
            if key:
                release_keys.append(key)
    except sqlite3.Error as exc:
        raise GalaxyError(f"读取 LibraryReleases 失败：{exc}") from exc

    pieces_table = tables.get("gamepieces")
    if not pieces_table:
        raise GalaxyError("数据库缺少 GamePieces 表（读不到游戏名）")
    piece_columns = _columns(connection, pieces_table)
    piece_key = _pick_column(piece_columns, "releaseKey", "gameReleaseKey")
    piece_type = _pick_column(piece_columns, "gamePieceTypeId", "gamePieceType")
    piece_value = _pick_column(piece_columns, "value", "text")
    if not piece_key or not piece_type or not piece_value:
        raise GalaxyError("GamePieces 表结构不完整")
    titles: dict[str, str] = {}
    title_types = _title_piece_types(connection, tables)
    try:
        placeholders = ",".join("?" for _ in title_types)
        query = (
            f'SELECT "{piece_key}", "{piece_value}" FROM "{pieces_table}" '
            f'WHERE "{piece_type}" IN ({placeholders})'
        )
        for row in connection.execute(query, tuple(title_types)):
            key = str(row[0] or "").strip()
            value = _clean_piece_value(str(row[1] or ""))
            if key and value and key not in titles:
                titles[key] = value
    except sqlite3.Error as exc:
        raise GalaxyError(f"读取 GamePieces 失败：{exc}") from exc
    log.info("GamePieces：标题类型 %s，解析到 %d 个游戏名", title_types, len(titles))

    dlc_keys: set[str] = set()
    properties_table = tables.get("releaseproperties")
    if properties_table:
        property_columns = _columns(connection, properties_table)
        property_key = _pick_column(property_columns, "releaseKey", "gameReleaseKey")
        is_dlc = _pick_column(property_columns, "isDlc", "is_dlc")
        if property_key and is_dlc:
            try:
                query = f'SELECT "{property_key}", "{is_dlc}" FROM "{properties_table}"'
                for row in connection.execute(query):
                    key = str(row[0] or "").strip()
                    flag = str(row[1] or "").strip().lower()
                    if key and flag in ("1", "true", "yes", "y"):
                        dlc_keys.add(key)
            except sqlite3.Error:
                log.warning("读取 ReleaseProperties 失败，忽略 DLC 过滤", exc_info=True)
        else:
            log.warning("ReleaseProperties 表缺少 releaseKey/isDlc 列，忽略 DLC 过滤")
    else:
        log.warning("数据库缺少 ReleaseProperties 表，忽略 DLC 过滤")

    connected = _connected_platforms(connection, tables)
    return release_keys, titles, dlc_keys, connected


def _query_galaxy(
    db_path: Path,
) -> tuple[list[str], dict[str, str], set[str], list[str]]:
    """读取 Galaxy 数据库；只读打开失败（Galaxy 正在写/WAL 锁）时复制一份再读。"""
    temp_dir: Path | None = None
    connection: sqlite3.Connection | None = None
    try:
        try:
            uri = db_path.as_uri() + "?mode=ro"
            connection = sqlite3.connect(uri, uri=True, timeout=3)
            connection.execute("SELECT 1").fetchone()
            return _read_rows(connection)
        except sqlite3.Error as exc:
            log.info("只读打开 Galaxy 数据库失败（%s），改为复制后读取", exc)
        finally:
            if connection is not None:
                try:
                    connection.close()
                except sqlite3.Error:
                    pass
                connection = None

        temp_dir = Path(tempfile.mkdtemp(prefix="fling-galaxy-"))
        target = temp_dir / GALAXY_DB_NAME
        shutil.copy2(db_path, target)
        for suffix in ("-wal", "-shm"):
            side = Path(str(db_path) + suffix)
            try:
                if side.is_file():
                    shutil.copy2(side, Path(str(target) + suffix))
            except OSError:
                continue
        connection = sqlite3.connect(target, timeout=3)
        return _read_rows(connection)
    except GalaxyError:
        raise
    except (sqlite3.Error, OSError) as exc:
        raise GalaxyError(str(exc)) from exc
    finally:
        if connection is not None:
            try:
                connection.close()
            except sqlite3.Error:
                pass
        if temp_dir is not None:
            shutil.rmtree(temp_dir, ignore_errors=True)


# ---------------------------------------------------------------- 组装游戏
def _galaxy_games(release_keys: list[str], titles: dict[str, str], dlc_keys: set[str]) -> list[Game]:
    games: list[Game] = []
    skipped_prefix: set[str] = set()
    skipped_dlc = 0
    skipped_title = 0
    seen: set[str] = set()
    for release_key in release_keys:
        if release_key in seen:
            continue
        seen.add(release_key)
        prefix, separator, app_id = release_key.partition("_")
        if not separator:
            skipped_prefix.add(release_key)
            continue
        platform = _PLATFORM_BY_PREFIX.get(prefix.lower())
        if platform is None:
            skipped_prefix.add(prefix.lower() or release_key)
            continue
        if release_key in dlc_keys:
            skipped_dlc += 1
            continue
        title = (titles.get(release_key) or "").strip()
        if not title:
            skipped_title += 1
            continue
        games.append(
            Game(
                name=title,
                platform=platform,
                app_id=app_id,
                installed=False,
                raw={"releaseKey": release_key, "source": "galaxy"},
            )
        )
    if skipped_prefix:
        log.info(
            "跳过 %d 个非 Steam/Epic/GOG 的库内条目（如 %s）",
            len(skipped_prefix),
            "、".join(sorted(skipped_prefix)[:5]),
        )
    log.info("GOG Galaxy 库内游戏：有效 %d 条，过滤 DLC %d 条，缺标题 %d 条", len(games), skipped_dlc, skipped_title)
    return games


def _merge_installed(library_games: list[Game], installed_games: list[Game]) -> int:
    """把本机已安装的信息合进库内列表（未在库里的已安装游戏也追加进来）。"""
    by_key: dict[tuple[str, str], Game] = {}
    by_name: dict[tuple[str, str], Game] = {}
    for game in library_games:
        by_key[(game.platform, game.app_id)] = game
        by_name[(game.platform, normalize(game.name))] = game

    installed_count = 0
    for installed in installed_games:
        target = by_key.get((installed.platform, installed.app_id))
        if target is None:
            target = by_name.get((installed.platform, normalize(installed.name)))
        if target is not None:
            target.installed = True
            target.install_dir = installed.install_dir
            target.exe_path = installed.exe_path
            target.size_bytes = installed.size_bytes
            if not target.app_id:
                target.app_id = installed.app_id
            if not target.name:
                target.name = installed.name
        else:
            library_games.append(installed)
            by_name[(installed.platform, normalize(installed.name))] = installed
            if installed.app_id:
                by_key[(installed.platform, installed.app_id)] = installed
        installed_count += 1
    return installed_count


def _dedupe(games: list[Game]) -> list[Game]:
    out: list[Game] = []
    seen: set[str] = set()
    for game in games:
        if game.platform not in PLATFORM_ORDER:
            continue
        key = game.key
        if not key or key in seen:
            continue
        seen.add(key)
        out.append(game)
    try:
        out.sort(key=lambda g: (PLATFORM_ORDER.index(g.platform), normalize(g.sort_name), normalize(g.name)))
    except ValueError:  # pragma: no cover - 平台值已过滤
        pass
    return out


# ---------------------------------------------------------------- 对外 API
def scan_library(config, progress=None) -> tuple[list[Game], list[str]]:
    """列出库内全部游戏（含未安装），并标注本机是否已安装。

    没有 GOG Galaxy 时优雅降级为“只列本机已安装的游戏”，状态栏说明原因。
    """
    try:
        return _scan_library(config, progress)
    except Exception:  # 兜底：库扫描不允许把异常抛给界面
        log.exception("库内游戏扫描失败")
        try:
            installed, _messages = all_scanner.scan_installed(config, progress)
        except Exception:
            installed = []
        return installed, ["库内游戏：扫描失败（详情见日志），仅列出本机已安装的游戏"]


def _scan_library(config, progress=None) -> tuple[list[Game], list[str]]:
    messages: list[str] = []
    games: list[Game] = []
    db_path = find_galaxy_db()

    if db_path is not None:
        base.notify(progress, "正在读取 GOG Galaxy 数据库…")
        try:
            release_keys, titles, dlc_keys, connected = _query_galaxy(db_path)
        except GalaxyError as exc:
            log.warning("GOG Galaxy 数据库读取失败：%s", exc)
            messages.append(f"GOG Galaxy：数据库读取失败（{exc}），仅列出本机已安装的游戏")
        except Exception as exc:  # 数据库损坏等未知情况也不应炸掉界面
            log.exception("GOG Galaxy 数据库读取异常")
            messages.append(f"GOG Galaxy：数据库读取异常（{exc}），仅列出本机已安装的游戏")
        else:
            games = _galaxy_games(release_keys, titles, dlc_keys)
            counts = {platform: 0 for platform in ("steam", "epic", "gog")}
            for game in games:
                counts[game.platform] = counts.get(game.platform, 0) + 1
            log.info("GOG Galaxy：读取到 %d 个库内游戏", len(games))
            linked = [_PLATFORM_LABEL_ZH[p] for p in connected if p in _PLATFORM_LABEL_ZH]
            detail = "GOG Galaxy：读取到 {} 个库内游戏（Steam {} / Epic {} / GOG {}）".format(
                len(games), counts["steam"], counts["epic"], counts["gog"]
            )
            if linked:
                detail += "；已连接：" + "、".join(linked)
            if not games:
                detail += "；库里是空的，请在 Galaxy 里登录并连接 Steam / Epic，等同步完再点一次"
            messages.append(detail)
    else:
        log.info("未检测到 GOG Galaxy 数据库（%s）", " / ".join(str(p) for p in galaxy_db_candidates()[:2]))
        messages.append("GOG Galaxy：未检测到 galaxy-2.0.db（安装并登录 Galaxy 后可列出未安装的游戏）")

    base.notify(progress, "正在核对本机已安装的游戏…")
    installed_games, installed_messages = all_scanner.scan_installed(config, progress)
    # 只保留各平台的明细提示，最后一行“扫描完成”的汇总由库内游戏口径重新给
    if installed_messages and str(installed_messages[-1]).startswith("扫描完成"):
        messages.extend(installed_messages[:-1])
    else:
        messages.extend(installed_messages)

    installed_count = _merge_installed(games, installed_games)
    games = _dedupe(games)
    summary = f"库内游戏：共 {len(games)} 个，其中已安装 {installed_count} 个"
    log.info(summary)
    messages.append(summary)
    return games, messages
