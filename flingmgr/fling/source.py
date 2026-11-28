"""风灵月影（flingtrainer.com）数据源：目录索引、详情/版本解析、真实下载。

对外 API（lead 的 trainers.py / ui.py 依赖，签名不可改）：

    catalog(refresh=False, config=None, progress=None) -> list[TrainerEntry]
    detail(entry, config=None) -> dict
    download(entry, dest_dir, version=None, config=None, progress=None) -> dict
    index_fetched() -> str

实现要点：
- 目录：``sitemap_index.xml`` → ``post-sitemap.xml`` 拿 768 条 ``/trainer/<slug>/``
  与 lastmod；另外用 WordPress REST API（8 个请求，一次 100 条）拿站点上的
  真实文章标题 —— 旧缓存里的 title_en（"SILENT HILL: Townfall"、"Gears of War: E-Day"）
  带冒号/品牌大小写/罗马数字，纯 slug 无法还原；API 不可用时退回旧缓存标题，
  再退回 :func:`beautify_slug` 的规则美化。
- 详情：解析 ``table.da-attachments-table`` 的每一行（标题/日期/大小/下载数/下载链接）。
- 下载：先取详情页（同一个 Session 拿 Cloudflare cookie），再带 Referer 请求
  ``/downloads/<token>`` 流式写盘，返回大小与 sha256。
"""

from __future__ import annotations

import html as html_lib
import os
import re
import time
import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urljoin

from .. import cache
from ..config import Config
from ..logging_setup import get_logger
from ..models import TrainerEntry, parse_options, parse_version
from .http import BASE_URL, HttpClient, HttpError, looks_like_challenge

SITE = BASE_URL
SITEMAP_INDEX_URL = f"{SITE}/sitemap_index.xml"
POST_SITEMAP_URL = f"{SITE}/post-sitemap.xml"
POSTS_API_URL = f"{SITE}/wp-json/wp/v2/posts"
INDEX_CACHE_NAME = "trainer_index.json"

_TRAINER_URL_RE = re.compile(
    r"^https?://(?:www\.)?flingtrainer\.com/trainer/([^/?#]+)/?", re.IGNORECASE
)

# ---- 标题美化用的词表 -------------------------------------------------
# 旧缓存标题来自站点文章标题（WordPress 标题），这里的小词规则只在拿不到
# 文章标题时兜底，用于新条目 / 离线场景。
SMALL_WORDS = frozenset(
    {
        "a", "an", "of", "the", "and", "for", "to", "in", "on", "at", "by",
        "with", "from", "vs", "or", "per", "via", "as", "but", "nor",
    }
)
ROMAN_WORDS = frozenset(
    {"ii", "iii", "iv", "v", "vi", "vii", "viii", "ix", "x", "xi", "xii"}
)

_HTML_EXT = (".exe", ".zip", ".rar", ".7z")


class FlingSourceError(RuntimeError):
    """风灵月影数据源的业务异常，``str(exc)`` 是可直接展示的中文说明。"""


def _get_config(config: Any) -> Any:
    if config is not None:
        return config
    try:
        return Config.load()
    except Exception:  # 配置读不出来也要能用默认值跑
        return Config()


def _positional_arity(func: Any) -> int:
    """尽量判断回调接受几个位置参数（1=状态文案，2=done/total，-1=可变参数）。"""
    try:
        import inspect

        params = [
            p
            for p in inspect.signature(func).parameters.values()
            if p.kind
            in (
                inspect.Parameter.POSITIONAL_ONLY,
                inspect.Parameter.POSITIONAL_OR_KEYWORD,
            )
        ]
    except (TypeError, ValueError):
        return 2
    varargs = [
        p
        for p in inspect.signature(func).parameters.values()
        if p.kind == inspect.Parameter.VAR_POSITIONAL
    ]
    if varargs:
        return -1
    return len(params)


def _notify(
    progress: Callable[..., Any] | None,
    done: float,
    total: float,
    text: str = "",
) -> None:
    """目录刷新进度：2 参数回调给 (done,total)，1 参数回调给状态文案。"""
    if progress is None:
        return
    arity = _positional_arity(progress)
    try:
        if arity == 1:
            progress(text or f"{done:.0f}/{total:.0f}")
        else:
            progress(done, total)
    except Exception:
        try:
            progress(done, total)
        except Exception:
            pass


# =====================================================================
# 标题美化
# =====================================================================
def beautify_slug(slug: str) -> str:
    """把 slug 美化成英文游戏名（离线兜底规则）。

    ``ashes-of-the-singularity-ii-trainer`` → ``Ashes of the Singularity II``
    规则：去掉结尾 ``-trainer``；连字符转空格；词首大写；罗马数字（ii/iii/iv/
    v/vi/vii/viii/ix/x）全大写；a/an/of/the/and/for/to 等小词小写（首词除外）。
    """
    text = str(slug or "").strip()
    if not text:
        return ""
    text = re.sub(r"-trainer$", "", text, flags=re.IGNORECASE)
    words = [w for w in re.split(r"[-_\s]+", text) if w]
    out: list[str] = []
    for index, word in enumerate(words):
        low = word.lower()
        if low in ROMAN_WORDS:
            out.append(low.upper())
        elif index > 0 and low in SMALL_WORDS:
            out.append(low)
        elif word.isdigit():
            out.append(word)
        else:
            out.append(word[0].upper() + word[1:].lower())
    return " ".join(out)


def clean_site_title(title: str) -> str:
    """清洗站点文章标题：反转义 HTML 实体、去掉结尾 ``Trainer`` / 悬挂连字符。"""
    text = html_lib.unescape(str(title or "")).strip()
    text = re.sub(r"\s+trainers?\s*$", "", text, flags=re.IGNORECASE).strip()
    text = text.rstrip(" -–—").strip()
    return re.sub(r"\s{2,}", " ", text)


# =====================================================================
# 目录索引
# =====================================================================
def _slug_from_url(url: str) -> str:
    match = _TRAINER_URL_RE.match((url or "").strip())
    return match.group(1) if match else ""


def _parse_sitemap(xml_text: str) -> list[tuple[str, str]]:
    """解析 sitemap，返回 ``[(url, lastmod)]``；lastmod 保留站点原始字符串。"""
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        raise FlingSourceError(f"sitemap XML 解析失败：{exc}") from exc
    pairs: list[tuple[str, str]] = []
    for node in root.iter():
        tag = node.tag.rsplit("}", 1)[-1]
        if tag != "url":
            continue
        loc = lastmod = ""
        for child in node:
            child_tag = child.tag.rsplit("}", 1)[-1]
            if child_tag == "loc":
                loc = (child.text or "").strip()
            elif child_tag == "lastmod":
                lastmod = (child.text or "").strip()
        if loc:
            pairs.append((loc, lastmod))
    return pairs


def _parse_sitemap_index(xml_text: str) -> list[str]:
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return []
    urls: list[str] = []
    for node in root.iter():
        if node.tag.rsplit("}", 1)[-1] == "loc":
            text = (node.text or "").strip()
            if text:
                urls.append(text)
    return urls


def _date_only(value: str) -> str:
    value = (value or "").strip()
    match = re.match(r"(\d{4}-\d{2}-\d{2})", value)
    return match.group(1) if match else value[:10]


def _fetch_sitemap(client: HttpClient, log: Any) -> str:
    """先读 sitemap_index 找到 post-sitemap，再取回 post-sitemap 的 XML 文本。"""
    post_url = POST_SITEMAP_URL
    try:
        index_resp = client.get(SITEMAP_INDEX_URL, timeout=client._timeout())
        try:
            if index_resp.status_code == 200:
                candidates = _parse_sitemap_index(index_resp.text)
                for candidate in candidates:
                    if "post-sitemap" in candidate:
                        post_url = candidate
                        break
                log.info("sitemap 索引：找到 %d 个子 sitemap，使用 %s", len(candidates), post_url)
            else:
                log.warning(
                    "sitemap 索引返回 HTTP %s，直接请求 %s",
                    index_resp.status_code,
                    POST_SITEMAP_URL,
                )
        finally:
            index_resp.close()
    except HttpError as exc:
        log.warning("sitemap 索引抓取失败（改用直连 post-sitemap）：%s", exc)
    except Exception as exc:  # pragma: no cover - 防御性
        log.warning("sitemap 索引异常（改用直连 post-sitemap）：%s", exc)

    resp = client.get(post_url, timeout=client._timeout())
    try:
        if resp.status_code != 200:
            raise HttpError(
                f"post-sitemap 返回 HTTP {resp.status_code}：{post_url}",
                url=post_url,
                status=resp.status_code,
                kind="http",
            )
        text = resp.text
        if not text:
            raise HttpError(f"post-sitemap 内容为空：{post_url}", url=post_url, kind="http")
        return text
    finally:
        resp.close()


def _fetch_site_titles(
    client: HttpClient,
    slugs: set[str],
    log: Any,
    progress: Callable[..., Any] | None = None,
) -> dict[str, str]:
    """用 WordPress REST API 批量拿文章标题（每页 100 条，最多 12 页）。

    旧离线索引的 title_en 就是站点文章标题（去掉 " Trainer"），这条路能把标题
    还原到 100% 一致；API 不可用时返回已拿到的部分，调用方回退旧缓存/规则美化。
    """
    titles: dict[str, str] = {}
    page = 1
    total_pages = 1
    while page <= total_pages and page <= 12:
        try:
            resp = client.get(
                POSTS_API_URL,
                params={
                    "per_page": 100,
                    "page": page,
                    "_fields": "slug,title,link",
                },
                headers={"Accept": "application/json, text/plain, */*"},
                timeout=client._timeout(),
            )
        except HttpError as exc:
            log.warning("拉取站点标题失败（第 %d 页）：%s", page, exc)
            break
        try:
            if resp.status_code != 200:
                log.warning(
                    "拉取站点标题返回 HTTP %s（第 %d 页），停止标题补全",
                    resp.status_code,
                    page,
                )
                break
            try:
                total_pages = int(resp.headers.get("X-WP-TotalPages") or 1)
            except (TypeError, ValueError):
                total_pages = 1
            try:
                posts = resp.json()
            except ValueError:
                log.warning("站点标题接口返回的不是 JSON（第 %d 页）", page)
                break
            if not isinstance(posts, list) or not posts:
                break
            for post in posts:
                if not isinstance(post, dict):
                    continue
                link = str(post.get("link") or "")
                slug = str(post.get("slug") or "")
                if "/trainer/" not in link or not slug:
                    continue
                raw_title = post.get("title")
                if isinstance(raw_title, dict):
                    raw_title = raw_title.get("rendered")
                title = clean_site_title(str(raw_title or ""))
                if title and (not slugs or slug in slugs):
                    titles[slug] = title
            _notify(
                progress,
                1 + page,
                1 + max(total_pages, 1),
                text=f"正在获取站点标题（第 {page}/{max(total_pages, 1)} 页）",
            )
            page += 1
        finally:
            resp.close()
    log.info("站点标题：取到 %d 条（接口共 %d 页）", len(titles), total_pages)
    return titles


def _entries_from_cache(data: dict | None) -> list[TrainerEntry]:
    entries: list[TrainerEntry] = []
    raw_entries = (data or {}).get("entries")
    if not isinstance(raw_entries, list):
        return entries
    for item in raw_entries:
        if not isinstance(item, dict):
            continue
        slug = str(item.get("slug") or "").strip()
        if not slug:
            continue
        url = str(item.get("url") or "").strip() or f"{SITE}/trainer/{slug}/"
        title_en = str(item.get("title_en") or "").strip() or beautify_slug(slug)
        lastmod = str(item.get("lastmod") or "").strip()
        entries.append(
            TrainerEntry(
                source="fling",
                slug=slug,
                url=url,
                title=title_en,
                title_en=title_en,
                file_date=_date_only(lastmod),
                extra={"index_lastmod": lastmod} if lastmod else {},
            )
        )
    return entries


def _titles_from_cache(data: dict | None) -> dict[str, str]:
    out: dict[str, str] = {}
    raw_entries = (data or {}).get("entries")
    if not isinstance(raw_entries, list):
        return out
    for item in raw_entries:
        if not isinstance(item, dict):
            continue
        slug = str(item.get("slug") or "").strip()
        title = str(item.get("title_en") or "").strip()
        if slug and title:
            out[slug] = title
    return out


def catalog(
    refresh: bool = False,
    config: Any = None,
    progress: Callable[..., Any] | None = None,
) -> list[TrainerEntry]:
    """返回全部风灵月影修改器条目。

    缓存新鲜（≤ ``config.index_cache_hours``）且 ``refresh=False`` 时直接读
    ``cache/trainer_index.json``；否则联网重建并写回同格式（附加 fetched_ts）。
    网络失败时回退旧缓存（日志说明）；连旧缓存也没有才抛异常。
    """
    cfg = _get_config(config)
    log = get_logger("fling.source")
    ttl = None if refresh else float(cfg.index_cache_hours or 24)
    cached = cache.load_cache(INDEX_CACHE_NAME, ttl_hours=ttl)
    if cached is not None and not refresh:
        entries = _entries_from_cache(cached)
        if entries:
            log.info(
                "读取目录缓存 %d 条（抓取于 %s）",
                len(entries),
                cached.get("fetched") or "?",
            )
            _notify(progress, 1, 1, text=f"已读取目录缓存（{len(entries)} 个修改器）")
            return entries
        log.warning("目录缓存为空/损坏，改为联网重建")

    log.info("正在联网重建风灵月影目录索引 ...")
    started = time.time()
    _notify(progress, 0, 3, text="正在抓取风灵月影 sitemap…")
    try:
        client = HttpClient(cfg)
        try:
            sitemap_text = _fetch_sitemap(client, log)
        finally:
            client.close()
        pairs = [
            (url, lastmod)
            for url, lastmod in _parse_sitemap(sitemap_text)
            if _slug_from_url(url)
        ]
        if not pairs:
            raise FlingSourceError("post-sitemap 里没有解析到任何 /trainer/ 链接")
        log.info("post-sitemap：解析到 %d 个修改器链接", len(pairs))

        previous = cache.load_cache(INDEX_CACHE_NAME)
        prev_titles = _titles_from_cache(previous)
        slugs = {_slug_from_url(url) for url, _ in pairs}
        try:
            client = HttpClient(cfg)
            try:
                site_titles = _fetch_site_titles(client, slugs, log, progress)
            finally:
                client.close()
        except Exception as exc:  # 标题接口失败不影响目录
            log.warning("站点标题补全失败（标题回退旧缓存/slug 美化）：%s", exc)
            site_titles = {}

        entries: list[TrainerEntry] = []
        titles_new = 0
        titles_prev = 0
        titles_rule = 0
        for url, lastmod in pairs:
            slug = _slug_from_url(url)
            title = site_titles.get(slug)
            if title:
                titles_new += 1
            elif prev_titles.get(slug):
                title = prev_titles[slug]
                titles_prev += 1
            else:
                title = beautify_slug(slug)
                titles_rule += 1
            entries.append(
                TrainerEntry(
                    source="fling",
                    slug=slug,
                    url=url,
                    title=title,
                    title_en=title,
                    file_date=_date_only(lastmod),
                    extra={"index_lastmod": lastmod} if lastmod else {},
                )
            )
        # 最新更新在前（旧缓存也基本是这个顺序）
        entries.sort(key=lambda e: (e.file_date, e.slug), reverse=True)

        payload = {
            "version": 2,
            "fetched": time.strftime("%Y-%m-%d"),
            "entries": [
                {
                    "slug": e.slug,
                    "url": e.url,
                    "title_en": e.title_en,
                    # 与 v1.6.1 缓存一致：lastmod 只存日期（完整时间在 extra.index_lastmod）
                    "lastmod": e.file_date,
                }
                for e in entries
            ],
        }
        cache.save_cache(INDEX_CACHE_NAME, payload)
        elapsed = time.time() - started
        log.info(
            "目录索引重建完成：%d 条，耗时 %.1fs（站点标题 %d / 旧缓存 %d / 规则 %d）",
            len(entries),
            elapsed,
            titles_new,
            titles_prev,
            titles_rule,
        )
        _notify(progress, 1, 1, text=f"目录索引已更新（{len(entries)} 个修改器）")
        return entries
    except HttpError as exc:
        log.warning("抓取目录失败，尝试回退旧缓存：%s", exc.summary())
        stale = cache.load_cache(INDEX_CACHE_NAME)
        entries = _entries_from_cache(stale)
        if not entries:
            raise FlingSourceError(
                f"无法获取风灵月影目录，且没有可用缓存：{exc}"
            ) from exc
        log.warning(
            "已回退旧缓存：%d 条（抓取于 %s）", len(entries), (stale or {}).get("fetched")
        )
        return entries
    except FlingSourceError:
        raise
    except Exception as exc:  # 解析等意外错误同样回退缓存
        log.warning("重建目录异常，尝试回退旧缓存：%s", exc)
        stale = cache.load_cache(INDEX_CACHE_NAME)
        entries = _entries_from_cache(stale)
        if not entries:
            raise FlingSourceError(f"无法获取风灵月影目录：{exc}") from exc
        return entries


def index_fetched() -> str:
    """缓存里的抓取日期 ``YYYY-MM-DD``；没有缓存返回空串。"""
    data = cache.load_cache(INDEX_CACHE_NAME)
    if not isinstance(data, dict):
        return ""
    return str(data.get("fetched") or "")


# =====================================================================
# 详情解析
# =====================================================================
def _page_url(entry: TrainerEntry) -> str:
    slug = entry.slug or ""
    return entry.url or f"{SITE}/trainer/{slug}/"


def _parse_size_to_bytes(text: str) -> int:
    match = re.match(r"([\d.]+)\s*(B|KB|MB|GB)", (text or "").strip(), re.IGNORECASE)
    if not match:
        return 0
    try:
        value = float(match.group(1))
    except ValueError:
        return 0
    unit = match.group(2).upper()
    factor = {"B": 1, "KB": 1024, "MB": 1024**2, "GB": 1024**3}[unit]
    return int(value * factor)


def _options_from_filename(file_title: str) -> int:
    """``...Plus.36.Trainer-FLiNG`` → 36（models.parse_options 不认 "Plus.36"）。"""
    options = parse_options(file_title)
    if options:
        return options
    match = re.search(r"(?i)plus[\s._\-]*(\d+)", str(file_title or ""))
    if match:
        try:
            return int(match.group(1))
        except ValueError:
            return 0
    return 0


def _ext_from_file_title(file_title: str) -> str:
    match = re.search(r"(?i)(\.(?:exe|zip|rar|7z))$", str(file_title or "").strip())
    return match.group(1).lower() if match else ""


def _parse_date(value: str) -> datetime:
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            return datetime.strptime((value or "").strip(), fmt)
        except ValueError:
            continue
    return datetime.min


def _parse_versions(soup: Any) -> list[dict[str, Any]]:
    """解析下载表格里的每一行 → 版本列表（最新在前）。"""
    rows: list[dict[str, Any]] = []
    for table in soup.select("table.da-attachments-table"):
        body_rows = table.select("tbody tr")
        for tr in body_rows or table.select("tr"):
            link = tr.select_one("a.attachment-link") or tr.find(
                "a", href=re.compile(r"/downloads/")
            )
            if link is None or not link.get("href"):
                continue
            file_title = str(link.get("title") or link.get_text(" ", strip=True) or "").strip()
            href = urljoin(SITE + "/", str(link.get("href") or "").strip())
            cells = tr.find_all("td")

            def cell_text(selector: str, index: int) -> str:
                node = tr.select_one(selector)
                if node is not None:
                    return node.get_text(" ", strip=True)
                if len(cells) > index:
                    return cells[index].get_text(" ", strip=True)
                return ""

            # 第一列是标题（含图标），日期/大小/下载数从第 2 列开始
            file_date = cell_text(".attachment-date", 1)
            size = cell_text(".attachment-size", 2)
            downloads_text = cell_text(".attachment-downloads", 3)
            try:
                downloads = int(re.sub(r"[^\d]", "", downloads_text) or 0)
            except ValueError:
                downloads = 0

            version = parse_version(file_title)
            options = _options_from_filename(file_title)
            rows.append(
                {
                    "version": version,
                    "file_title": file_title,
                    "file_date": file_date,
                    "size": size,
                    "options": options,
                    "download_url": href,
                    "downloads": downloads,
                    "size_bytes": _parse_size_to_bytes(size),
                    "_ext": _ext_from_file_title(file_title),
                }
            )

    # 去重（同一 href 只留一行）并按发布日期倒序（最新在前）
    seen: set[str] = set()
    unique: list[dict[str, Any]] = []
    for row in rows:
        key = row["download_url"] or row["file_title"]
        if key in seen:
            continue
        seen.add(key)
        unique.append(row)
    unique.sort(key=lambda r: _parse_date(r["file_date"]), reverse=True)
    return unique


def _parse_page_meta(soup: Any, html_text: str, versions: list) -> dict[str, Any]:
    """提取标题、功能数、游戏版本、最后更新时间与 notes。"""
    raw = html_lib.unescape(html_text or "")

    # 站点文章标题（h1 是 "<游戏名> Trainer"）
    title_en = ""
    h1 = soup.select_one("h1.post-title") or soup.find("h1")
    if h1 is not None:
        title_en = clean_site_title(h1.get_text(" ", strip=True))
    if not title_en:
        og = soup.find("meta", attrs={"property": "og:title"})
        if og is not None:
            candidate = str(og.get("content") or "")
            candidate = re.sub(r"\s*-\s*FLiNG Trainer.*$", "", candidate)
            title_en = clean_site_title(candidate)

    game_version = ""
    last_updated = ""
    page_options = 0
    notes = ""
    meta_line = ""
    # 元数据行形如 "36 Options · Game Version: 1.0+ · Last Updated: 2026.10.29"
    plain = re.sub(r"<[^>]+>", " ", raw)
    plain = re.sub(r"\s+", " ", plain)
    pattern = re.compile(
        r"(\d+)\s*Options\s*[·•]\s*Game Version:\s*(.*?)\s*[·•]\s*Last Updated:\s*([\d./\-]+)"
    )
    match = pattern.search(plain) or pattern.search(raw)
    if match:
        try:
            page_options = int(match.group(1))
        except ValueError:
            page_options = 0
        game_version = re.sub(r"\s+", " ", match.group(2) or "").strip(" ·-–—")
        last_updated = (match.group(3) or "").strip()
        meta_line = f"{page_options} Options · Game Version: {game_version or '-'} · Last Updated: {last_updated or '-'}"
    else:
        # 老页面可能只有 "Game Version: ..." 或 "Last Updated: ..."
        gv = re.search(r"Game Version:\s*([^<\n·•]{1,40})", raw)
        lu = re.search(r"Last Updated:\s*([\d./\-]+)", raw)
        if gv:
            game_version = re.sub(r"\s+", " ", gv.group(1)).strip()
        if lu:
            last_updated = lu.group(1).strip()
        if game_version or last_updated:
            meta_line = f"Game Version: {game_version or '-'} · Last Updated: {last_updated or '-'}"

    if versions:
        notes = meta_line or f"共 {len(versions)} 个版本"
    else:
        notes = "未在页面里解析到下载表格"
        if looks_like_challenge(raw):
            notes += "（页面疑似 Cloudflare 拦截页）"
    return {
        "title_en": title_en,
        "game_version": game_version,
        "last_updated": last_updated or (versions[0]["file_date"] if versions else ""),
        "page_options": page_options,
        "notes": notes,
    }


def _build_payload(
    entry: TrainerEntry, html_text: str, page_url: str
) -> dict[str, Any]:
    try:
        from bs4 import BeautifulSoup
    except Exception as exc:  # pragma: no cover
        raise FlingSourceError(f"缺少 beautifulsoup4，无法解析详情页：{exc}") from exc

    soup = None
    for parser in ("lxml", "html.parser"):
        try:
            soup = BeautifulSoup(html_text, parser)
            break
        except Exception:
            continue
    if soup is None:
        raise FlingSourceError("无法解析详情页 HTML")

    versions = _parse_versions(soup)
    meta = _parse_page_meta(soup, html_text, versions)
    latest_options = 0
    if versions:
        latest_options = versions[0]["options"] or meta["page_options"]

    payload: dict[str, Any] = {
        "version": 2,
        "slug": entry.slug,
        "url": page_url,
        "lastmod": entry.file_date,
        "title_en": meta["title_en"] or entry.title_en or beautify_slug(entry.slug),
        "game_version": meta["game_version"],
        "last_updated": meta["last_updated"],
        "options": latest_options,
        "notes": meta["notes"],
        "versions": versions,
        # 与 v1.6.1 页缓存格式保持一致（旧文件里叫 files，字段名 title/url/date/size）
        "files": [
            {
                "title": v["file_title"],
                "url": v["download_url"],
                "date": v["file_date"],
                "size": v["size"],
                "downloads": v["downloads"],
                "version": v["version"],
                "options": v["options"],
            }
            for v in versions
        ],
    }
    return payload


def _result_from_payload(entry: TrainerEntry, payload: dict[str, Any]) -> dict[str, Any]:
    versions = [dict(v) for v in (payload.get("versions") or [])]
    for version in versions:  # 内部字段不对外
        version.pop("_ext", None)
        version.pop("size_bytes", None)
    page_url = str(payload.get("url") or _page_url(entry))
    title_en = str(payload.get("title_en") or entry.title_en or "")
    if title_en:
        entry.title_en = title_en
        entry.title = title_en
    if versions:
        entry.version = str(versions[0].get("version") or "")
        entry.options = int(versions[0].get("options") or 0)
        if versions[0].get("file_date"):
            entry.file_date = str(versions[0]["file_date"])
    entry.extra.pop("last_updated", None)
    entry.extra["versions_count"] = len(versions)
    if payload.get("last_updated"):
        entry.extra["last_updated"] = payload["last_updated"]
    return {
        "versions": versions,
        "page_url": page_url,
        "notes": str(payload.get("notes") or ""),
        "title_en": title_en,
        "game_version": str(payload.get("game_version") or ""),
        "last_updated": str(payload.get("last_updated") or ""),
        "options": int(payload.get("options") or 0),
    }


def _detail(
    entry: TrainerEntry,
    cfg: Any,
    client: HttpClient,
    use_cache: bool = True,
) -> dict[str, Any]:
    log = get_logger("fling.source")
    slug = entry.slug
    url = _page_url(entry)

    if use_cache:
        try:
            cached = cache.page_cache_get(slug, float(cfg.page_cache_hours or 12))
        except Exception:
            cached = None
        if cached and cached.get("versions"):
            log.info("详情页缓存命中：%s（%d 个版本）", slug, len(cached["versions"]))
            return _result_from_payload(entry, cached)

    resp = client.get(url)
    try:
        if resp.status_code == 404:
            raise FlingSourceError(f"修改器详情页不存在（HTTP 404）：{url}")
        if resp.status_code != 200:
            snippet = ""
            try:
                snippet = resp.text[:400]
            except Exception:
                pass
            raise HttpError(
                f"获取详情页失败（HTTP {resp.status_code}）：{url}",
                url=url,
                status=resp.status_code,
                kind="http",
                snippet=snippet,
                headers=dict(resp.headers),
            )
        html_text = resp.text
        final_url = resp.url or url
    finally:
        resp.close()

    if not html_text:
        raise FlingSourceError(f"详情页内容为空：{url}")
    if looks_like_challenge(html_text):
        raise HttpError(
            f"详情页被 Cloudflare 拦截（返回挑战页）：{url}",
            url=url,
            status=200,
            kind="challenge",
            snippet=re.sub(r"\s+", " ", html_text)[:400],
        )

    payload = _build_payload(entry, html_text, final_url)
    try:
        cache.page_cache_put(slug, payload)
    except Exception as exc:
        log.debug("写详情页缓存失败（忽略）：%s", exc)
    return _result_from_payload(entry, payload)


def detail(entry: TrainerEntry, config: Any = None) -> dict:
    """抓取并解析详情页。

    返回 ``{"versions":[{version,file_title,file_date,size,options,download_url}...],
    "page_url":..., "notes":...}``；页面缓存 TTL 取 ``config.page_cache_hours``。
    """
    cfg = _get_config(config)
    client = HttpClient(cfg)
    try:
        return _detail(entry, cfg, client, use_cache=True)
    finally:
        client.close()


# =====================================================================
# 下载
# =====================================================================
def _select_version(
    entry: TrainerEntry, versions: list[dict[str, Any]], version: Any
) -> dict[str, Any]:
    if version is None or str(version).strip() == "":
        return versions[0]
    wanted = str(version).strip().lower()
    wanted_bare = wanted[1:] if wanted.startswith("v") else wanted
    for item in versions:
        candidates = {
            str(item.get("version") or "").lower(),
            str(item.get("file_title") or "").lower(),
            str(item.get("download_url") or "").lower(),
        }
        bare = re.sub(r"^v", "", str(item.get("version") or "")).lower()
        if wanted in candidates or wanted_bare == bare:
            return item
        parsed = parse_version(str(item.get("file_title") or ""))
        if parsed and parsed == wanted_bare:
            return item
    available = ", ".join(
        f"{str(v.get('version') or '?')}（{v.get('file_date') or '?'}）" for v in versions
    )
    raise FlingSourceError(
        f"未找到版本 {version}；可用版本：{available or '无'}"
    )


def _safe_stem(file_title: str, slug: str) -> str:
    """下载文件名：仿旧版 ``Phantom_Blade_Zero_v1_0_Plus_36_Trainer.exe``。"""
    text = str(file_title or "").strip()
    text = re.sub(r"(?i)[-_. ]fling(?:\.(?:exe|zip|rar|7z))?$", "", text).strip()
    text = re.sub(r"(?i)\.(?:exe|zip|rar|7z)$", "", text)
    text = re.sub(r"[^0-9A-Za-z]+", "_", text).strip("_")
    if not text:
        text = re.sub(r"[^0-9A-Za-z]+", "_", str(slug or "")).strip("_") or "trainer"
    return text[:120]


def _ext_from_content(head: bytes, fallback: str) -> str:
    if head.startswith(b"MZ"):
        return ".exe"
    if head.startswith(b"PK\x03\x04") or head.startswith(b"PK\x05\x06"):
        return ".zip"
    if head.startswith(b"Rar!"):
        return ".rar"
    if head.startswith(b"7z\xbc\xaf\x27\x1c"):
        return ".7z"
    if fallback in _HTML_EXT:
        return fallback
    return ".exe"


def download(
    entry: TrainerEntry,
    dest_dir: str | Path,
    version: Any = None,
    config: Any = None,
    progress: Callable[[int, int], None] | None = None,
) -> dict:
    """下载官方修改器文件到 ``dest_dir``。

    返回 ``{"kind":"file","path","filename","size_bytes","sha256","url",
    "version","file_title","file_date","options"}``。
    失败时抛 :class:`FlingSourceError`（含中文说明与 HTTP 诊断信息）。
    """
    cfg = _get_config(config)
    log = get_logger("fling.source")
    dest = Path(dest_dir)
    if not str(dest).strip():
        raise FlingSourceError("没有指定下载目录")
    try:
        dest.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise FlingSourceError(f"无法创建下载目录 {dest}：{exc}") from exc

    page_info: dict[str, Any] = {}
    target: dict[str, Any] = {}
    old_error: HttpError | None = None
    for attempt in (1, 2):
        client = HttpClient(cfg)
        tmp_path: Path | None = None
        try:
            # 每次都重新抓详情页：确保 download token 新鲜，同时拿到 Cloudflare cookie
            page_info = _detail(entry, cfg, client, use_cache=False)
            versions = page_info.get("versions") or []
            if not versions:
                raise FlingSourceError(
                    f"详情页没有可下载的版本（{page_info.get('page_url')}）："
                    f"{page_info.get('notes') or ''}"
                )
            target = _select_version(entry, versions, version)
            download_url = str(target.get("download_url") or "")
            if not download_url:
                raise FlingSourceError("下载链接为空，无法下载")

            stem = _safe_stem(str(target.get("file_title") or ""), entry.slug)
            fallback_ext = _ext_from_file_title(str(target.get("file_title") or ""))
            tmp_path = dest / f".{stem}.part"
            log.info(
                "开始下载 %s（%s，%s）→ %s",
                entry.slug,
                target.get("file_title"),
                target.get("size"),
                dest,
            )
            info = client.download_file(
                download_url,
                tmp_path,
                referer=page_info.get("page_url"),
                timeout=client._timeout("download"),
                progress=progress,
            )
            ext = _ext_from_content(info.get("head") or b"", fallback_ext)
            final_path = dest / f"{stem}{ext}"
            try:
                os.replace(tmp_path, final_path)
            except OSError as exc:
                raise FlingSourceError(f"保存文件失败 {final_path}：{exc}") from exc
            log.info(
                "下载完成 %s：%d 字节 sha256=%s",
                final_path.name,
                info["size_bytes"],
                info["sha256"],
            )
            return {
                "kind": "file",
                "path": str(final_path),
                "filename": final_path.name,
                "size_bytes": int(info["size_bytes"]),
                "sha256": info["sha256"],
                "url": download_url,
                "version": str(target.get("version") or ""),
                "file_title": str(target.get("file_title") or ""),
                "file_date": str(target.get("file_date") or ""),
                "options": int(target.get("options") or 0),
            }
        except HttpError as exc:
            old_error = exc
            log.warning("下载失败（第 %d/2 次）：%s", attempt, exc.summary())
            if tmp_path is not None:
                try:
                    if tmp_path.exists():
                        tmp_path.unlink()
                except OSError:
                    pass
            if attempt == 1 and exc.kind in ("challenge", "http", "network"):
                time.sleep(0.8)
                continue  # 新建 Session + 重新抓详情页再来一次
            raise FlingSourceError(
                f"下载失败：{exc}；诊断信息：{exc.summary()}"
            ) from exc
        except FlingSourceError:
            if tmp_path is not None:
                try:
                    if tmp_path.exists():
                        tmp_path.unlink()
                except OSError:
                    pass
            raise
        finally:
            client.close()

    raise FlingSourceError(f"下载失败：{old_error}")  # pragma: no cover
