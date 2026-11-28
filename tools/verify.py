"""自检脚本：目录 / 配置 / 译名覆盖 / 扫描 / 目录 / 匹配。

用法：
    python tools/verify.py              基础自检
    python tools/verify.py --scan       额外真实扫描本机游戏
    python tools/verify.py --catalog    额外真实抓取两个站点的修改器目录
    python tools/verify.py --download   额外真实下载一个修改器并校验
"""

from __future__ import annotations

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from flingmgr import __version__, paths  # noqa: E402
from flingmgr.app import App  # noqa: E402
from flingmgr.models import PLATFORM_ORDER, source_label  # noqa: E402

OK = "✅"
FAIL = "❌"


def check(title: str, ok: bool, detail: str = "") -> bool:
    print(f"{OK if ok else FAIL} {title}" + (f"：{detail}" if detail else ""))
    return ok


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--scan", action="store_true")
    parser.add_argument("--catalog", action="store_true")
    parser.add_argument("--download", action="store_true")
    args = parser.parse_args()

    failures = 0
    print("=" * 70)
    print(f"风灵月影游戏管理器 v{__version__} 自检")
    print("=" * 70)

    print("\n[1] 路径与配置")
    failures += not check("数据目录", paths.data_dir().exists(), str(paths.data_dir()))
    failures += not check("内置译名词典", paths.bundled_json("name_zh.json").exists(), str(paths.bundled_json("name_zh.json")))
    failures += not check("壁纸素材", paths.background_image_path().exists(), paths.background_image_path().name)
    app = App()
    cfg = app.config
    failures += not check("只保留 Steam/Epic/GOG 扫描开关", not hasattr(cfg, "scan_msstore"), "已删除其他平台")
    enabled = [name for name in ("scan_steam", "scan_epic", "scan_gog") if cfg.get(name)]
    check("启用的扫描平台", bool(enabled), ", ".join(enabled) or "未启用")

    print("\n[2] 已载入的本地游戏")
    games = app.installed_games
    check("library.json", True, f"{len(games)} 个游戏")
    bad = [g for g in games if g.platform not in PLATFORM_ORDER]
    failures += not check("平台值合法（steam/epic/gog/manual）", not bad, ", ".join(sorted({g.platform for g in bad})) or "ok")

    print("\n[3] 修改器目录")
    app.load_catalog(refresh=args.catalog)
    for source in app.enabled_sources():
        items = app.catalogs.get(source) or []
        failures += not check(f"{source_label(source)}目录", bool(items), f"{len(items)} 条")
    total = len(app.entries())
    zh_entries = sum(1 for e in app.entries() if e.source == "fling" and e.extra.get("title_zh"))
    fling_total = sum(1 for e in app.entries() if e.source == "fling")
    coverage = (zh_entries / fling_total * 100) if fling_total else 0
    print(f"   风灵月影中文名覆盖：{zh_entries}/{fling_total}（{coverage:.1f}%）")
    failures += not check("目录总数", total > 0, f"{total} 条")

    print("\n[4] 匹配")
    rows = app.rows_installed or []
    stats = app.summary(rows)
    print(f"   已安装游戏 {stats['total']} 个：已下载 {stats['installed']} / 可下载 {stats['available']} / 无修改器 {stats['unmatched']}")
    for status in rows[:12]:
        state = {"unmatched": "无修改器", "available": "可下载", "installed": "已安装", "latest": "已是最新", "update": "可更新"}.get(
            status.state, status.state
        )
        trainer = status.entry.display_title if status.entry else "-"
        print(f"   - [{state}] {status.game.display_name}  →  {trainer}")

    if args.scan:
        print("\n[5] 真实扫描")
        games = app.scan_installed(progress=lambda text: print("   " + text))
        check("扫描结果", bool(games), f"{len(games)} 个游戏")
        for game in games:
            exists = os.path.isdir(game.install_dir) if game.install_dir else False
            print(f"   - {game.platform:8} {game.name[:44]:46} exe={'有' if game.exe_path and os.path.exists(game.exe_path) else '无'} dir={'有' if exists else '无'}")

    if args.download:
        print("\n[6] 真实下载（风灵月影 phantom-blade-zero-trainer）")
        entry = next((e for e in app.entries() if e.source == "fling" and "phantom-blade-zero" in e.slug), None)
        if entry is None:
            failures += not check("找到测试条目", False)
        else:
            try:
                result = app.install(entry, status=lambda text: print("   " + text))
                if result.get("kind") == "manual":
                    check("下载", False, "需要手动下载")
                else:
                    import hashlib

                    path = result["path"]
                    size = os.path.getsize(path)
                    digest = hashlib.sha256(open(path, "rb").read()).hexdigest()
                    print(f"   文件：{path}")
                    print(f"   大小：{size} bytes，sha256={digest[:16]}…")
                    failures += not check("下载文件大小", size > 100000, f"{size} bytes")
            except Exception as exc:
                failures += not check("下载", False, str(exc))

    print("\n" + "=" * 70)
    print(f"自检结束，失败项：{failures}")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
