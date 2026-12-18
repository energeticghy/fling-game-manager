"""软件自身更新：到 GitHub 仓库检查最新版本，并下载安装包。

检查顺序（都不需要 token）：
1. 仓库里的 ``version.json``（raw.githubusercontent.com，最快，也最省额度）
2. GitHub Releases API 的 ``/releases/latest``（兜底，能拿到 Release 的资产下载地址）

两个地址都读不到时不会抛异常，返回 ``ok=False`` + 中文错误信息，界面据此提示。
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any, Callable

from . import __version__, cache, paths
from .logging_setup import get_logger

log = get_logger(__name__)

REPO = "energeticghy/fling-game-manager"
REPO_URL = f"https://github.com/{REPO}"
RELEASES_PAGE = f"{REPO_URL}/releases"
RAW_VERSION_URL = f"https://raw.githubusercontent.com/{REPO}/main/version.json"
JSDELIVR_VERSION_URL = f"https://cdn.jsdelivr.net/gh/{REPO}@main/version.json"
API_LATEST_URL = f"https://api.github.com/repos/{REPO}/releases/latest"

CACHE_NAME = "app_update_check.json"
CACHE_TTL_SECONDS = 300
USER_AGENT = f"FlingGameManager/{__version__} (Windows; +{REPO_URL})"


def parse_version(text: str) -> tuple[int, ...]:
    """'v2.1.0' → (2, 1, 0)。"""
    numbers = re.findall(r"\d+", str(text or ""))
    return tuple(int(n) for n in numbers[:4]) if numbers else (0,)


def is_newer(latest: str, current: str) -> bool:
    a = list(parse_version(latest))
    b = list(parse_version(current))
    size = max(len(a), len(b))
    a += [0] * (size - len(a))
    b += [0] * (size - len(b))
    return tuple(a) > tuple(b)


def current_version() -> str:
    return __version__


def _session(config=None, timeout: float = 10.0):
    import requests

    session = requests.Session()
    session.headers.update(
        {
            "User-Agent": USER_AGENT,
            "Accept": "application/json",
            "Cache-Control": "no-cache",
        }
    )
    try:
        proxies = config.proxy_map() if config is not None else None
    except Exception:
        proxies = None
    if proxies:
        session.proxies.update(proxies)
    return session


def _get_json(session, url: str, timeout: float):
    response = session.get(url, timeout=timeout)
    response.raise_for_status()
    return json.loads(response.text)


def _from_version_json(data: Any) -> dict[str, Any]:
    if not isinstance(data, dict):
        return {}
    version = str(data.get("version") or "").strip()
    if not version:
        return {}
    notes = data.get("notes") or []
    if isinstance(notes, str):
        notes = [line.strip() for line in notes.splitlines() if line.strip()]
    return {
        "latest": version.lstrip("vV"),
        "notes": [str(n) for n in notes][:16],
        "release_date": str(data.get("release_date") or "").strip(),
        "download_url": str(data.get("download_url") or "").strip(),
        "page_url": str(data.get("page_url") or "").strip() or RELEASES_PAGE,
        "source": "version.json",
    }


def _from_release(data: Any) -> dict[str, Any]:
    if not isinstance(data, dict):
        return {}
    tag = str(data.get("tag_name") or "").strip()
    if not tag:
        return {}
    assets = data.get("assets") or []
    download = ""
    for asset in assets:
        if isinstance(asset, dict) and str(asset.get("name") or "").lower().endswith(".exe"):
            download = str(asset.get("browser_download_url") or "").strip()
            break
    if not download and assets and isinstance(assets[0], dict):
        download = str(assets[0].get("browser_download_url") or "").strip()
    notes = [line.strip(" -·\t") for line in str(data.get("body") or "").splitlines() if line.strip()]
    return {
        "latest": tag.lstrip("vV"),
        "notes": notes[:16],
        "release_date": str(data.get("published_at") or "")[:10],
        "download_url": download,
        "page_url": str(data.get("html_url") or "").strip() or RELEASES_PAGE,
        "source": "github-release",
    }


def check_latest(
    config=None,
    force: bool = False,
    current: str | None = None,
    use_cache: bool = True,
) -> dict[str, Any]:
    """检查 GitHub 上的最新版本。

    返回 dict：ok / current / latest / has_update / notes / release_date /
    download_url / page_url / error / checked_at。任何失败都不抛异常。
    """
    current = current or __version__
    cache_path = paths.data_dir() / CACHE_NAME
    now = time.time()
    info: dict[str, Any] = {
        "ok": False,
        "current": current,
        "latest": "",
        "has_update": False,
        "notes": [],
        "release_date": "",
        "download_url": "",
        "page_url": RELEASES_PAGE,
        "source": "",
        "error": "",
        "checked_at": time.strftime("%Y-%m-%d %H:%M"),
        "checked_ts": now,
    }
    if use_cache and not force:
        cached = cache.load_json(cache_path, None)
        if isinstance(cached, dict) and now - float(cached.get("checked_ts") or 0) < CACHE_TTL_SECONDS:
            result = dict(cached)
            result["cached"] = True
            # current 必须用本次调用传入的版本（缓存里存的可能是旧版本号）
            result["current"] = current
            result["has_update"] = bool(result.get("latest")) and is_newer(str(result.get("latest")), current)
            return result

    timeout = 10.0
    try:
        timeout = float(getattr(config, "request_timeout", 10) or 10) if config is not None else 10.0
    except Exception:
        timeout = 10.0
    timeout = min(max(timeout, 5.0), 20.0)

    errors: list[str] = []
    try:
        session = _session(config, timeout)
    except Exception as exc:  # 极端情况下 requests 都 import 不了
        info["error"] = f"无法初始化网络请求：{exc}"
        return info

    for fetch, url, label in (
        (_from_version_json, RAW_VERSION_URL, "version.json"),
        (_from_version_json, JSDELIVR_VERSION_URL, "version.json(CDN)"),
        (_from_release, API_LATEST_URL, "GitHub Releases"),
    ):
        try:
            parsed = fetch(_get_json(session, url, timeout))
        except Exception as exc:
            log.info("检查软件更新失败（%s）：%s", label, exc)
            errors.append(f"{label}: {exc}")
            continue
        if parsed.get("latest"):
            info.update(parsed)
            info["ok"] = True
            info["error"] = ""
            break
        errors.append(f"{label}: 内容为空")

    if info["ok"]:
        info["has_update"] = is_newer(info["latest"], current)
        try:
            cache.save_json(cache_path, info)
        except Exception:
            pass
    else:
        info["error"] = "；".join(errors)[:300] or "未能获取版本信息"
    return info


def download_installer(
    info: dict[str, Any],
    config=None,
    progress: Callable[[int, int], None] | None = None,
) -> Path:
    """把新版本安装包下载到临时目录，返回路径。失败抛异常（带中文消息）。"""
    url = str((info or {}).get("download_url") or "").strip()
    if not url:
        raise RuntimeError("没有可用的安装包下载地址（可点「打开下载页」手动下载）")
    latest = str(info.get("latest") or "").strip() or "new"

    filename = f"FlingGameManager-Setup-v{latest}.exe"
    try:
        from urllib.parse import unquote, urlparse

        path_part = Path(unquote(urlparse(url).path)).name
        if path_part.lower().endswith(".exe"):
            filename = path_part
    except Exception:
        pass

    target_dir = Path(__import__("tempfile").gettempdir()) / "FlingGameManager-update"
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / filename
    part = target.with_suffix(target.suffix + ".part")

    timeout = 300.0
    try:
        timeout = float(getattr(config, "download_timeout", 300) or 300) if config is not None else 300.0
    except Exception:
        timeout = 300.0

    session = _session(config, timeout)
    with session.get(url, stream=True, timeout=timeout, allow_redirects=True) as response:
        response.raise_for_status()
        total = int(response.headers.get("Content-Length") or 0)
        done = 0
        with open(part, "wb") as handle:
            for chunk in response.iter_content(chunk_size=256 * 1024):
                if not chunk:
                    continue
                handle.write(chunk)
                done += len(chunk)
                if progress is not None:
                    try:
                        progress(done, total)
                    except Exception:
                        pass
    if part.stat().st_size < 1024 * 1024:
        try:
            part.unlink()
        except OSError:
            pass
        raise RuntimeError(f"下载的安装包大小异常（{part.stat().st_size if part.exists() else 0} 字节）")
    part.replace(target)
    return target
