"""JSON 读写与带 TTL 的缓存。"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

from . import paths


def load_json(path: Path | str, default: Any = None) -> Any:
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except FileNotFoundError:
        return default
    except (json.JSONDecodeError, UnicodeDecodeError, OSError):
        return default


def save_json(path: Path | str, data: Any, indent: int = 1) -> bool:
    """原子写；失败返回 False，绝不抛出（UI 里调用要安全）。"""
    path = Path(path)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=indent)
        os.replace(tmp, path)
        return True
    except Exception:
        try:
            if tmp.exists():
                tmp.unlink()
        except Exception:
            pass
        return False


def cache_file(name: str) -> Path:
    return paths.cache_dir() / name


def load_cache(name: str, ttl_hours: float | None = None) -> dict | None:
    """读取缓存；超过 ttl_hours 返回 None（不删除文件，允许离线兜底时单独读取）。"""
    path = cache_file(name)
    data = load_json(path, None)
    if not isinstance(data, dict):
        return None
    if ttl_hours is not None:
        fetched = data.get("fetched_ts")
        if not fetched:
            stamp = data.get("fetched")
            if isinstance(stamp, str) and len(stamp) >= 10:
                try:
                    fetched = time.mktime(time.strptime(stamp[:10], "%Y-%m-%d"))
                except ValueError:
                    fetched = None
        if not fetched:
            return None
        if time.time() - float(fetched) > ttl_hours * 3600:
            return None
    return data


def save_cache(name: str, data: dict) -> None:
    payload = dict(data)
    payload.setdefault("fetched", time.strftime("%Y-%m-%d"))
    payload["fetched_ts"] = time.time()
    save_json(cache_file(name), payload)


def page_cache_get(slug: str, ttl_hours: float = 12) -> dict | None:
    path = paths.pages_cache_dir() / f"{slug}.json"
    data = load_json(path, None)
    if not isinstance(data, dict):
        return None
    ts = data.get("_ts")
    if ts and time.time() - float(ts) > ttl_hours * 3600:
        return None
    return data


def page_cache_put(slug: str, data: dict) -> None:
    payload = dict(data)
    payload["_ts"] = time.time()
    save_json(paths.pages_cache_dir() / f"{slug}.json", payload)


def clear_cache(which: str = "all") -> int:
    """清理缓存文件，返回删除数量。"""
    removed = 0
    targets: list[Path] = []
    if which in ("all", "pages"):
        targets.extend(paths.pages_cache_dir().glob("*.json"))
    if which in ("all", "index"):
        targets.extend(paths.cache_dir().glob("*.json"))
    for p in targets:
        try:
            p.unlink()
            removed += 1
        except OSError:
            pass
    return removed
