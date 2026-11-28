"""中文译名：内置词典 → 用户词典 → （可选）在线机器翻译兜底。"""

from __future__ import annotations

import json
import logging
import re
import urllib.parse
import urllib.request
from typing import Iterable

from .config import TranslationStore
from .models import Game, TrainerEntry, normalize

log = logging.getLogger(__name__)

_CJK = re.compile(r"[\u4e00-\u9fff]")


def has_cjk(text: str) -> bool:
    return bool(_CJK.search(text or ""))


class Localizer:
    def __init__(self, store: TranslationStore | None = None, machine_translate: bool = False):
        self.store = store or TranslationStore()
        self.machine_translate = machine_translate
        self._machine_cache: dict[str, str] = {}
        self._normalized = {normalize(k): v for k, v in self.store.bundled.items()}
        self._normalized_user = {normalize(k): v for k, v in self.store.user.items()}

    # ---- 查询 -----------------------------------------------------
    def zh(self, english_name: str) -> str:
        name = (english_name or "").strip()
        if not name:
            return ""
        if has_cjk(name):
            return name
        if name in self.store.user:
            return self.store.user[name]
        if name in self.store.bundled:
            return self.store.bundled[name]
        key = normalize(name)
        if key in self._normalized_user:
            return self._normalized_user[key]
        if key in self._normalized:
            return self._normalized[key]
        return ""

    def zh_or_translate(self, english_name: str) -> str:
        zh = self.zh(english_name)
        if zh or not self.machine_translate:
            return zh
        return self._translate(english_name)

    def _translate(self, text: str) -> str:
        text = (text or "").strip()
        if not text or has_cjk(text):
            return text
        if text in self._machine_cache:
            return self._machine_cache[text]
        try:
            query = urllib.parse.urlencode(
                {"client": "gtx", "sl": "en", "tl": "zh-CN", "dt": "t", "q": text}
            )
            url = "https://translate.googleapis.com/translate_a/single?" + query
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=8) as resp:
                raw = resp.read().decode("utf-8", "replace")
            data = json.loads(raw)
            out = "".join(part[0] for part in (data[0] or []) if part and part[0])
            out = (out or "").strip()
        except Exception as exc:  # 网络失败就静默回退
            log.debug("机器翻译失败 %s: %s", text, exc)
            out = ""
        self._machine_cache[text] = out
        return out

    # ---- 批量补全 -------------------------------------------------
    def fill_games(self, games: Iterable[Game]) -> list[Game]:
        for game in games:
            if not (game.title_zh or "").strip():
                game.title_zh = self.zh_or_translate(game.name)
        return list(games)

    def fill_entries(self, entries: Iterable[TrainerEntry]) -> list[TrainerEntry]:
        for entry in entries:
            if entry.source == "xiaoxing":
                continue
            if not (entry.extra.get("title_zh") or "").strip():
                zh = self.zh_or_translate(entry.title_en or entry.title)
                if zh:
                    entry.extra["title_zh"] = zh
        return list(entries)

    def trainer_display(self, entry: TrainerEntry) -> str:
        """修改器在界面上的显示名：中文名（英文名）。"""
        if entry.source == "xiaoxing":
            return entry.display_title
        zh = str(entry.extra.get("title_zh") or "").strip()
        en = (entry.title_en or entry.title or "").strip()
        if zh and en and normalize(zh) != normalize(en):
            return f"{zh} ({en})"
        return zh or en

    def reload(self) -> None:
        self.store = TranslationStore(self.store.user_path)
        self._normalized = {normalize(k): v for k, v in self.store.bundled.items()}
        self._normalized_user = {normalize(k): v for k, v in self.store.user.items()}
        self._machine_cache.clear()
