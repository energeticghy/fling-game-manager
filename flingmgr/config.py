"""配置、安装登记表、绑定与译名覆盖的读写。"""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

from . import cache, paths
from .models import make_trainer_key, parse_version, split_trainer_key

# v2.0 只保留 Steam / Epic / GOG 三个扫描平台
DEFAULTS: dict[str, Any] = {
    "config_version": 2,
    # 扫描平台
    "scan_steam": True,
    "scan_epic": True,
    "scan_gog": True,
    "extra_steam_libraries": [],
    "manual_game_dirs": [],
    # 修改器来源
    "sources": {"fling": True, "xiaoxing": True},
    # 下载/存储
    "trainer_dir": "",
    "keep_archive": True,
    # 更新检查
    "auto_check_updates": True,
    "update_check_on_start": False,
    # v2.1：启动时后台自动同步（扫描新游戏 + 同步两站目录 + 检查已装修改器更新 + 检查软件更新）
    "startup_sync": True,
    "check_app_update_on_start": True,
    "machine_translate": False,
    # 网络
    "request_timeout": 30,
    "download_timeout": 300,
    "request_delay_ms": 120,
    "page_cache_hours": 12,
    "index_cache_hours": 24,
    "proxy": "",
    # 界面
    "language": "zh",
    "show_unmatched": True,
    "only_with_trainer": True,
    "owned_only_with_trainer": True,
    "background_image": "",
    "background_scrim": 35,
    "theme": "light",
    "font_scale": 1.0,
    "window_geometry": "",
    # 迁移记录
    "first_run_done": False,
}


class Config(dict):
    """带默认值的字典；支持 cfg.scan_steam 这种属性访问。"""

    def __init__(self, data: dict | None = None):
        super().__init__(copy.deepcopy(DEFAULTS))
        if data:
            self.update_from(data)

    # ---- 属性访问 -------------------------------------------------
    def __getattr__(self, name: str) -> Any:
        if name.startswith("__"):
            raise AttributeError(name)
        try:
            return self[name]
        except KeyError as exc:
            raise AttributeError(name) from exc

    def __setattr__(self, name: str, value: Any) -> None:
        if name.startswith("_"):
            object.__setattr__(self, name, value)
        else:
            self[name] = value

    # ---- 读写 -----------------------------------------------------
    def update_from(self, data: dict) -> None:
        for key, value in (data or {}).items():
            if key == "sources" and isinstance(value, dict):
                merged = dict(self.get("sources") or DEFAULTS["sources"])
                merged.update({k: bool(v) for k, v in value.items() if k in DEFAULTS["sources"]})
                self["sources"] = merged
            elif key in DEFAULTS or key in ("config_version",):
                self[key] = value

    def source_enabled(self, source: str) -> bool:
        return bool((self.get("sources") or {}).get(source, True))

    def trainer_root(self) -> Path:
        custom = str(self.get("trainer_dir") or "").strip()
        if custom:
            return Path(custom)
        return paths.trainers_dir()

    def proxy_map(self) -> dict[str, str] | None:
        proxy = str(self.get("proxy") or "").strip()
        if not proxy:
            return None
        return {"http": proxy, "https": proxy}

    @classmethod
    def load(cls, path: Path | None = None) -> "Config":
        data = cache.load_json(path or paths.config_path(), None)
        cfg = cls(data if isinstance(data, dict) else None)
        if isinstance(data, dict):
            # v1.x 的 scan_msstore / scan_ea 等键被自动丢弃（只保留三个平台）
            cfg["config_version"] = 2
        return cfg

    def save(self, path: Path | None = None) -> bool:
        payload = {k: copy.deepcopy(v) for k, v in self.items() if k in DEFAULTS}
        payload["config_version"] = 2
        return cache.save_json(path or paths.config_path(), payload)

    def clone(self) -> "Config":
        return Config(dict(self))


class TrainerRegistry:
    """installed_trainers.json：已下载/安装的修改器。

    key 为 ``source:slug``；v1.6 及以前的老数据是纯 slug，按风灵月影处理。
    """

    FILENAME = "installed_trainers.json"

    def __init__(self, path: Path | None = None):
        self.path = path or paths.installed_path()
        raw = cache.load_json(self.path, {}) or {}
        self.data: dict[str, dict[str, Any]] = {}
        if isinstance(raw, dict):
            for key, value in raw.items():
                if not isinstance(value, dict):
                    continue
                source, slug = split_trainer_key(str(key))
                info = dict(value)
                info.setdefault("source", source)
                info.setdefault("slug", slug)
                # v1.6 记录的版本号是「v1.0.Plus.36.Trainer」这种，统一成 1.0 再比较/显示
                raw_version = str(info.get("version") or "")
                if raw_version:
                    info["version"] = parse_version(raw_version) or raw_version
                self.data[make_trainer_key(source, slug)] = info
        self.dirty = False

    def all(self) -> dict[str, dict[str, Any]]:
        return self.data

    def get(self, key: str) -> dict[str, Any] | None:
        source, slug = split_trainer_key(key)
        return self.data.get(make_trainer_key(source, slug))

    def by_source(self, source: str) -> list[dict[str, Any]]:
        return [v for v in self.data.values() if v.get("source") == source]

    def put(self, key: str, info: dict[str, Any]) -> None:
        source, slug = split_trainer_key(key)
        payload = dict(info)
        payload["source"] = source
        payload["slug"] = slug
        self.data[make_trainer_key(source, slug)] = payload
        self.dirty = True

    def remove(self, key: str) -> bool:
        source, slug = split_trainer_key(key)
        if make_trainer_key(source, slug) in self.data:
            del self.data[make_trainer_key(source, slug)]
            self.dirty = True
            return True
        return False

    def save(self) -> bool:
        ok = cache.save_json(self.path, self.data)
        self.dirty = not ok
        return ok


class AliasStore:
    """aliases.json：游戏 → 手动绑定的修改器（``source:slug``）。"""

    def __init__(self, path: Path | None = None):
        self.path = path or paths.aliases_path()
        raw = cache.load_json(self.path, {}) or {}
        self.data: dict[str, str] = {}
        if isinstance(raw, dict):
            for game_key, trainer_key in raw.items():
                if isinstance(trainer_key, str) and trainer_key:
                    source, slug = split_trainer_key(trainer_key)
                    self.data[str(game_key)] = make_trainer_key(source, slug)

    def get(self, game_key: str) -> str | None:
        return self.data.get(game_key)

    def set(self, game_key: str, trainer_key: str) -> None:
        source, slug = split_trainer_key(trainer_key)
        self.data[game_key] = make_trainer_key(source, slug)

    def remove(self, game_key: str) -> bool:
        return self.data.pop(game_key, None) is not None

    def save(self) -> bool:
        return cache.save_json(self.path, self.data)


class TranslationStore:
    """内置词典 data/name_zh.json + 用户 translations_zh.json。"""

    def __init__(self, user_path: Path | None = None):
        self.user_path = user_path or paths.translations_path()
        bundled = cache.load_json(paths.bundled_json("name_zh.json"), {}) or {}
        user = cache.load_json(self.user_path, {}) or {}
        self.bundled: dict[str, str] = {
            str(k): str(v) for k, v in bundled.items() if isinstance(k, str) and isinstance(v, str)
        }
        self.user: dict[str, str] = {
            str(k): str(v) for k, v in user.items() if isinstance(k, str) and isinstance(v, str)
        }

    def zh(self, name: str) -> str:
        name = (name or "").strip()
        if not name:
            return ""
        if name in self.user:
            return self.user[name]
        if name in self.bundled:
            return self.bundled[name]
        from .models import normalize

        key = normalize(name)
        for table in (self.user, self.bundled):
            if key in table:
                return table[key]
            for k, v in table.items():
                if normalize(k) == key:
                    return v
        return ""

    def set_user(self, english: str, chinese: str) -> None:
        self.user[(english or "").strip()] = (chinese or "").strip()

    def save_user(self) -> bool:
        return cache.save_json(self.user_path, self.user)
