"""命令行模式（python main.py --console <命令>）。

scan                 扫描本机游戏并打印匹配结果
catalog [关键词]     打印修改器目录（可按关键词过滤）
install <游戏名>     为匹配到的游戏下载修改器
check [--update]     检查已下载修改器的更新
"""

from __future__ import annotations

import sys

from .app import App
from .logging_setup import get_logger
from .models import platform_label, source_label

log = get_logger(__name__)


def _print_rows(rows) -> None:
    if not rows:
        print("（没有数据）")
        return
    print(f"{'状态':<8}{'平台':<8}{'游戏':<52}{'修改器':<40}{'来源'}")
    print("-" * 132)
    for status in rows:
        entry = status.entry
        state = {
            "unmatched": "无修改器",
            "available": "可下载",
            "installed": "已安装",
            "latest": "已是最新",
            "update": "有新版本",
            "error": "检查失败",
        }.get(status.state, status.state)
        trainer = entry.display_title if entry else "-"
        source = source_label(entry.source) if entry else "-"
        print(
            f"{state:<8}{platform_label(status.game.platform):<8}"
            f"{status.game.display_name[:50]:<52}{trainer[:38]:<40}{source}"
        )


def run(args: list[str]) -> int:
    argv = [a for a in args if a]
    if not argv:
        print(__doc__)
        return 0
    command = argv[0]
    app = App()

    if command == "scan":
        print("正在扫描…")
        app.scan_installed(progress=lambda text: print("  " + text))
        app.load_catalog(progress=lambda text: print("  " + text))
        rows = app.rows_installed
        _print_rows(rows)
        print()
        print("统计：", app.summary(rows))
        return 0

    if command == "catalog":
        keyword = argv[1] if len(argv) > 1 else ""
        app.load_catalog()
        rows = app.filter_catalog(search=keyword)
        print(f"共 {len(rows)} 个修改器")
        for entry in rows[:50]:
            print(
                f"  [{source_label(entry.source)}] {entry.display_title}"
                f"  v{entry.version or '-'}  {entry.file_date or '-'}"
            )
        return 0

    if command == "install":
        if len(argv) < 2:
            print("用法：install <游戏名>")
            return 2
        app.scan_installed()
        app.load_catalog()
        game = next(
            (s.game for s in app.rows_installed if argv[1].lower() in s.game.display_name.lower()),
            None,
        )
        if game is None:
            print(f"没有找到游戏：{argv[1]}")
            return 1
        status = app.status_for(game)
        if status.entry is None:
            print(f"「{game.display_name}」没有匹配的修改器")
            return 1
        print(f"正在下载：{status.entry.display_title}")
        result = app.install(status.entry, status=lambda text: print("  " + text))
        print(result)
        return 0

    if command == "check":
        update = "--update" in argv
        app.load_catalog()
        count = 0
        for entry in app.entries():
            info = app.registry.get(entry.key)
            if not info:
                continue
            result = app.trainers.check_update(entry)
            count += 1
            print(f"{entry.display_title}: {result}")
            if update and result.get("state") == "update":
                app.install(entry)
        print(f"检查了 {count} 个已下载修改器")
        return 0

    print(f"未知命令：{command}")
    print(__doc__)
    return 2


if __name__ == "__main__":
    raise SystemExit(run(sys.argv[1:]))
