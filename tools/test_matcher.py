"""匹配质量回归测试（防误配）。

运行：python tools/test_matcher.py
"""

from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from flingmgr.matcher import find_best, name_score  # noqa: E402
from flingmgr.models import TrainerEntry  # noqa: E402


def entry(title: str, source: str = "fling", slug: str = "") -> TrainerEntry:
    slug = slug or title.lower().replace(" ", "-")
    return TrainerEntry(
        source=source,
        slug=slug,
        url=f"https://example.invalid/{slug}",
        title=title,
        title_en=title if source == "fling" else "",
        extra={} if source == "fling" else {"game_name": title},
    )


# (游戏名列表, 候选修改器标题列表, 期望命中的修改器标题 or None)
CASES: list[tuple[list[str], list[str], str | None]] = [
    # ---- 应命中 ----
    (["Cyberpunk 2077", "赛博朋克2077"], ["Cyberpunk 2077"], "Cyberpunk 2077"),
    (["Elden Ring", "艾尔登法环"], ["Elden Ring"], "Elden Ring"),
    (["FINAL FANTASY VII REMAKE INTERGRADE", "最终幻想7 重制版 Intergrade"],
     ["Final Fantasy VII Remake Intergrade"], "Final Fantasy VII Remake Intergrade"),
    (["The Witcher 3: Wild Hunt", "巫师3：狂猎"],
     ["The Witcher 3 Wild Hunt", "The Witcher 3"], "The Witcher 3 Wild Hunt"),
    (["Phantom Blade Zero"], ["Phantom Blade Zero"], "Phantom Blade Zero"),
    (["Black Myth: Wukong", "黑神话：悟空"], ["黑神话：悟空"], "黑神话：悟空"),
    (["Age of Empires II: Definitive Edition"],
     ["Age of Empires II"], "Age of Empires II"),
    (["Grand Theft Auto V"], ["Grand Theft Auto V"], "Grand Theft Auto V"),
    (["Raft"], ["Raft"], "Raft"),
    (["Wallpaper Engine"], ["Wallpaper Engine"], "Wallpaper Engine"),
    (["Baldur's Gate 3", "博德之门3"], ["Baldur's Gate 3"], "Baldur's Gate 3"),
    (["Palworld", "幻兽帕鲁"], ["Palworld"], "Palworld"),
    (["Hogwarts Legacy", "霍格沃茨之遗"], ["霍格沃茨之遗"], "霍格沃茨之遗"),
    (["Dark Souls III"], ["Dark Souls III"], "Dark Souls III"),
    (["Monster Hunter: World"], ["Monster Hunter World"], "Monster Hunter World"),
    (["Stardew Valley", "星露谷物语"], ["Stardew Valley"], "Stardew Valley"),
    (["Hollow Knight: Silksong"], ["Hollow Knight Silksong"], "Hollow Knight Silksong"),
    # ---- 不应命中 ----
    (["Borderlands 2"], ["Borderlands 3"], None),
    (["Alan Wake"], ["Alan Wake 2"], None),
    (["Hitman"], ["Hitman 2"], None),
    (["Raft"], ["MinecraftforWindows"], None),
    (["Counter-Strike 2"], ["Counter-Strike"], None),
    (["ELDEN RING NIGHTREIGN"], ["ELDEN RING"], None),
    (["Some Indie Game We Never Heard Of"], ["Elden Ring"], None),
    (["F1 24"], ["F1 2024"], None),
    (["Destiny 2"], ["Onimusha 2: Samurai's Destiny"], None),
    (["Q.U.B.E. 2"], ["XCOM 2"], None),
    (["The Last of Us Part I"], ["The Last of Us Part II"], None),
    (["Football Manager 2024"], ["F1 Manager 2024"], None),
]


def main() -> int:
    failures = 0
    for names, titles, expected in CASES:
        entries = [entry(t) for t in titles]
        result = find_best(names, entries)
        got = result.entry.title if result.entry else None
        ok = got == expected
        if not ok:
            failures += 1
        status = "OK  " if ok else "FAIL"
        print(f"[{status}] {names[0]!r:45} -> {got!r:38} (期望 {expected!r}, score={result.score:.2f} {result.reason})")

    # 同分时优先更短标题（本体 vs 资料片）
    entries = [
        entry("Cyberpunk 2077 Phantom Liberty"),
        entry("Cyberpunk 2077"),
    ]
    result = find_best(["Cyberpunk 2077"], entries)
    if result.entry and result.entry.title == "Cyberpunk 2077":
        print("[OK  ] 同分优先本体：Cyberpunk 2077（而不是 Phantom Liberty 条目）")
    else:
        failures += 1
        print(f"[FAIL] 同分优先本体失败：{result.entry.title if result.entry else None}")

    # name_score 纯函数用例
    checks = [
        ("Elden Ring", "Эlden Ring", 0.8),
        ("Raft", "Minecraftforwindows", 0.0),
        ("Dark Souls III", "Dark Souls 3", 0.9),
    ]
    for left, right, minimum in checks:
        score, reason = name_score(left, right)
        if score >= minimum and score > 0:
            print(f"[OK  ] name_score({left!r}, {right!r}) = {score} {reason}")
        elif minimum == 0.0 and score == 0.0:
            print(f"[OK  ] name_score({left!r}, {right!r}) = 0 正确拒绝")
        else:
            failures += 1
            print(f"[FAIL] name_score({left!r}, {right!r}) = {score} {reason}")

    print()
    print(f"共 {len(CASES)} 个匹配用例，失败 {failures} 个")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
