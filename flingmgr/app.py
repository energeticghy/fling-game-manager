"""控制器：把扫描器、两个修改器来源、匹配、下载、界面状态串起来（不依赖 tkinter）。"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable

from . import cache, paths
from .config import AliasStore, Config, TrainerRegistry, TranslationStore
from .localization import Localizer
from .matcher import MatchIndex, MatchResult, build_index, find_best, find_best_indexed, match_game, search_entries
from .models import (
    Game,
    TrainerEntry,
    TrainerStatus,
    compact,
    dedupe_entries,
    make_trainer_key,
    normalize,
    parse_version,
    source_label,
)
from .trainers import TrainerManager

log = logging.getLogger(__name__)

STATE_META: dict[str, dict[str, str]] = {
    "unmatched": {"label": "无修改器", "icon": "cross_red"},
    "available": {"label": "可下载", "icon": "dot_blue"},
    "installed": {"label": "已安装", "icon": "dot_green"},
    "latest": {"label": "已是最新", "icon": "dot_green"},
    "update": {"label": "有新版本", "icon": "dot_orange"},
    "error": {"label": "检查失败", "icon": "warning"},
}

ACTION_META: dict[str, dict[str, str]] = {
    "launch": {"text": "一键启动", "kind": "launch"},
    "update": {"text": "一键更新", "kind": "update"},
    "download": {"text": "下载", "kind": "download"},
}

ProgressCb = Callable[[str], None]


def _ensure_scanners():
    from .scanners import all as scanners_all

    return scanners_all


class App:
    def __init__(self, config: Config | None = None, registry: TrainerRegistry | None = None):
        paths.ensure_dirs()
        self.config = config or Config.load()
        self.registry = registry or TrainerRegistry()
        self.aliases = AliasStore()
        self.translations = TranslationStore()
        self.localizer = Localizer(self.translations, bool(self.config.get("machine_translate")))
        self.trainers = TrainerManager(self.config, self.registry)

        self.installed_games: list[Game] = []
        self.library_games: list[Game] = []
        self.catalogs: dict[str, list[TrainerEntry]] = {"fling": [], "xiaoxing": []}
        self.messages: list[str] = []
        self.library_message: str = ""
        self.last_scan_at: str = ""
        # v2.1：启动同步的结果（新增/更新/移除的修改器、新发现的本机游戏）
        self.catalog_sync: dict = {}
        self.new_games: list[Game] = []

        self.rows_installed: list[TrainerStatus] = []
        self.rows_library: list[TrainerStatus] = []
        self.catalog_rows: list[TrainerEntry] = []

        self._entry_by_key: dict[str, TrainerEntry] = {}
        self._match_index: MatchIndex | None = None
        self._match_cache: dict[str, MatchResult] = {}
        self._status_by_game: dict[str, TrainerStatus] = {}
        self._steam_names: dict[str, str] | None = None
        self._load_local_library()

    # =================================================================
    # 数据加载
    # =================================================================
    def _load_local_library(self) -> None:
        data = cache.load_json(paths.library_path(), {}) or {}
        games: list[Game] = []
        for item in data.get("games") or []:
            try:
                game = Game.from_dict(item)
            except Exception:
                continue
            # v2.0 只保留 Steam / Epic / GOG / 自定义
            if game.platform not in ("steam", "epic", "gog", "manual"):
                continue
            games.append(game)
        if games:
            self.localizer.fill_games(games)
            self._fill_steam_chinese(games)
            self.installed_games = games
            # 没有 GOG Galaxy 时，「所有游戏」页至少显示本机已安装的游戏
            self.library_games = list(games)
            log.info("从 library.json 载入 %d 个游戏", len(games))

    # ---- Steam 官方中文名（读 Steam 本地 appinfo.vdf，离线、瞬间完成）----
    def steam_zh_names(self) -> dict[str, str]:
        if self._steam_names is None:
            try:
                from .steam_appinfo import localized_names

                self._steam_names = localized_names(self.config)
            except Exception:
                log.warning("读取 Steam 官方中文名失败", exc_info=True)
                self._steam_names = {}
        return self._steam_names

    def _fill_steam_chinese(self, games) -> int:
        """用 Steam 客户端本地缓存里的官方中文名补 title_zh（只补缺失的）。"""
        pending = [
            game
            for game in games
            if game.platform == "steam" and game.app_id and not (game.title_zh or "").strip()
        ]
        if not pending:
            return 0
        names = self.steam_zh_names()
        if not names:
            return 0
        from .localization import has_cjk

        filled = 0
        for game in pending:
            zh = str(names.get(str(game.app_id)) or "").strip()
            if not zh or not has_cjk(zh):
                continue
            if normalize(zh) == normalize(game.name):
                continue
            game.title_zh = zh
            filled += 1
        if filled:
            log.info("Steam 官方中文名补全：%d/%d 个游戏", filled, len(pending))
        return filled

    def save_library(self) -> None:
        payload = {
            "version": 2,
            "games": [g.to_dict() for g in self.installed_games],
        }
        cache.save_json(paths.library_path(), payload)

    def scan_installed(self, progress: ProgressCb | None = None) -> list[Game]:
        previous_keys = {g.key for g in self.installed_games}
        had_previous = bool(self.installed_games)
        try:
            scanners = _ensure_scanners()
        except Exception as exc:
            log.warning("扫描模块不可用：%s", exc)
            self.messages = [f"扫描模块不可用：{exc}"]
            return self.installed_games
        games, messages = scanners.scan_installed(self.config, progress=progress)
        self.localizer.fill_games(games)
        self._fill_steam_chinese(games)
        # 第一次扫描（没有旧数据）不算“新发现”；之后每发现一个不在旧列表里的游戏就是新装的
        self.new_games = (
            [g for g in games if g.installed and g.key not in previous_keys] if had_previous else []
        )
        if self.new_games:
            log.info(
                "发现新安装的游戏 %d 个：%s",
                len(self.new_games),
                "、".join(g.display_name for g in self.new_games[:5]),
            )
        self.installed_games = games
        self.messages = list(messages)
        self.save_library()
        self.last_scan_at = __import__("time").strftime("%H:%M:%S")
        self.rebuild_rows()
        return games

    def scan_library(self, progress: ProgressCb | None = None) -> list[Game]:
        try:
            from . import library as library_mod

            games, messages = library_mod.scan_library(self.config, progress=progress)
        except Exception as exc:
            log.warning("库扫描不可用：%s", exc)
            games, messages = [], [f"库扫描不可用：{exc}"]
        if not games:
            # 没有 GOG Galaxy 之类的库数据时，退化为已安装列表
            games = list(self.installed_games)
            if not messages:
                messages = ["没有读到库数据，先显示本机已安装的游戏"]
        self.localizer.fill_games(games)
        self._fill_steam_chinese(games)
        self.library_games = games
        self.library_message = "；".join(messages)
        self.rebuild_rows()
        return games

    # =================================================================
    # 修改器目录
    # =================================================================
    def enabled_sources(self) -> list[str]:
        return [s for s in ("fling", "xiaoxing") if self.config.source_enabled(s)]

    def load_catalog(
        self,
        refresh: bool = False,
        progress: ProgressCb | None = None,
    ) -> list[TrainerEntry]:
        previous = {e.key: e for e in self.catalog_rows}
        previous_total = len(previous)
        entries: list[TrainerEntry] = []
        messages: list[str] = []
        for source in self.enabled_sources():
            label = source_label(source)
            if progress:
                progress(f"正在载入{label}修改器目录…")
            try:
                items = self.trainers.catalog(source, refresh=refresh, status=progress)
            except Exception as exc:
                log.warning("载入%s目录失败：%s", label, exc)
                items = []
                messages.append(f"{label}目录载入失败：{exc}")
            self.catalogs[source] = items
            entries.extend(items)
            if items:
                messages.append(f"{label}：{len(items)} 个修改器")
        self.messages = messages or self.messages
        self.localizer.fill_entries(entries)
        self.catalog_rows = dedupe_entries(entries)
        self._entry_by_key = {e.key: e for e in self.catalog_rows}
        self._match_index = build_index(self.catalog_rows)
        self._match_cache.clear()
        self._status_by_game.clear()
        # v2.1：和上一次目录比较，给启动同步报告“新增/更新了多少修改器”
        first_run = previous_total == 0
        added = [e for e in self.catalog_rows if e.key not in previous]
        updated = [
            e
            for e in self.catalog_rows
            if e.key in previous
            and (
                e.file_date != previous[e.key].file_date
                or e.version != previous[e.key].version
                or e.title != previous[e.key].title
            )
        ]
        removed = [key for key in previous if key not in self._entry_by_key]
        self.catalog_sync = {
            "first_run": first_run,
            "added": 0 if first_run else len(added),
            "updated": 0 if first_run else len(updated),
            "removed": 0 if first_run else len(removed),
            "total": len(self.catalog_rows),
            "new_items": [e.display_title for e in added][:8],
            "updated_items": [e.display_title for e in updated][:8],
            "per_source": {src: len(self.catalogs.get(src) or []) for src in ("fling", "xiaoxing")},
            "refreshed": bool(refresh),
        }
        if not first_run and (self.catalog_sync["added"] or self.catalog_sync["updated"]):
            log.info(
                "目录同步：新增 %d 个、更新 %d 个修改器（共 %d 条）",
                self.catalog_sync["added"],
                self.catalog_sync["updated"],
                len(self.catalog_rows),
            )
        self.rebuild_rows()
        return self.catalog_rows

    def check_all_installed_updates(self, progress: ProgressCb | None = None) -> dict[str, int]:
        """逐个检查已下载修改器在站点上有没有新版本（启动同步用）。"""
        entries = [e for e in self.entries() if self.registry.get(e.key)]
        results = {"total": len(entries), "update": 0, "latest": 0, "error": 0}
        for index, entry in enumerate(entries, start=1):
            if progress:
                progress(f"检查修改器更新 {index}/{len(entries)}：{entry.display_title}")
            try:
                result = self.check_update(entry)
            except Exception as exc:
                log.warning("检查修改器更新失败 %s: %s", entry.key, exc)
                results["error"] += 1
                continue
            state = result.get("state")
            if state == "update":
                results["update"] += 1
            elif state == "latest":
                results["latest"] += 1
            else:
                results["error"] += 1
        return results

    def entries(self) -> list[TrainerEntry]:
        return self.catalog_rows

    def find_entry(self, key: str) -> TrainerEntry | None:
        return self._entry_by_key.get(key)

    # =================================================================
    # 匹配 & 状态
    # =================================================================
    def match(self, game: Game) -> MatchResult:
        if game.key in self._match_cache:
            return self._match_cache[game.key]
        bound = self.aliases.get(game.key)
        if bound and bound in self._entry_by_key:
            result = MatchResult(entry=self._entry_by_key[bound], score=1.0, reason="bound")
        elif self._match_index is not None:
            result = find_best_indexed(game.names(), self._match_index)
        else:
            result = match_game(game, self.catalog_rows)
        self._match_cache[game.key] = result
        return result

    def status_for(self, game: Game) -> TrainerStatus:
        cached = self._status_by_game.get(game.key)
        if cached is not None:
            return cached
        result = self.match(game)
        entry = result.entry
        info = self.registry.get(entry.key) if entry else None
        state = "unmatched"
        note = ""
        if entry is None:
            state = "unmatched"
            note = "站点上没有匹配的修改器，可手动绑定"
        elif info:
            latest_date = str(info.get("latest_date") or "")
            latest_version = str(info.get("latest_version") or "")
            current_date = str(info.get("file_date") or "")
            current_version = str(info.get("version") or "")
            # 版本号做规范化比较（v1.0.Plus.36.Trainer == 1.0）
            new_v = parse_version(latest_version) or latest_version
            cur_v = parse_version(current_version) or current_version
            if (latest_date and latest_date != current_date) or (new_v and new_v != cur_v):
                state = "update"
                note = f"站点最新 {latest_version or latest_date}，本地 {current_version or current_date}"
            elif latest_date or latest_version:
                state = "latest"
                note = f"最新版本 {current_version or latest_version}"
            else:
                state = "installed"
                note = f"已下载 {current_version}".strip()
        else:
            state = "available"
            note = entry.version or entry.file_date or ""
        status = TrainerStatus(
            game=game,
            entry=entry,
            installed=info,
            state=state,
            note=note,
            bound=bool(self.aliases.get(game.key)),
            extra_entries=[e for _, e in result.candidates[1:]],
        )
        self._status_by_game[game.key] = status
        return status

    def action_for(self, status: TrainerStatus) -> dict[str, str] | None:
        if status.entry is None:
            return None
        if status.state == "update":
            return ACTION_META["update"]
        if status.state in ("latest", "installed"):
            return ACTION_META["launch"]
        if status.state == "available":
            return ACTION_META["download"]
        return None

    def rebuild_rows(self) -> None:
        self._status_by_game.clear()
        self.rows_installed = [self.status_for(g) for g in self.installed_games if g.installed]
        self.rows_library = [self.status_for(g) for g in self.library_games]
        self.catalog_rows = self.catalog_rows or []

    def refresh_status(self, game: Game) -> TrainerStatus:
        self._status_by_game.pop(game.key, None)
        status = self.status_for(game)
        self.rows_installed = [status if s.game.key == game.key else s for s in self.rows_installed]
        self.rows_library = [status if s.game.key == game.key else s for s in self.rows_library]
        return status

    # =================================================================
    # 过滤 / 搜索
    # =================================================================
    def filter_statuses(
        self,
        rows: Iterable[TrainerStatus],
        search: str = "",
        platform: str = "all",
        only_with_trainer: bool = False,
        installed_only: bool = False,
        updatable_only: bool = False,
    ) -> list[TrainerStatus]:
        query = compact(search or "")
        out: list[TrainerStatus] = []
        for status in rows:
            game = status.game
            if installed_only and not game.installed:
                continue
            if platform != "all" and game.platform != platform:
                continue
            if only_with_trainer and status.entry is None:
                continue
            if updatable_only and status.state != "update":
                continue
            if query:
                haystack = " ".join(
                    [
                        game.name or "",
                        game.title_zh or "",
                        status.entry.title if status.entry else "",
                        self.localizer.trainer_display(status.entry) if status.entry else "",
                        status.entry.game_name if status.entry else "",
                    ]
                )
                if query not in compact(haystack):
                    continue
            out.append(status)
        return out

    def filter_catalog(
        self,
        search: str = "",
        source: str = "all",
        installed_only: bool = False,
    ) -> list[TrainerEntry]:
        entries = self.catalog_rows
        if source != "all":
            entries = [e for e in entries if e.source == source]
        if installed_only:
            entries = [e for e in entries if self.registry.get(e.key)]
        if search:
            return search_entries(
                search,
                entries,
                zh_lookup=self.localizer.trainer_display,
            )
        return list(entries)

    # =================================================================
    # 动作
    # =================================================================
    def install(
        self,
        entry: TrainerEntry,
        version: str | None = None,
        progress: Callable[[int, int], None] | None = None,
        status: ProgressCb | None = None,
    ) -> dict[str, Any]:
        result = self.trainers.install(entry, version=version, progress=progress, status=status)
        if result.get("kind") == "manual":
            return result
        for game in self.installed_games + self.library_games:
            if self.match(game).entry is not None and self.match(game).entry.key == entry.key:
                self.refresh_status(game)
        return result

    def launch(self, entry: TrainerEntry, as_admin: bool = False) -> dict[str, Any]:
        return self.trainers.launch(entry, as_admin=as_admin)

    def check_update(self, entry: TrainerEntry) -> dict[str, Any]:
        result = self.trainers.check_update(entry)
        for game in self.installed_games + self.library_games:
            matched = self.match(game).entry
            if matched is not None and matched.key == entry.key:
                self.refresh_status(game)
        return result

    def bind(self, game: Game, entry: TrainerEntry) -> None:
        self.aliases.set(game.key, entry.key)
        self.aliases.save()
        self._match_cache.pop(game.key, None)
        self.refresh_status(game)

    def unbind(self, game: Game) -> None:
        self.aliases.remove(game.key)
        self.aliases.save()
        self._match_cache.pop(game.key, None)
        self.refresh_status(game)

    def uninstall(self, entry: TrainerEntry) -> bool:
        ok = self.trainers.uninstall(entry)
        for game in self.installed_games + self.library_games:
            matched = self.match(game).entry
            if matched is not None and matched.key == entry.key:
                self.refresh_status(game)
        return ok

    def save_config(self) -> bool:
        ok = self.config.save()
        if not ok:
            log.warning("配置保存失败：%s", paths.config_path())
        return ok

    def open_data_dir(self) -> None:
        import os
        import sys

        folder = paths.data_dir()
        folder.mkdir(parents=True, exist_ok=True)
        if sys.platform.startswith("win"):
            os.startfile(str(folder))  # noqa: S606

    def open_log(self) -> None:
        import os
        import sys

        target = paths.log_path()
        if sys.platform.startswith("win") and target.exists():
            os.startfile(str(target))  # noqa: S606

    # ---- 统计 ------------------------------------------------------
    def summary(self, rows: list[TrainerStatus]) -> dict[str, int]:
        stats = {"total": len(rows), "available": 0, "installed": 0, "update": 0, "unmatched": 0}
        for status in rows:
            if status.state == "available":
                stats["available"] += 1
            elif status.state in ("installed", "latest"):
                stats["installed"] += 1
            elif status.state == "update":
                stats["update"] += 1
            elif status.state == "unmatched":
                stats["unmatched"] += 1
        return stats
