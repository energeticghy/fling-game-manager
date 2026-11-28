"""游戏 ↔ 修改器匹配。

评分顺序（旧版 v1.6 的规则，2.0 沿用）：
1. 紧凑键相等                     score = 1.00
2. 去掉版次词后相等               score = 0.96
3. 包含关系（长度比 ≥ 0.6）       score = 0.86
4. 关键词重合（≥ 短方 60%）       score = 0.62~0.90
5. 字符串相似度 ≥ 0.9             score = 0.81~0.90

三道防错闸（旧版实测过的误配都靠它们拦住）：
- 数字（代数/年份，含罗马数字）必须完全一致：
  Borderlands 2 不会匹配「无主之地3」、Alan Wake 不会匹配「Alan Wake 2」。
- 包含/关键词匹配都有长度门槛：Raft 不会因为「raft」是「mine**craft**forwindows」的子串而命中。
- 同分时优先标题更短的条目（通常是本体，而不是「(DLC 名)」资料片）。
"""

from __future__ import annotations

import difflib
import logging
from dataclasses import dataclass, field
from functools import lru_cache

from .models import (
    SOURCE_ORDER,
    TrainerEntry,
    base_name,
    canonical,
    compact,
    numbers_in,
    normalize,
    tokens,
)

log = logging.getLogger(__name__)

THRESHOLD = 0.8
# 只在“包含/关键词”阶段考虑的有效词：长度 > 2 或纯数字
_MIN_OVERLAP_TOKEN = 3


@dataclass
class MatchResult:
    entry: TrainerEntry | None = None
    score: float = 0.0
    reason: str = ""
    candidates: list[tuple[float, TrainerEntry]] = field(default_factory=list)

    @property
    def matched(self) -> bool:
        return self.entry is not None


def _sig_tokens(name: str) -> set[str]:
    # 纯数字不算“有意义的词元”：数字一致性已经由闸门 1 单独校验，
    # 否则 "Q.U.B.E. 2" 会因为都带 "2" 而命中 "XCOM 2"（真实误配）。
    return {t for t in tokens(name) if len(t) >= _MIN_OVERLAP_TOKEN and not t.isdigit()}


@lru_cache(maxsize=65536)
def name_score(left: str, right: str) -> tuple[float, str]:
    """两个名字的匹配分（0~1）与命中的规则名。"""
    a = (left or "").strip()
    b = (right or "").strip()
    ca, cb = compact(a), compact(b)
    if not ca or not cb:
        return 0.0, "empty"

    # 闸门 1：数字必须一致
    if numbers_in(a) != numbers_in(b):
        return 0.0, "digits"

    if ca == cb:
        return 1.0, "exact"

    if base_name(a) == base_name(b):
        return 0.96, "base"

    # 罗马数字/阿拉伯数字写法差异（Dark Souls III == Dark Souls 3）
    if canonical(a) and canonical(a) == canonical(b):
        return 0.94, "canonical"

    # 闸门 2：包含关系要求短名长度 ≥ 6 且占长名一半以上
    if ca in cb or cb in ca:
        short, long_ = (ca, cb) if len(ca) <= len(cb) else (cb, ca)
        if len(short) >= 6 and len(short) / max(1, len(long_)) >= 0.6:
            return 0.86, "contains"
        # 太短的子串（如 raft ⊂ minecraftforwindows）直接判不匹配
        return 0.0, "contains-short"

    ta, tb = _sig_tokens(a), _sig_tokens(b)
    if ta and tb:
        shared = ta & tb
        ratio = len(shared) / max(1, min(len(ta), len(tb)))
        # 和“包含关系”一样，部分匹配还要看整体长度：短名字必须达到长名字的一半，
        # 否则 "Destiny 2" 会因为副标题里也有 Destiny 而命中 "Onimusha 2: Samurai's Destiny"。
        short_len = min(len(ca), len(cb))
        long_len = max(len(ca), len(cb))
        # 只重合 1 个通用词不够（"Football Manager 2024" 会因为都有 manager 命中
        # "F1 Manager 2024"），要求至少 2 个有意义词元重合。
        if len(shared) >= 2 and ratio >= 0.6 and short_len >= 6 and short_len / long_len >= 0.5:
            score = 0.62 + 0.23 * ratio
            if ta <= tb or tb <= ta:
                score += 0.05
            return round(min(0.90, score), 3), "tokens"

    similarity = difflib.SequenceMatcher(None, ca, cb).ratio()
    if similarity >= 0.9:
        return round(min(0.90, similarity * 0.95), 3), "similar"
    return 0.0, "no"


def entry_score(entry: TrainerEntry, game_names: list[str]) -> tuple[float, str]:
    best, reason = 0.0, "no"
    for entry_name in entry.candidate_names():
        for game_name in game_names:
            score, why = name_score(game_name, entry_name)
            if score > best:
                best, reason = score, why
                if best >= 1.0:
                    return best, reason
    return best, reason


def _tie_break_key(item: tuple[float, TrainerEntry]) -> tuple:
    score, entry = item
    # 分数高的优先；同分优先来源顺序（风灵月影→小幸）；再优先标题更短（本体优先）
    source_rank = SOURCE_ORDER.index(entry.source) if entry.source in SOURCE_ORDER else 9
    return (-score, source_rank, len(entry.title or entry.slug))


@dataclass
class MatchIndex:
    """匹配索引：把 800+ 修改器 × 1000+ 游戏的暴力比较降到「只看候选」。

    没有索引时，1064 个库内游戏要跟 825 个修改器逐一算分（约 43 秒）；
    索引把候选压到几十个，实测 < 2 秒。
    """

    entries: list[TrainerEntry]
    exact: dict[str, list[TrainerEntry]]
    base: dict[str, list[TrainerEntry]]
    canonical: dict[str, list[TrainerEntry]]
    tokens: dict[str, list[TrainerEntry]]
    digitless: list[TrainerEntry]


def _index_key(entry: TrainerEntry) -> list[str]:
    return entry.candidate_names()


def build_index(entries: list[TrainerEntry]) -> MatchIndex:
    index = MatchIndex(
        entries=list(entries),
        exact={},
        base={},
        canonical={},
        tokens={},
        digitless=[],
    )
    for entry in index.entries:
        for name in _index_key(entry):
            compact_name = compact(name)
            if compact_name:
                index.exact.setdefault(compact_name, []).append(entry)
            base_value = base_name(name).replace(" ", "")
            if base_value:
                index.base.setdefault(base_value, []).append(entry)
            canonical_value = canonical(name).replace(" ", "")
            if canonical_value:
                index.canonical.setdefault(canonical_value, []).append(entry)
            for token in tokens(name):
                if len(token) >= _MIN_OVERLAP_TOKEN:
                    bucket = index.tokens.setdefault(token, [])
                    if len(bucket) < 4000 and (not bucket or bucket[-1] is not entry):
                        bucket.append(entry)
        if not any(len(t) >= _MIN_OVERLAP_TOKEN for t in tokens(entry.title or entry.slug)):
            index.digitless.append(entry)
    return index


def _candidates(game_names: list[str], index: MatchIndex) -> list[TrainerEntry]:
    """按精确键/基础键/词元倒排取候选，避免全表比对。"""
    found: dict[str, TrainerEntry] = {}

    def add(entry: TrainerEntry | None) -> None:
        if entry is not None and entry.key not in found:
            found[entry.key] = entry

    def add_all(bucket: list[TrainerEntry] | None) -> None:
        for item in bucket or ():
            add(item)

    tokens_all: set[str] = set()
    for name in game_names:
        add_all(index.exact.get(compact(name)))
        add_all(index.base.get(base_name(name).replace(" ", "")))
        add_all(index.canonical.get(canonical(name).replace(" ", "")))
        tokens_all.update(tokens(name))

    if not found:
        # 没有精确命中时才走倒排词元（顺带处理「包含关系」这类模糊情况）
        for token in tokens_all:
            if len(token) < _MIN_OVERLAP_TOKEN:
                continue
            for entry in index.tokens.get(token, ()):
                add(entry)
        for entry in index.digitless:
            add(entry)
    if not found:
        # 极端兜底：名字全是短词（如 "It"）时退回全表
        return list(index.entries)
    return list(found.values())


def find_best_indexed(
    game_names: list[str],
    index: MatchIndex,
    threshold: float = THRESHOLD,
) -> MatchResult:
    candidates = _candidates(game_names, index)
    scored: list[tuple[float, TrainerEntry]] = []
    reasons: dict[str, str] = {}
    for entry in candidates:
        score, reason = entry_score(entry, game_names)
        if score >= threshold:
            scored.append((score, entry))
            reasons[entry.key] = reason
    if not scored:
        return MatchResult()
    scored.sort(key=_tie_break_key)
    best_score, best_entry = scored[0]
    return MatchResult(
        entry=best_entry,
        score=best_score,
        reason=reasons.get(best_entry.key, ""),
        candidates=scored[:8],
    )


def find_best(
    game_names: list[str],
    entries: list[TrainerEntry],
    threshold: float = THRESHOLD,
) -> MatchResult:
    scored: list[tuple[float, TrainerEntry]] = []
    reasons: dict[str, str] = {}
    for entry in entries:
        score, reason = entry_score(entry, game_names)
        if score >= threshold:
            scored.append((score, entry))
            reasons[entry.key] = reason
    if not scored:
        return MatchResult()
    scored.sort(key=_tie_break_key)
    best_score, best_entry = scored[0]
    return MatchResult(
        entry=best_entry,
        score=best_score,
        reason=reasons.get(best_entry.key, ""),
        candidates=scored[:8],
    )


def match_game(game, entries: list[TrainerEntry], threshold: float = THRESHOLD) -> MatchResult:
    return find_best(game.names(), entries, threshold=threshold)


def search_entries(
    query: str,
    entries: list[TrainerEntry],
    zh_lookup=None,
    limit: int = 0,
) -> list[TrainerEntry]:
    """修改器库搜索：英文名、中文名、slug 都参与，实时输入用。"""
    q = normalize(query or "")
    q_compact = compact(query or "")
    if not q:
        return list(entries[:limit]) if limit else list(entries)
    hits: list[tuple[int, int, TrainerEntry]] = []
    for entry in entries:
        names = [entry.title, entry.title_en, entry.slug, str(entry.extra.get("game_name") or "")]
        if zh_lookup is not None:
            names.append(zh_lookup(entry))
        best = 0
        for idx, name in enumerate(names):
            name = name or ""
            if not name:
                continue
            norm = normalize(name)
            cram = compact(name)
            if cram == q_compact:
                best = max(best, 100)
            elif norm.startswith(q):
                best = max(best, 80)
            elif q in norm:
                best = max(best, 60)
            elif q_compact in cram:
                best = max(best, 50)
            if best >= 100:
                break
        if best:
            hits.append((-best, len(entry.title or ""), entry))
    hits.sort(key=lambda item: (item[0], item[1]))
    out = [entry for _, _, entry in hits]
    return out[:limit] if limit else out
