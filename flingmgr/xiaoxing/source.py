"""小幸修改器来源（xiaoxingjie.com）。

站点是 WordPress，数据全部来自 REST API：
    https://www.xiaoxingjie.com/wp-json/wp/v2/posts
文章正文（content.rendered）里同时有下载地址、更新日志与功能列表，
因此目录条目可以一次抓完，详情再单独取单篇文章。

对外契约（trainers.py / ui.py 依赖，签名不可更改）::

    catalog(refresh=False, config=None, progress=None) -> list[TrainerEntry]
    detail(entry, config=None) -> dict
    download(entry, dest_dir, version=None, config=None, progress=None) -> dict
    site_available(config=None) -> bool
"""

from __future__ import annotations

import hashlib
import html as html_lib
import os
import re
import time
import unicodedata
from pathlib import Path
from typing import Any, Callable
from urllib.parse import unquote, urlparse

from bs4 import BeautifulSoup

from ..config import Config
from ..logging_setup import get_logger
from ..models import TrainerEntry, parse_version, strip_trainer_noise
from ..cache import load_cache, page_cache_get, page_cache_put, save_cache
from .http import SITE_ROOT, HttpClient

LOG = get_logger("flingmgr.xiaoxing")

SOURCE = "xiaoxing"
SOURCE_LABEL = "小幸"

INDEX_CACHE = "xiaoxing_index.json"
POSTS_URL = f"{SITE_ROOT}/wp-json/wp/v2/posts"
CATEGORIES_URL = f"{SITE_ROOT}/wp-json/wp/v2/categories"
POST_FIELDS = "id,link,title,date,modified,content,excerpt,categories"
PER_PAGE = 100
MAX_PAGES = 20

# 标题过滤：只保留修改器文章，排除公告/教程/运行库。
_TITLE_FILTER = re.compile(r"修改器|trainer|チート", re.IGNORECASE)

_CJK = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
_ASCII_WORD = re.compile(r"[A-Za-z]{2,}")
_WS = re.compile(r"\s+")
_ZERO_WIDTH = re.compile(r"[\u200b\u200c\u200d\u200e\u200f\u2060\ufeff]")

# 分类 id → 名称（REST 抓不到时兜底；已实测：2 仙侠 / 8 奇幻 / 5 武侠 / 9 科幻 / 1 未分类）
FALLBACK_CATEGORIES: dict[int, str] = {
    1: "未分类",
    2: "仙侠",
    5: "武侠",
    8: "奇幻",
    9: "科幻",
}

# 下载链接识别
_DIRECT_EXT = re.compile(r"\.(zip|rar|7z|exe|tar|gz)(?:$|[?#])", re.IGNORECASE)
_SKIP_EXT = re.compile(r"\.(jpe?g|png|gif|webp|bmp|svg|ico|css|js)(?:$|[?#])", re.IGNORECASE)
_OTHER_HOSTS = (
    "share.weiyun.com",
    "weiyun.com",
    "1drv.ms",
    "onedrive.live.com",
    "drive.google.com",
    "mega.nz",
    "pan.quark.cn",
    "lanzou",
    "aliyundrive.com",
    "alipan.com",
    "115.com",
    "123pan.com",
    "ctfile.com",
    "caiyun.139.com",
)
_DOWNLOAD_LABEL = re.compile(
    r"下载|网盘|download|mediafire|baidu|百度|微云|onedrive|google|直链|备用|镜像|附件",
    re.IGNORECASE,
)
# 只排除明显不是下载链接的站外链接（作者微博、图片站等靠标签/扩展名过滤）
_SOCIAL_HOSTS = ("t.me", "discord.gg", "discord.com", "qq.com")

# 功能列表
_FEATURE_HEADER = re.compile(
    r"^(修改器功能|功能列表|修改器功能列表|功能|修改选项|options?"
    r"|trainer\s+features?|features?|あらゆる機能|チート機能|機能一覧)\s*[:：]?$",
    re.IGNORECASE,
)
_FEATURE_STOP = re.compile(
    r"^(english|常见问题|作者|基本功能|所有功能无效|杀软|版本不符|关闭杀软|"
    r"按下对应快捷键|修改器目前只有|说明|注意)\s*[:：]?",
    re.IGNORECASE,
)
_FEATURE_BAD = re.compile(r"^(修改器功能|功能列表|修改选项|english|download)", re.IGNORECASE)
_FEATURE_ITEM_BAD = re.compile(r"https?://|www\.|截图|作者|杀毒|白名单")
_FEATURE_HINT = re.compile(
    r"修改器功能|功能列表|trainer\s+features?|あらゆる機能|チート機能", re.IGNORECASE
)

# 更新日志行
_DATE_PREFIX = re.compile(r"^\s*(\d{4})\s*[/\-.]\s*(\d{1,2})\s*[/\-.]\s*(\d{1,2})")
# 无日期的纯版本行：必须以 V 开头，且后面跟冒号或“更新/新增/修正”等动词
_BARE_VERSION_LINE = re.compile(
    r"^\s*[vV]\s*\d+(?:\.\d+){0,3}\s*(?:[:：]|\s*(?:更新|新增|修正|修复|支持|发布|完善|优化|调整))"
)
_HYPHEN_GUARD = chr(0xE011)


DEFAULT_FILENAME = "xiaoxing_trainer.zip"


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------
def _soup(markup: str) -> BeautifulSoup:
    """用 lxml 解析，环境里没有 lxml 时退回 html.parser。"""
    try:
        return BeautifulSoup(markup or "", "lxml")
    except Exception:  # pragma: no cover - 正常环境不会走到
        return BeautifulSoup(markup or "", "html.parser")


def _plain(markup: str) -> str:
    text = _soup(markup).get_text(" ", strip=True)
    text = _ZERO_WIDTH.sub("", text).replace("\xa0", " ").replace("\u3000", " ")
    return _WS.sub(" ", text).strip()


def _text_lines(markup: str) -> list[str]:
    """把正文 HTML 转成保留换行的纯文本（<br> 与块级元素都算换行）。"""
    soup = _soup(markup)
    for br in soup.find_all("br"):
        br.replace_with("\n")
    text = soup.get_text("\n")
    text = _ZERO_WIDTH.sub("", text)
    text = text.replace("\xa0", " ").replace("\u3000", " ")
    lines: list[str] = []
    for line in text.splitlines():
        line = _WS.sub(" ", line).strip()
        if line:
            lines.append(line)
    return lines


def _post_title(post: dict[str, Any]) -> str:
    raw = str((post.get("title") or {}).get("rendered") or "")
    title = _plain(raw) or html_lib.unescape(raw)
    return _WS.sub(" ", title).strip()


def _post_excerpt(post: dict[str, Any]) -> str:
    raw = str((post.get("excerpt") or {}).get("rendered") or "")
    text = _plain(raw)
    text = re.sub(r"(…|\.\.\.)?\s*阅读全文\s*»?\s*$", "", text).strip()
    return text[:240]


def _numeric(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _notify(progress: Callable[..., Any] | None, done: int, total: int) -> None:
    """进度回调：兼容 progress(done, total) 与 progress(done) 两种写法。"""
    if not progress:
        return
    try:
        progress(done, total)
    except TypeError:
        try:
            progress(done)
        except Exception:  # pragma: no cover - UI 回调异常不能影响抓取
            pass
    except Exception:  # pragma: no cover
        pass


def _match_title(title: str) -> bool:
    return bool(_TITLE_FILTER.search(title or ""))


# ---------------------------------------------------------------------------
# 名称 / 版本
# ---------------------------------------------------------------------------
def _title_segments(title: str) -> list[str]:
    return [seg.strip() for seg in re.split(r"\s*/\s*", title or "") if seg.strip()]


_NUM_PLACEHOLDER = chr(0xE000)


def _mask_digits(text: str) -> tuple[str, list[str]]:
    """把纯数字临时替换掉，避免 strip_trainer_noise 的版本号规则误删游戏名里的数字。"""
    kept: list[str] = []

    def repl(match: re.Match[str]) -> str:
        kept.append(match.group(0))
        return _NUM_PLACEHOLDER + format(len(kept) - 1, "x") + _NUM_PLACEHOLDER

    return re.sub(r"\d+", repl, text), kept


def _unmask_digits(text: str, kept: list[str]) -> str:
    for idx, value in enumerate(kept):
        text = text.replace(_NUM_PLACEHOLDER + format(idx, "x") + _NUM_PLACEHOLDER, value)
    return text


def _clean_game_name(segment: str) -> str:
    """从中文标题段里还原游戏名（保留名内的数字，如“赛博朋克2077”）。"""
    if not segment:
        return ""
    text = unicodedata.normalize("NFKC", segment)
    # 先去掉明确的版本号（带 V 前缀，或带点号的数字组），再屏蔽剩余数字。
    text = re.sub(r"[vV]\s*\d+(?:\.\d+){0,3}", " ", text)
    text = re.sub(r"\d+(?:\.\d+){1,3}", " ", text)
    # 保护名字内部的连字符（如“最终幻想13-3”），strip_trainer_noise 会把 - 当噪声删掉
    text = re.sub(
        r"(?<=[0-9A-Za-z\u4e00-\u9fff])-(?=[0-9A-Za-z\u4e00-\u9fff])",
        _HYPHEN_GUARD,
        text,
    )
    text, kept = _mask_digits(text)
    text = strip_trainer_noise(text)
    text = _unmask_digits(text, kept)
    text = text.replace(_HYPHEN_GUARD, "-")
    # strip_trainer_noise 没覆盖到的中文噪声词
    text = re.sub(r"(辅助器|修改工具|修改师|全功能|全版本|多功能|チート)", " ", text)
    text = re.sub(r"[一二三四五六七八九十百千两]+\s*项", " ", text)
    text = re.sub(r"（\s*）|\(\s*\)", " ", text)
    text = _WS.sub(" ", text).strip(" -_/|:：，,。、")
    return text


def _clean_english_name(segment: str) -> str:
    """英文名：去掉 Trainer / Cheat Table / English Version 字样与版本号。"""
    if not segment:
        return ""
    text = unicodedata.normalize("NFKC", segment)
    text = re.sub(r"[vV]\s*\d+(?:\.\d+){0,3}", " ", text)
    text = re.sub(r"\b\d+(?:\.\d+){1,3}\b", " ", text)
    text = re.sub(r"\b(?:trainer|cheat\s*table|mod\s*menu)\b", " ", text, flags=re.IGNORECASE)
    text = re.sub(r"\benglish\s+version\b", " ", text, flags=re.IGNORECASE)
    text = re.sub(r"\b(?:plus|v)\b", " ", text, flags=re.IGNORECASE)
    text = _WS.sub(" ", text).strip(" -_/|:：,.")
    return text


def _title_en(title: str) -> str:
    """标题里 “ / ” 之后（或纯英文标题本身）的英文名。"""
    segments = _title_segments(title)
    if len(segments) > 1:
        for seg in reversed(segments[1:]):
            if _CJK.search(seg):
                continue
            if len(_ASCII_WORD.findall(seg)) >= 1:
                cleaned = _clean_english_name(seg)
                if cleaned:
                    return cleaned
        return ""
    if not _CJK.search(title or "") and _ASCII_WORD.search(title or ""):
        return _clean_english_name(title)
    return ""


def _game_name(title: str, title_en: str) -> tuple[str, str]:
    """返回 (中文游戏名, 英文游戏名)。"""
    segments = _title_segments(title)
    for seg in segments:
        if _CJK.search(seg):
            name = _clean_game_name(seg)
            if name:
                return name, title_en
    english = title_en or _clean_english_name(title)
    return english, english


# ---------------------------------------------------------------------------
# 下载链接解析
# ---------------------------------------------------------------------------
def _classify_url(href: str) -> str:
    href = (href or "").strip()
    if not href or href.startswith(("#", "javascript:", "mailto:")):
        return ""
    try:
        parsed = urlparse(href)
    except ValueError:
        return ""
    if parsed.scheme not in ("http", "https"):
        return ""
    host = (parsed.netloc or "").lower().split(":")[0]
    if "pan.baidu.com" in host or "yun.baidu.com" in host:
        return "pan"
    if host == "mediafire.com" or host.endswith(".mediafire.com"):
        return "mediafire"
    if _DIRECT_EXT.search(parsed.path or "") or _DIRECT_EXT.search(href):
        return "direct"
    if any(token in host for token in _OTHER_HOSTS):
        return "other"
    return ""


def _default_label(kind: str, href: str) -> str:
    if kind == "pan":
        return "百度网盘"
    if kind == "mediafire":
        return "MediaFire"
    if kind == "direct":
        name = unquote(os.path.basename(urlparse(href).path or ""))
        return name or "直接下载"
    return "下载"


def _clean_label(text: str, href: str, kind: str) -> str:
    text = _ZERO_WIDTH.sub("", text or "").replace("\xa0", " ").replace("\u3000", " ")
    text = _WS.sub(" ", text).strip()
    # 去掉“1.”“2、”“(3)”这类前导序号
    text = re.sub(r"^[\s(\[（【]*\d+\s*[.、．)）\]】]?\s*", "", text)
    text = re.sub(r"^[一二三四五六七八九十]+\s*[.、．)）]?\s*", "", text)
    text = text.strip(" :：-—|")
    if not text:
        return _default_label(kind, href)
    return text[:60]


def _parse_downloads(soup: BeautifulSoup) -> list[dict[str, str]]:
    """解析正文里的下载地址，按出现顺序去重。

    返回 ``[{"label", "url", "kind"}]``，kind 为 pan / mediafire / direct / other。
    """
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    for anchor in soup.find_all("a", href=True):
        href = str(anchor.get("href") or "").strip()
        if not href or _SKIP_EXT.search(href):
            continue
        kind = _classify_url(href)
        label_text = anchor.get_text(" ", strip=True)
        if not kind:
            # 未知域名：只有“下载”上下文或标签明确时才当作其他下载方式
            context = ""
            parent = anchor.parent
            if parent is not None:
                context = parent.get_text(" ", strip=True)[:200]
            if not (_DOWNLOAD_LABEL.search(label_text or "") or "下载地址" in context):
                continue
            host = (urlparse(href).netloc or "").lower()
            if any(token in host for token in _SOCIAL_HOSTS):
                continue
            if "xiaoxingjie.com" in host:
                continue
            kind = "other"
        key = href.lower()
        if key in seen:
            continue
        seen.add(key)
        out.append(
            {
                "label": _clean_label(label_text, href, kind),
                "url": href,
                "kind": kind,
            }
        )
        if len(out) >= 12:
            break
    return out


# ---------------------------------------------------------------------------
# 功能列表
# ---------------------------------------------------------------------------
def _split_feature_line(line: str) -> list[str]:
    """把一行功能拆成单项。

    站点有三种排版：
    * 代码块里的两列（2+ 空格分隔）：``无限生命(Alt+1)      无限耐力(Alt+2)``
    * 普通段落里的单空格两列：``无限生命(Alt+1) 无限魔力(Alt+2)``
    * 顿号连写：``全局加速、子弹时间、修改金钱``
    """
    text = line.replace("\xa0", " ").replace("\u3000", " ")
    chunks = [chunk.strip() for chunk in re.split(r"\s{2,}|\t+|、", text) if chunk.strip()]
    items: list[str] = []
    for chunk in chunks:
        if re.search(r"[)）]\s+\S", chunk):
            items.extend(
                part.strip() for part in re.split(r"(?<=[)）])\s+", chunk) if part.strip()
            )
        else:
            items.append(chunk)
    return items


def _clean_feature_item(item: str) -> str:
    item = _ZERO_WIDTH.sub("", item or "").replace("\xa0", " ").replace("\u3000", " ")
    item = _WS.sub(" ", item).strip(" -_/|·•:：,，、。")
    if not item or _FEATURE_BAD.match(item) or _FEATURE_ITEM_BAD.search(item):
        return ""
    if len(item) > 40:
        return ""
    return item


def _parse_features_from_text(text: str) -> list[str]:
    features: list[str] = []
    seen: set[str] = set()
    started = False
    for raw in (text or "").splitlines():
        raw = _ZERO_WIDTH.sub("", raw).replace("\xa0", " ").replace("\u3000", " ")
        collapsed = _WS.sub(" ", raw).strip()
        if not collapsed:
            continue
        if _FEATURE_STOP.match(collapsed) and started:
            break
        if _FEATURE_HEADER.match(collapsed) or collapsed.startswith("修改器功能截图"):
            started = True
            continue
        if not started:
            # 有些文章没有“修改器功能：”这一行，只要出现该关键词也视作开始
            if "修改器功能" in collapsed:
                started = True
            continue
        for item in _split_feature_line(raw):
            item = _clean_feature_item(item)
            if not item or item in seen:
                continue
            seen.add(item)
            features.append(item)
            if len(features) >= 150:
                return features
    return features


def _parse_features_from_soup(soup: BeautifulSoup) -> list[str]:
    for pre in soup.find_all("pre"):
        text = pre.get_text("\n")
        if _FEATURE_HINT.search(text):
            features = _parse_features_from_text(text)
            if features:
                return features
    for code in soup.find_all("code"):
        text = code.get_text("\n")
        if _FEATURE_HINT.search(text):
            features = _parse_features_from_text(text)
            if features:
                return features
    # 兜底：正文里直接写了“修改器功能：/Trainer Features：”的情况
    plain = soup.get_text("\n")
    if _FEATURE_HINT.search(plain):
        return _parse_features_from_text(plain)
    return []


def _parse_features(markup: str) -> list[str]:
    """解析功能列表（优先 ``pre`` 代码块，其次全文兜底）。"""
    return _parse_features_from_soup(_soup(markup))


# ---------------------------------------------------------------------------
# 更新日志
# ---------------------------------------------------------------------------
def _normalize_date(year: str, month: str, day: str) -> str:
    try:
        return f"{int(year):04d}-{int(month):02d}-{int(day):02d}"
    except ValueError:
        return ""


def _parse_versions(markup: str, downloads: list[dict[str, str]] | None = None) -> list[dict[str, Any]]:
    """从正文更新日志里解析版本记录，最新在前。

    行格式样例：
        2026/08/28 v1.7.0：新增丹药buff无限时间...
        2023/08/05 ：修正一些瑕疵
        v1.7.0：新增...
    """
    download_list = [dict(item) for item in (downloads or [])]
    versions: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()
    for line in _text_lines(markup):
        date = ""
        rest = line
        match = _DATE_PREFIX.match(line)
        if match:
            date = _normalize_date(*match.groups())
            rest = line[match.end():]
        elif not _BARE_VERSION_LINE.match(line):
            # 没有日期、也不是以 V1.2.3 开头的行，不可能是更新日志
            continue
        rest = rest.lstrip(" ：:、-—|")
        version = parse_version(rest)
        if not date and not version:
            continue
        if version:
            rest = re.sub(r"^[vV]\s*\d+(?:\.\d+){0,3}\s*[:：]?\s*", "", rest).strip()
        notes = _WS.sub(" ", rest).strip(" ：:、-—|")
        notes = re.sub(r"^(?:更新|发布)\s*[:：]\s*", "", notes)
        key = (date, version, notes)
        if key in seen:
            continue
        seen.add(key)
        versions.append(
            {
                "version": version,
                "date": date,
                "notes": notes,
                "downloads": [dict(item) for item in download_list],
            }
        )
        if len(versions) >= 200:
            break
    # 最新在前：按日期倒序（同日期保持原文顺序）
    versions.sort(key=lambda item: item.get("date") or "", reverse=True)
    return versions


# ---------------------------------------------------------------------------
# 站点抓取
# ---------------------------------------------------------------------------
def _fetch_categories(client: HttpClient) -> dict[int, str]:
    try:
        data = client.get_json(f"{CATEGORIES_URL}?per_page=100&_fields=id,name")
    except Exception as exc:
        LOG.warning("小幸分类列表抓取失败，使用内置映射：%s", exc)
        return dict(FALLBACK_CATEGORIES)
    mapping: dict[int, str] = {}
    if isinstance(data, list):
        for item in data:
            if not isinstance(item, dict):
                continue
            cid = _numeric(item.get("id"))
            name = _plain(str(item.get("name") or ""))
            if cid and name:
                mapping[cid] = name
    return mapping or dict(FALLBACK_CATEGORIES)


def _fetch_posts(client: HttpClient, progress: Callable[..., Any] | None = None) -> list[dict[str, Any]]:
    posts: list[dict[str, Any]] = []
    total = 0
    page = 1
    while page <= MAX_PAGES:
        url = f"{POSTS_URL}?per_page={PER_PAGE}&page={page}&_fields={POST_FIELDS}"
        resp = client.get(url)
        status = resp.status_code
        if status != 200:
            resp.close()
            if page == 1:
                raise RuntimeError(f"小幸 REST API 返回 HTTP {status}")
            LOG.warning("小幸 REST API 第 %d 页返回 HTTP %d，停止翻页", page, status)
            break
        try:
            chunk = resp.json()
        except ValueError as exc:
            resp.close()
            if page == 1:
                raise RuntimeError(f"小幸 REST API 返回的不是 JSON：{exc}") from exc
            LOG.warning("小幸 REST API 第 %d 页 JSON 解析失败：%s", page, exc)
            break
        header_total = _numeric(resp.headers.get("X-WP-Total"))
        if header_total:
            total = header_total
        resp.close()
        if not isinstance(chunk, list):
            if page == 1:
                raise RuntimeError("小幸 REST API 返回格式异常（不是数组）")
            break
        posts.extend(item for item in chunk if isinstance(item, dict))
        _notify(progress, len(posts), total or len(posts))
        if len(chunk) < PER_PAGE or (total and len(posts) >= total):
            break
        page += 1
    return posts


def _entry_from_post(post: dict[str, Any], categories: dict[int, str]) -> TrainerEntry | None:
    post_id = _numeric(post.get("id"))
    if post_id <= 0:
        return None
    title = _post_title(post)
    if not title:
        return None
    content_html = str((post.get("content") or {}).get("rendered") or "")
    soup = _soup(content_html)
    downloads = _parse_downloads(soup)
    features = _parse_features_from_soup(soup)
    versions = _parse_versions(content_html, downloads)
    title_en = _title_en(title)
    game_name, game_name_en = _game_name(title, title_en)
    version = parse_version(title)
    if not version and versions:
        version = str(versions[0].get("version") or "")
    category_ids = [_numeric(cid) for cid in (post.get("categories") or []) if _numeric(cid)]
    category_names = [categories.get(cid, str(cid)) for cid in category_ids]
    modified = str(post.get("modified") or post.get("date") or "")
    file_date = modified[:10].replace("/", "-")
    extra: dict[str, Any] = {
        "post_id": post_id,
        "game_name": game_name,
        "game_name_en": game_name_en,
        "categories": category_names,
        "downloads": downloads,
        "updated": modified[:16].replace("T", " "),
        "excerpt": _post_excerpt(post),
    }
    return TrainerEntry(
        source=SOURCE,
        slug=str(post_id),
        url=str(post.get("link") or ""),
        title=title,
        title_en=title_en,
        version=version,
        file_date=file_date,
        options=len(features),
        extra=extra,
    )


def _entries_from_cache(data: dict[str, Any]) -> list[TrainerEntry]:
    entries: list[TrainerEntry] = []
    for raw in data.get("entries") or []:
        if not isinstance(raw, dict):
            continue
        try:
            entries.append(TrainerEntry.from_dict(raw))
        except (TypeError, ValueError):
            continue
    return entries


def _sort_entries(entries: list[TrainerEntry]) -> list[TrainerEntry]:
    def key(entry: TrainerEntry) -> tuple[str, int]:
        return (entry.file_date or "", _numeric(entry.slug))

    return sorted(entries, key=key, reverse=True)


# ---------------------------------------------------------------------------
# 公开 API：catalog
# ---------------------------------------------------------------------------
def catalog(
    refresh: bool = False,
    config: Config | None = None,
    progress: Callable[..., Any] | None = None,
) -> list[TrainerEntry]:
    """抓取小幸修改器目录（带缓存与离线回退）。"""
    cfg = config or Config.load()
    try:
        ttl = float(cfg.get("index_cache_hours") or 24)
    except (TypeError, ValueError):
        ttl = 24.0

    if not refresh:
        cached = load_cache(INDEX_CACHE, ttl)
        if cached is not None:
            entries = _entries_from_cache(cached)
            if entries:
                LOG.info("小幸目录命中缓存：%d 条", len(entries))
                _notify(progress, len(entries), len(entries))
                return entries

    client = HttpClient(cfg)
    try:
        categories = _fetch_categories(client)
        posts = _fetch_posts(client, progress)
        if not posts:
            raise RuntimeError("小幸 REST API 没有返回任何文章")
        entries: list[TrainerEntry] = []
        for post in posts:
            title = _post_title(post)
            if not _match_title(title):
                continue
            entry = _entry_from_post(post, categories)
            if entry is not None:
                entries.append(entry)
        entries = _sort_entries(entries)
        save_cache(
            INDEX_CACHE,
            {
                "entries": [entry.to_dict() for entry in entries],
                "categories": {str(cid): name for cid, name in categories.items()},
                "total_posts": len(posts),
                "site": SITE_ROOT,
            },
        )
        LOG.info("小幸目录抓取完成：REST %d 篇，过滤后 %d 条", len(posts), len(entries))
        return entries
    except Exception as exc:
        LOG.error("小幸目录抓取失败：%s", exc)
        stale = load_cache(INDEX_CACHE, None)
        if stale is not None:
            entries = _entries_from_cache(stale)
            if entries:
                LOG.warning(
                    "小幸目录已回退到过期缓存（%s，%d 条）",
                    stale.get("fetched") or "-",
                    len(entries),
                )
                return entries
        LOG.warning("小幸目录既没有网络也没有可用缓存，返回空列表")
        return []
    finally:
        client.close()


# ---------------------------------------------------------------------------
# 公开 API：detail
# ---------------------------------------------------------------------------
def _post_id_of(entry: TrainerEntry) -> str:
    extra = getattr(entry, "extra", None) or {}
    value = extra.get("post_id") or getattr(entry, "slug", "") or ""
    return str(value).strip()


def _load_post_content(entry: TrainerEntry, cfg: Config) -> str:
    """取单篇文章正文：先看页面缓存，再走 REST 单篇接口。"""
    slug = _post_id_of(entry)
    if not slug:
        return ""
    try:
        ttl = float(cfg.get("page_cache_hours") or 12)
    except (TypeError, ValueError):
        ttl = 12.0
    cached = page_cache_get(slug, ttl)
    if cached and cached.get("content"):
        return str(cached.get("content") or "")
    client = HttpClient(cfg)
    try:
        url = f"{POSTS_URL}/{slug}?_fields=id,link,title,modified,content"
        resp = client.get(url, retries=2)
        status = resp.status_code
        if status != 200:
            resp.close()
            LOG.warning("小幸详情抓取失败（post %s）：HTTP %d", slug, status)
            return ""
        data = resp.json()
        resp.close()
        if not isinstance(data, dict):
            LOG.warning("小幸详情返回格式异常（post %s）", slug)
            return ""
        content = str((data.get("content") or {}).get("rendered") or "")
        page_cache_put(
            slug,
            {
                "content": content,
                "title": _post_title(data),
                "link": str(data.get("link") or ""),
                "modified": str(data.get("modified") or ""),
            },
        )
        return content
    except Exception as exc:
        LOG.warning("小幸详情抓取失败（post %s）：%s", slug, exc)
        return ""
    finally:
        client.close()


_DOWNLOAD_TEXT = re.compile(
    r"^[\s\d一二三四五六七八九十.、)）]*"
    r"(百度网盘|mediafire|腾讯微云|onedrive|微软云盘|新浪微盘|谷歌云盘|夸克|阿里云盘|下载地址|直接下载)",
    re.IGNORECASE,
)


def _intro_text(markup: str) -> str:
    """摘要：正文第一段（下载地址之前）的纯文本。"""
    soup = _soup(markup)
    for tag in soup.find_all(["script", "style", "figure", "img", "a"]):
        tag.decompose()
    first_hr = soup.find("hr")
    if first_hr is not None:
        node = first_hr
        while node is not None:
            nxt = node.next_sibling
            if hasattr(node, "decompose"):
                node.decompose()
            node = nxt
    picked: list[str] = []
    for line in _text_lines(str(soup)):
        if _DATE_PREFIX.match(line):
            break
        if _FEATURE_HEADER.match(line) or _FEATURE_STOP.match(line):
            break
        if "下载地址" in line or "Download" in line:
            continue
        if _DOWNLOAD_TEXT.match(line):
            continue
        picked.append(line)
        if len(" ".join(picked)) >= 300:
            break
    return " ".join(picked)[:400]


def _file_title_from_url(url: str) -> str:
    """从下载 URL 里取文件名（MediaFire 的 URL 以 /file 结尾）。"""
    try:
        path = unquote(urlparse(url).path or "")
    except ValueError:
        return ""
    parts = [part for part in path.split("/") if part]
    while parts and parts[-1].lower() in ("file", "download", "view"):
        parts.pop()
    if not parts:
        return ""
    name = parts[-1]
    if "." not in name or len(name) > 160:
        return ""
    return name


def _download_file_title(downloads: list[dict[str, str]]) -> str:
    for kind in ("mediafire", "direct", "other"):
        for item in downloads or []:
            if item.get("kind") != kind:
                continue
            name = _file_title_from_url(item.get("url") or "")
            if name:
                return name
    return ""


def _enrich_versions(
    versions: list[dict[str, Any]],
    downloads: list[dict[str, str]],
    entry: TrainerEntry,
) -> list[dict[str, Any]]:
    """给版本记录补齐 UI 需要的 file_title / file_date / size 字段。

    ui.py 的版本列表读取 version/file_title/file_date/size；
    trainers.check_update 读取 version/file_date/file_title。
    站点只发布最新版的下载链接，旧版本没有真实文件名，用合成名占位。
    """
    file_name = _download_file_title(downloads)
    extra = getattr(entry, "extra", None) or {}
    game_name = str(extra.get("game_name") or getattr(entry, "game_name", "") or "修改器")
    latest_version = str(getattr(entry, "version", "") or "")
    first = True
    enriched: list[dict[str, Any]] = []
    for version in versions:
        row = dict(version)
        version_no = str(row.get("version") or "")
        row["file_date"] = str(row.get("date") or "")
        if file_name and (first or (version_no and version_no == latest_version)):
            row["file_title"] = file_name
        elif version_no:
            row["file_title"] = f"{game_name} V{version_no}"
        elif row.get("date"):
            row["file_title"] = f"{game_name} {row['date']}"
        else:
            row["file_title"] = file_name or game_name
        row.setdefault("size", 0)
        enriched.append(row)
        first = False
    return enriched


def _enrich_result(result: dict[str, Any], entry: TrainerEntry) -> dict[str, Any]:
    """download() 的返回补充 trainers.install() 会读取的字段。"""
    if result.get("kind") != "file":
        return result
    result.setdefault("file_title", str(result.get("filename") or ""))
    result.setdefault("file_date", str(getattr(entry, "file_date", "") or ""))
    result.setdefault("options", int(getattr(entry, "options", 0) or 0))
    return result


def detail(entry: TrainerEntry, config: Config | None = None) -> dict[str, Any]:
    """解析一篇文章的版本日志 / 功能列表 / 摘要。"""
    cfg = config or Config.load()
    page_url = str(getattr(entry, "url", "") or "")
    excerpt = str((getattr(entry, "extra", None) or {}).get("excerpt") or "")
    result: dict[str, Any] = {
        "versions": [],
        "page_url": page_url,
        "features": [],
        "notes": excerpt,
    }
    if entry is None:
        return result
    content = _load_post_content(entry, cfg)
    if not content:
        LOG.warning("小幸详情没有正文内容（%s），返回条目自带摘要", page_url or _post_id_of(entry))
        return result
    downloads = _parse_downloads(_soup(content))
    versions = _parse_versions(content, downloads)
    versions = _enrich_versions(versions, downloads, entry)
    features = _parse_features(content)
    notes = _intro_text(content) or excerpt
    result.update(
        {
            "versions": versions,
            "page_url": page_url,
            "features": features[:20],
            "notes": notes,
        }
    )
    LOG.info(
        "小幸详情解析完成：%s（版本 %d 条，功能 %d 条）",
        page_url or _post_id_of(entry),
        len(versions),
        len(features),
    )
    return result


# ---------------------------------------------------------------------------
# 公开 API：download
# ---------------------------------------------------------------------------
def _entry_downloads(entry: TrainerEntry) -> list[dict[str, str]]:
    raw = (getattr(entry, "extra", None) or {}).get("downloads") or []
    out: list[dict[str, str]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        url = str(item.get("url") or "").strip()
        if not url:
            continue
        kind = str(item.get("kind") or "").strip() or _classify_url(url) or "other"
        out.append({"label": str(item.get("label") or ""), "url": url, "kind": kind})
    return out


def _manual_result(url: str, message: str, reason: str = "", status: int = 0) -> dict[str, Any]:
    result: dict[str, Any] = {
        "kind": "manual",
        "url": url,
        "open_url": url,
        "message": message,
    }
    if reason:
        result["reason"] = reason
    if status:
        result["http_status"] = status
    return result


def _manual_from(downloads: list[dict[str, str]], page_url: str, reason: str = "", status: int = 0) -> dict[str, Any]:
    mediafire = next((d for d in downloads if d["kind"] == "mediafire"), None)
    pan = next((d for d in downloads if d["kind"] == "pan"), None)
    direct = next((d for d in downloads if d["kind"] == "direct"), None)
    if mediafire is not None:
        target = mediafire["url"]
        message = "MediaFire 直链解析失败，请打开链接手动下载"
    elif pan is not None:
        target = pan["url"]
        message = "该修改器只提供百度网盘链接，请打开链接手动下载（可能需要网盘客户端）"
    elif direct is not None:
        target = direct["url"]
        message = "直接下载失败，请打开链接手动下载"
    elif downloads:
        target = downloads[0]["url"]
        message = "未能下载修改器文件，请打开链接手动下载"
    else:
        target = page_url
        message = "这篇文章没有可用的下载链接，请打开页面查看"
    if not target:
        target = page_url
    return _manual_result(target, message, reason=reason, status=status)


def _filename_from_disposition(value: str) -> str:
    if not value:
        return ""
    match = re.search(r"filename\*\s*=\s*(?:UTF-8''|utf-8'')?([^;]+)", value, re.IGNORECASE)
    if match:
        name = unquote(match.group(1).strip().strip('"'))
        if name:
            return name
    match = re.search(r'filename\s*=\s*"([^"]+)"', value, re.IGNORECASE)
    if match:
        return match.group(1).strip()
    match = re.search(r"filename\s*=\s*([^;]+)", value, re.IGNORECASE)
    if match:
        return unquote(match.group(1).strip().strip('"'))
    return ""


def _safe_filename(name: str) -> str:
    name = unquote(name or "").replace("\x00", "")
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name)
    name = name.strip(" .")
    if not name:
        return DEFAULT_FILENAME
    if len(name) > 150:
        stem, dot, suffix = name.rpartition(".")
        if dot and len(suffix) <= 10:
            name = stem[:140] + "." + suffix
        else:
            name = name[:150]
    return name


def _unique_path(directory: Path, filename: str) -> Path:
    target = directory / filename
    if not target.exists():
        return target
    stem, dot, suffix = filename.rpartition(".")
    base = stem if dot else filename
    suffix = "." + suffix if dot else ""
    for index in range(1, 500):
        candidate = directory / f"{base} ({index}){suffix}"
        if not candidate.exists():
            return candidate
    return directory / f"{base}-{int(time.time())}{suffix}"


def _mediafire_direct_link(page_html: str) -> str:
    soup = _soup(page_html)
    button = soup.find(id="downloadButton")
    if button is not None:
        href = str(button.get("href") or "").strip()
        if href.startswith("http"):
            return href
    match = re.search(
        r"""href=["'](https://download[^"']*mediafire\.com/[^"']+)["']""", page_html, re.IGNORECASE
    )
    if match:
        return html_lib.unescape(match.group(1))
    match = re.search(r"""https://download[^"'\s<>]+""", page_html)
    if match:
        return html_lib.unescape(match.group(0))
    return ""


def _stream_download(
    client: HttpClient,
    url: str,
    referer: str,
    dest_dir: Path,
    version: str,
    progress: Callable[..., Any] | None,
) -> dict[str, Any] | None:
    headers = {"Referer": referer} if referer else None
    timeout = max(client.timeout, 120.0)
    try:
        resp = client.get(url, stream=True, headers=headers, timeout=timeout, retries=2)
    except Exception as exc:
        LOG.warning("小幸文件下载请求失败：%s", exc)
        return None
    try:
        if resp.status_code != 200:
            LOG.warning("小幸文件下载返回 HTTP %d：%s", resp.status_code, url)
            return None
        total = _numeric(resp.headers.get("Content-Length"))
        disposition = str(resp.headers.get("Content-Disposition") or "")
        filename = _filename_from_disposition(disposition)
        if not filename:
            filename = os.path.basename(unquote(urlparse(resp.url or url).path or ""))
        filename = _safe_filename(filename)
        dest_dir.mkdir(parents=True, exist_ok=True)
        target = _unique_path(dest_dir, filename)
        temp = target.with_suffix(target.suffix + ".part")
        digest = hashlib.sha256()
        written = 0
        try:
            with open(temp, "wb") as handle:
                for chunk in resp.iter_content(131072):
                    if not chunk:
                        continue
                    handle.write(chunk)
                    digest.update(chunk)
                    written += len(chunk)
                    _notify(progress, written, total)
            if total and written != total:
                raise IOError(f"下载不完整：{written}/{total} 字节")
            if written <= 0:
                raise IOError("下载内容为空")
            os.replace(temp, target)
        except Exception:
            try:
                if temp.exists():
                    temp.unlink()
            except OSError:
                pass
            raise
    except Exception as exc:
        LOG.warning("小幸文件下载中断：%s", exc)
        return None
    finally:
        try:
            resp.close()
        except Exception:  # pragma: no cover
            pass
    LOG.info("小幸修改器下载完成：%s（%d 字节）", target, written)
    return {
        "kind": "file",
        "path": str(target),
        "filename": target.name,
        "size_bytes": written,
        "sha256": digest.hexdigest(),
        "url": url,
        "version": version,
    }


def _download_mediafire(
    client: HttpClient,
    page_url: str,
    dest_dir: Path,
    version: str,
    progress: Callable[..., Any] | None,
) -> dict[str, Any] | None:
    try:
        resp = client.get(page_url, retries=2)
    except Exception as exc:
        LOG.warning("小幸 MediaFire 页面请求失败：%s", exc)
        return None
    status = resp.status_code
    if status != 200:
        resp.close()
        LOG.warning("小幸 MediaFire 页面返回 HTTP %d：%s", status, page_url)
        return None
    page_html = resp.text
    resp.close()
    direct = _mediafire_direct_link(page_html)
    if not direct:
        if "no longer available" in page_html or "File Removed" in page_html:
            LOG.warning("小幸 MediaFire 文件已被删除：%s", page_url)
        else:
            LOG.warning("小幸 MediaFire 页面没有解析到直链：%s", page_url)
        return None
    LOG.info("小幸 MediaFire 直链解析成功：%s", direct[:120])
    return _stream_download(client, direct, page_url, dest_dir, version, progress)


def download(
    entry: TrainerEntry,
    dest_dir: str | os.PathLike[str] | None,
    version: str | None = None,
    config: Config | None = None,
    progress: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """下载修改器。优先 MediaFire 直链；只有网盘或直链解析失败时返回 manual。

    本函数不抛异常，失败信息通过返回值里的 ``message`` / ``reason`` 表达。
    """
    cfg = config or Config.load()
    try:
        dest = Path(dest_dir) if dest_dir else cfg.trainer_root()
    except (TypeError, ValueError):
        dest = cfg.trainer_root()
    current_version = str(version or getattr(entry, "version", "") or "")
    downloads = _entry_downloads(entry)
    page_url = str(getattr(entry, "url", "") or "")

    mediafire = next((item for item in downloads if item["kind"] == "mediafire"), None)
    direct = next((item for item in downloads if item["kind"] == "direct"), None)
    if not downloads:
        message = "该条目没有下载链接（可能是合集/公告页），请打开页面手动下载"
        return _manual_result(page_url, message, reason="no_downloads")

    client = HttpClient(cfg)
    try:
        if mediafire is not None:
            result = _download_mediafire(
                client, mediafire["url"], dest, current_version, progress
            )
            if result is not None:
                return _enrich_result(result, entry)
            LOG.warning("小幸 MediaFire 下载失败，尝试其他方式：%s", mediafire["url"])
        if direct is not None:
            result = _stream_download(
                client, direct["url"], page_url, dest, current_version, progress
            )
            if result is not None:
                return _enrich_result(result, entry)
            LOG.warning("小幸直接下载失败：%s", direct["url"])
        return _manual_from(
            downloads,
            page_url,
            reason="mediafire_failed" if mediafire is not None else "no_direct_link",
        )
    except Exception as exc:  # pragma: no cover - 兜底，界面不能因为下载崩溃
        LOG.error("小幸下载出现异常：%s", exc)
        return _manual_from(downloads, page_url, reason=str(exc))
    finally:
        client.close()


# ---------------------------------------------------------------------------
# 公开 API：site_available
# ---------------------------------------------------------------------------
def site_available(config: Config | None = None) -> bool:
    """探测小幸站点 REST API 是否可用（短超时，不阻塞 UI）。"""
    cfg = config or Config.load()
    client = HttpClient(cfg)
    try:
        resp = client.get(
            f"{POSTS_URL}?per_page=1&_fields=id",
            timeout=min(client.timeout, 10.0),
            retries=1,
        )
        status = resp.status_code
        resp.close()
        if status != 200:
            LOG.warning("小幸站点不可用：HTTP %d", status)
            return False
        LOG.info("小幸站点可用")
        return True
    except Exception as exc:
        LOG.warning("小幸站点不可用：%s", exc)
        return False
    finally:
        client.close()
