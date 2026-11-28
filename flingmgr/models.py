"""数据模型、名称归一化、版本解析。

Game 表示一个游戏（本机已安装或库内未安装）；
TrainerEntry 表示两个修改器站点上的一条修改器条目。
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any, Iterable

PLATFORM_LABELS = {
    "steam": "Steam",
    "epic": "Epic",
    "gog": "GOG",
    "manual": "自定义",
}
PLATFORM_ORDER = ["steam", "epic", "gog", "manual"]

SOURCE_LABELS = {"fling": "风灵月影", "xiaoxing": "小幸"}
SOURCE_ORDER = ["fling", "xiaoxing"]

_TRADEMARK = re.compile(r"[\u2122\u00ae\u00a9]")
_NON_WORD = re.compile(r"[^0-9a-z\u4e00-\u9fff]+")
_DIGITS = re.compile(r"\d+")

_ROMAN = {
    "i": 1, "ii": 2, "iii": 3, "iv": 4, "v": 5, "vi": 6,
    "vii": 7, "viii": 8, "ix": 9, "x": 10, "xi": 11, "xii": 12,
}

# 版本/版次词：比较时视为可忽略（但数字必须一致）
EDITION_WORDS = {
    "remastered", "remaster", "remake", "definitive", "edition", "complete",
    "goty", "game", "of", "the", "year", "enhanced", "special", "deluxe",
    "ultimate", "intergrade", "hd", "directors", "director", "cut", "collection",
    "anthology", "legacy", "anniversary", "gold", "premium", "standard",
}

_TRAINER_NOISE = re.compile(
    r"(多功能)?修改器|修改工具|trainer|cheat\s*table"
    r"|\bv\s*\d+(?:\.\d+){1,3}\b|\bplus\s*\d+\b|\b\d+\s*plus\b|[-_/|]",
    re.IGNORECASE,
)
# 站点标题常用 "中文名  /  English Name" 的形式，取斜杠前的中文部分
_SLASH_SPLIT = re.compile(r"\s{1,}/\s{1,}")


@lru_cache(maxsize=32768)
def normalize(name: str) -> str:
    """小写 + 去商标 + & → and + 非字母数字/CJK 变空格。"""
    if not name:
        return ""
    s = unicodedata.normalize("NFKC", str(name)).lower()
    s = _TRADEMARK.sub("", s)
    s = s.replace("&", " and ")
    s = _NON_WORD.sub(" ", s)
    return " ".join(s.split())


@lru_cache(maxsize=32768)
def compact(name: str) -> str:
    return normalize(name).replace(" ", "")


@lru_cache(maxsize=32768)
def base_name(name: str) -> str:
    """去掉版次词后的名称（仅用于“去版本词后相等”这一步比较）。"""
    tokens = normalize(name).split()
    kept = [t for t in tokens if t not in EDITION_WORDS]
    if not kept:
        return " ".join(tokens)
    return " ".join(kept)


@lru_cache(maxsize=32768)
def tokens_tuple(name: str) -> tuple[str, ...]:
    return tuple(t for t in normalize(name).split() if t)


def tokens(name: str) -> list[str]:
    return [t for t in normalize(name).split() if t]


def numbers_in(name: str) -> tuple[int, ...]:
    """名称里的代数/年份数字（含罗马数字），顺序敏感。"""
    out: list[int] = []
    for tok in normalize(name).split():
        if tok.isdigit():
            out.append(int(tok))
        elif tok in _ROMAN:
            out.append(_ROMAN[tok])
        else:
            m = _DIGITS.search(tok)
            if m and len(m.group(0)) >= 1 and m.group(0) == tok:
                out.append(int(m.group(0)))
    return tuple(out)


def strip_trainer_noise(title: str) -> str:
    """把“黑神话：悟空 多功能修改器 V1.7.0”还原成游戏名。

    注意：只去掉版本号（必须带小数点或 v 前缀）、修改器字样和斜杠后的英文名，
    不能把游戏名里的普通数字（如 Alan Wake 2 / Cyberpunk 2077）当版本号删掉。
    """
    s = unicodedata.normalize("NFKC", str(title or ""))
    parts = _SLASH_SPLIT.split(s, maxsplit=1)
    if parts and parts[0].strip():
        s = parts[0]
    s = _TRAINER_NOISE.sub(" ", s)
    s = re.sub(r"\s+", " ", s).strip(" -_/|:：")
    return s


@lru_cache(maxsize=32768)
def canonical(name: str) -> str:
    """规范形式：罗马数字转阿拉伯数字 + 去版次词，用于跨写法比较（Dark Souls III / 3）。"""
    toks: list[str] = []
    for tok in normalize(name).split():
        if tok in _ROMAN:
            toks.append(str(_ROMAN[tok]))
        elif tok not in EDITION_WORDS:
            toks.append(tok)
    return " ".join(toks)


def parse_version(text: str) -> str:
    """从标题/文件名里取版本号，返回 '1.7.0' 形式（无则空串）。"""
    if not text:
        return ""
    s = unicodedata.normalize("NFKC", str(text))
    m = re.search(r"[vV]\s*(\d+(?:\.\d+){1,3})", s)
    if not m:
        m = re.search(r"(\d+(?:\.\d+){1,3})", s)
    if not m:
        return ""
    return m.group(1)


def parse_options(text: str) -> int:
    """从 'Plus 36' / '36 项功能' 里取功能数；无则 0。"""
    if not text:
        return 0
    s = unicodedata.normalize("NFKC", str(text))
    m = re.search(r"\+?\s*(\d+)\s*(?:options|features|项|功能)", s, re.IGNORECASE)
    if not m:
        m = re.search(r"(?:plus|\+)\s*(\d+)", s, re.IGNORECASE)
    if not m:
        return 0
    try:
        return int(m.group(1))
    except ValueError:
        return 0


def platform_label(platform: str) -> str:
    return PLATFORM_LABELS.get(platform, platform or "-")


def source_label(source: str) -> str:
    return SOURCE_LABELS.get(source, source or "-")


def split_trainer_key(key: str) -> tuple[str, str]:
    """'fling:xxx' → ('fling', 'xxx')；老数据的纯 slug 当作风灵月影。"""
    key = str(key or "")
    if ":" in key:
        src, _, slug = key.partition(":")
        return (src or "fling"), slug
    return "fling", key


def make_trainer_key(source: str, slug: str) -> str:
    return f"{source or 'fling'}:{slug}"


@dataclass
class Game:
    """一个游戏。installed=False 表示只在库里、本机没装。"""

    name: str
    platform: str
    app_id: str = ""
    install_dir: str = ""
    exe_path: str = ""
    title_zh: str = ""
    size_bytes: int = 0
    installed: bool = True
    raw: dict[str, Any] = field(default_factory=dict)

    @property
    def key(self) -> str:
        if self.app_id:
            return f"{self.platform}:{self.app_id}"
        return f"{self.platform}:{compact(self.name)}"

    @property
    def platform_label(self) -> str:
        return platform_label(self.platform)

    @property
    def display_name(self) -> str:
        zh = (self.title_zh or "").strip()
        if not zh:
            return self.name
        zh_key, en_key = compact(zh), compact(self.name)
        # 官方中文名有时本身带英文（"Wallpaper Engine：壁纸引擎"、"《Apex 英雄》"），
        # 这种情况下别再拼一遍英文
        if zh_key == en_key or (en_key and en_key in zh_key):
            return zh
        return f"{zh} ({self.name})"

    @property
    def sort_name(self) -> str:
        return self.title_zh or self.name

    def names(self) -> list[str]:
        """所有可用于匹配的名字（中文优先）。"""
        out: list[str] = []
        for value in (self.title_zh, self.name):
            value = (value or "").strip()
            if value and value not in out:
                out.append(value)
        return out

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "platform": self.platform,
            "app_id": self.app_id,
            "install_dir": self.install_dir,
            "exe_path": self.exe_path,
            "title_zh": self.title_zh,
            "size_bytes": self.size_bytes,
            "installed": self.installed,
            "raw": self.raw,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Game":
        return cls(
            name=str(data.get("name") or ""),
            platform=str(data.get("platform") or "manual"),
            app_id=str(data.get("app_id") or ""),
            install_dir=str(data.get("install_dir") or ""),
            exe_path=str(data.get("exe_path") or ""),
            title_zh=str(data.get("title_zh") or ""),
            size_bytes=int(data.get("size_bytes") or 0),
            installed=bool(data.get("installed", True)),
            raw=dict(data.get("raw") or {}),
        )

    def same_title(self, other: "Game") -> bool:
        return bool(compact(self.name)) and compact(self.name) == compact(other.name)


@dataclass
class TrainerEntry:
    """站点上的一条修改器条目。"""

    source: str
    slug: str
    url: str
    title: str
    title_en: str = ""
    version: str = ""
    file_date: str = ""
    options: int = 0
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def key(self) -> str:
        return make_trainer_key(self.source, self.slug)

    @property
    def source_label(self) -> str:
        return source_label(self.source)

    @property
    def game_name(self) -> str:
        """条目对应的游戏名（站点原始语言）。"""
        game = str(self.extra.get("game_name") or "").strip()
        if game:
            return game
        if self.source == "xiaoxing":
            return strip_trainer_noise(self.title)
        return self.title_en or self.title

    @property
    def display_title(self) -> str:
        """界面显示名：风灵月影用中文名(英文名)，小幸用中文标题。"""
        if self.source == "xiaoxing":
            # 小幸标题形如「黑神话：悟空 多功能修改器 V1.7.0  /  Black Myth: Wukong Trainer」，
            # 只取斜杠前的中文部分当显示名
            head = re.split(r"\s{1,}/\s{1,}", str(self.title or ""))[0].strip()
            return head or str(self.extra.get("game_name") or self.title or "")
        return str(self.extra.get("title_zh") or self.title_en or self.title)

    def candidate_names(self) -> list[str]:
        """匹配候选名：中文名、英文名、去掉修改器字样的原名。"""
        out: list[str] = []
        for value in (
            self.extra.get("game_name"),
            self.title_en,
            self.title,
            strip_trainer_noise(self.title),
            self.extra.get("title_zh"),
            self.extra.get("game_name_zh"),
        ):
            value = str(value or "").strip()
            if value and value not in out:
                out.append(value)
        return out

    def to_dict(self) -> dict[str, Any]:
        return {
            "source": self.source,
            "slug": self.slug,
            "url": self.url,
            "title": self.title,
            "title_en": self.title_en,
            "version": self.version,
            "file_date": self.file_date,
            "options": self.options,
            "extra": self.extra,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "TrainerEntry":
        return cls(
            source=str(data.get("source") or "fling"),
            slug=str(data.get("slug") or ""),
            url=str(data.get("url") or ""),
            title=str(data.get("title") or ""),
            title_en=str(data.get("title_en") or ""),
            version=str(data.get("version") or ""),
            file_date=str(data.get("file_date") or ""),
            options=int(data.get("options") or 0),
            extra=dict(data.get("extra") or {}),
        )


@dataclass
class TrainerStatus:
    """某个游戏 ↔ 修改器的结合状态，供界面渲染。"""

    game: Game
    entry: TrainerEntry | None
    installed: dict[str, Any] | None = None
    state: str = "none"  # none / available / update / installed / unmatched
    note: str = ""
    bound: bool = False
    extra_entries: list[TrainerEntry] = field(default_factory=list)


def dedupe_entries(entries: Iterable[TrainerEntry]) -> list[TrainerEntry]:
    seen: set[str] = set()
    out: list[TrainerEntry] = []
    for e in entries:
        if not e.slug or e.key in seen:
            continue
        seen.add(e.key)
        out.append(e)
    return out
