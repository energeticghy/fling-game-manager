"""扫描层自测：python tools/test_scanners.py

覆盖：
1. VDF 解析（新旧 libraryfolders 格式）
2. 主 exe 定位（bin/x64 优先、过滤安装器/运行库）
3. 本机 Steam / Epic / GOG 实际扫描结果表
4. all.scan_installed 的聚合、去重、排序、平台白名单
5. GOG Galaxy 库内游戏（本机没装 Galaxy 时必须优雅降级；另用合成数据库
   验证 LibraryReleases / GamePieces(1134) / ReleaseProperties.isDlc 的解析）
6. Epic 清单解析（合成 LauncherInstalled.dat / *.item）
7. GOG 辅助解析（合成注册表数据）
8. 自定义目录（临时建目录 + 假 exe，测完删除）
"""

from __future__ import annotations

import json
import shutil
import sqlite3
import sys
import tempfile
import unicodedata
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from flingmgr import library as galaxy_library  # noqa: E402
from flingmgr.config import Config  # noqa: E402
from flingmgr.logging_setup import setup_logging  # noqa: E402
from flingmgr.models import compact  # noqa: E402
from flingmgr.scanners import all as all_scanner  # noqa: E402
from flingmgr.scanners import base, epic, gog, manual, steam  # noqa: E402

_PASS = 0
_FAIL = 0
_WARN = 0


def check(condition: bool, label: str, detail: str = "") -> bool:
    global _PASS, _FAIL
    if condition:
        _PASS += 1
        print(f"  [OK]   {label}")
    else:
        _FAIL += 1
        print(f"  [FAIL] {label}" + (f"  ← {detail}" if detail else ""))
    return bool(condition)


def warn(message: str) -> None:
    global _WARN
    _WARN += 1
    print(f"  [WARN] {message}")


def _width(text: str) -> int:
    return sum(2 if unicodedata.east_asian_width(ch) in "WF" else 1 for ch in text)


def _pad(text: str, width: int) -> str:
    return text + " " * max(0, width - _width(text))


def print_table(title: str, games) -> None:
    print(f"\n{title}（{len(games)} 个）")
    if not games:
        print("  （空）")
        return
    headers = ["名称", "平台", "app_id", "目录存在", "exe 存在", "大小"]
    rows = []
    for game in games:
        dir_ok = "是" if game.install_dir and Path(game.install_dir).is_dir() else ("否" if game.install_dir else "-")
        exe_ok = "是" if game.exe_path and Path(game.exe_path).is_file() else ("否" if game.exe_path else "-")
        rows.append(
            [
                game.name,
                game.platform,
                game.app_id or "-",
                dir_ok,
                exe_ok,
                base.format_size(game.size_bytes) if game.size_bytes else "-",
            ]
        )
    widths = [max(_width(str(row[i])) for row in [headers] + rows) for i in range(len(headers))]
    print("  " + "  ".join(_pad(str(h), widths[i]) for i, h in enumerate(headers)))
    print("  " + "  ".join("-" * widths[i] for i in range(len(headers))))
    for row in rows:
        print("  " + "  ".join(_pad(str(cell), widths[i]) for i, cell in enumerate(row)))


def print_details(games) -> None:
    for game in games:
        print(f"    - {game.name}")
        print(f"        目录：{game.install_dir or '-'}")
        print(f"        主 exe：{game.exe_path or '-'}")


# ---------------------------------------------------------------- 单元自检
def test_vdf() -> None:
    print("\n== 1. VDF 解析 ==")
    old = '"LibraryFolders"\n{\n\t"TimeNextStatsReport"\t\t"123"\n\t"ContentStatsID"\t\t"-1"\n\t"1"\t\t"D:\\\\SteamLibrary"\n\t"2"\t\t"E:\\\\Games\\\\Steam"\n}\n'
    parsed = base.parse_vdf(old)
    old_paths = steam._vdf_library_paths(old)
    check(len(old_paths) == 2, "旧格式 libraryfolders.vdf 解析出 2 个库", str(old_paths))
    check(str(old_paths[0]) == r"D:\SteamLibrary", "旧格式库路径正确", str(old_paths[0]) if old_paths else "-")
    check(isinstance(parsed, dict) and "LibraryFolders" in parsed, "VDF 顶层键保留")

    new = '"libraryfolders"\n{\n\t"0"\n\t{\n\t\t"path"\t\t"C:\\\\Program Files (x86)\\\\Steam"\n\t\t"label"\t\t"steam"\n\t\t"apps"\n\t\t{\n\t\t\t"228980"\t\t"157818239"\n\t\t}\n\t}\n\t"1"\n\t{\n\t\t"path"\t\t"G:\\\\SteamLibrary"\n\t\t"apps"\n\t\t{\n\t\t\t"1091500"\t\t"88287218907"\n\t\t}\n\t}\n}\n'
    new_paths = steam._vdf_library_paths(new)
    check(len(new_paths) == 2, "新格式 libraryfolders.vdf 解析出 2 个库", str(new_paths))
    check(any(str(p) == r"G:\SteamLibrary" for p in new_paths), "新格式库路径正确", str(new_paths))
    check(base.vdf_find(parsed, "LibraryFolders", "1") == r"D:\SteamLibrary", "vdf_find 大小写/嵌套取值")


def test_pick_main_exe() -> None:
    print("\n== 2. 主 exe 定位 ==")
    root = Path(tempfile.mkdtemp(prefix="fling-exe-"))
    try:
        (root / "bin" / "x64").mkdir(parents=True)
        (root / "bin" / "x64" / "GameName.exe").write_bytes(b"MZ")
        (root / "launcher.exe").write_bytes(b"MZ")
        (root / "unins000.exe").write_bytes(b"MZ")
        chosen = base.pick_main_exe(root, "Game Name")
        check(Path(chosen).name == "GameName.exe", "bin/x64 里的主 exe 优先", chosen)

        root2 = Path(tempfile.mkdtemp(prefix="fling-exe2-"))
        try:
            (root2 / "launcher.exe").write_bytes(b"MZ")
            (root2 / "installer.exe").write_bytes(b"MZ")
            (root2 / "wallpaper64.exe").write_bytes(b"MZ")
            chosen2 = base.pick_main_exe(root2, "Wallpaper Engine")
            check(Path(chosen2).name == "launcher.exe", "根目录 launcher 优先于其他普通 exe", chosen2)
            check("installer" not in Path(chosen2).name, "安装器 exe 被过滤", chosen2)
        finally:
            shutil.rmtree(root2, ignore_errors=True)
    finally:
        shutil.rmtree(root, ignore_errors=True)


# ---------------------------------------------------------------- 实际扫描
def test_real_scanners(config: Config):
    print("\n== 3. 本机实际扫描 ==")
    progress_lines: list[str] = []

    steam_games, steam_messages = steam.scan(config)
    epic_games, epic_messages = epic.scan(config)
    gog_games, gog_messages = gog.scan(config)

    print_table("Steam 已安装", steam_games)
    print_details(steam_games)
    print_table("Epic 已安装", epic_games)
    print_table("GOG 已安装", gog_games)
    print("\n  状态栏文案：")
    for message in steam_messages + epic_messages + gog_messages:
        print(f"    · {message}")

    expected_names = {
        compact("Cyberpunk 2077"),
        compact("FINAL FANTASY VII REMAKE INTERGRADE"),
        compact("Phantom Blade Zero"),
        compact("Wallpaper Engine"),
    }
    actual_names = {compact(game.name) for game in steam_games}
    missing = expected_names - actual_names
    extra = actual_names - expected_names
    check(len(steam_games) == 4, f"Steam 找到 4 个游戏（实际 {len(steam_games)}）", ", ".join(g.name for g in steam_games))
    check(not missing, "Steam 包含预期的 4 个游戏", f"缺少：{', '.join(sorted(missing))}")
    if extra:
        warn(f"Steam 多出预期外的游戏：{', '.join(sorted(extra))}")
    check(len(epic_games) == 0, f"Epic 找到 0 个游戏（实际 {len(epic_games)}）")
    check(len(gog_games) == 0, f"GOG 找到 0 个游戏（实际 {len(gog_games)}）")
    for game in steam_games:
        check(Path(game.install_dir).is_dir(), f"Steam 目录存在：{game.name}", game.install_dir)
        check(bool(game.exe_path) and Path(game.exe_path).is_file(), f"Steam 主 exe 存在：{game.name}", game.exe_path or "-")

    # 聚合扫描 + 进度回调
    all_games, all_messages = all_scanner.scan_installed(config, progress=progress_lines.append)
    print_table("all.scan_installed 聚合结果", all_games)
    print("\n  progress 回调文案：")
    for line in progress_lines:
        print(f"    · {line}")
    check(len(progress_lines) >= 3, "progress 逐平台回调了中文文案", str(progress_lines))
    check(len(all_games) == 4, f"聚合扫描共 4 个游戏（实际 {len(all_games)}）")
    platforms = {game.platform for game in all_games}
    check(platforms <= {"steam", "epic", "gog", "manual"}, "平台值只允许 steam/epic/gog/manual", str(platforms))
    check(not ({"msstore", "ea", "ubisoft", "battlenet"} & platforms), "没有已删除平台的残留值")
    keys = [(game.platform, compact(game.name)) for game in all_games]
    check(len(keys) == len(set(keys)), "同名同平台没有重复")
    order = [("steam", "epic", "gog", "manual").index(game.platform) for game in all_games]
    check(order == sorted(order), "结果按平台顺序排序")
    print("\n  状态栏文案：")
    for message in all_messages:
        print(f"    · {message}")
    return all_games


def test_library(config: Config, installed_games) -> None:
    print("\n== 4. GOG Galaxy 库内游戏 ==")
    available = galaxy_library.galaxy_available()
    print(f"  galaxy_available() = {available}")
    if not available:
        print("  本机未安装 GOG Galaxy（预期），应优雅降级为只列已安装游戏")
    progress_lines: list[str] = []
    try:
        games, messages = galaxy_library.scan_library(config, progress=progress_lines.append)
        raised = ""
    except Exception as exc:  # 自测里明确暴露异常
        games, messages, raised = [], [], f"{type(exc).__name__}: {exc}"
    check(not raised, "scan_library 不抛异常", raised)
    print_table("scan_library 结果", games)
    print("\n  状态栏文案：")
    for message in messages:
        print(f"    · {message}")
    for line in progress_lines:
        print(f"    · [progress] {line}")
    platforms = {game.platform for game in games}
    check(platforms <= {"steam", "epic", "gog", "manual"}, "库内游戏平台值合法", str(platforms))
    check(len(games) == len(set(game.key for game in games)), "库内列表 key 不重复", str([g.key for g in games]))
    if not available:
        check(all(game.installed for game in games), "没有 Galaxy 时返回的游戏都标为已安装")
        check(len(games) == len(installed_games), "没有 Galaxy 时只返回本机已安装游戏", f"{len(games)} vs {len(installed_games)}")


def _build_fake_galaxy_db(path: Path) -> None:
    """按真实 galaxy-2.0.db 的关键表结构造一个最小数据库。"""
    connection = sqlite3.connect(path)
    try:
        connection.executescript(
            """
            CREATE TABLE LibraryReleases (releaseKey TEXT PRIMARY KEY);
            CREATE TABLE GamePieces (releaseKey TEXT, gamePieceTypeId INTEGER, value TEXT);
            CREATE TABLE ReleaseProperties (releaseKey TEXT, isDlc INTEGER);
            """
        )
        rows = [
            ("steam_1091500", "Cyberpunk 2077", 0),
            ("steam_555000", "Not Installed Game", 0),
            ("epic_abc123", "Epic Test Game", 0),
            ("gog_1207658924", "The Witcher 3: Wild Hunt", 0),
            ("steam_999999", "Some DLC", 1),
            ("xbox_12345", "Xbox Only Game", 0),
            ("steam_424242", "", 0),
        ]
        for release_key, title, is_dlc in rows:
            connection.execute("INSERT INTO LibraryReleases(releaseKey) VALUES (?)", (release_key,))
            if title:
                connection.execute(
                    "INSERT INTO GamePieces(releaseKey, gamePieceTypeId, value) VALUES (?, ?, ?)",
                    (release_key, 1134, title),
                )
            connection.execute(
                "INSERT INTO ReleaseProperties(releaseKey, isDlc) VALUES (?, ?)", (release_key, is_dlc)
            )
        connection.commit()
    finally:
        connection.close()


def test_galaxy_synthetic(config: Config, installed_games) -> None:
    print("\n== 5. GOG Galaxy 数据库解析（合成数据库，不依赖本机装 Galaxy） ==")
    temp_root = Path(tempfile.mkdtemp(prefix="fling-galaxy-"))
    original_finder = galaxy_library.find_galaxy_db
    try:
        db = temp_root / "galaxy-2.0.db"
        _build_fake_galaxy_db(db)
        galaxy_library.find_galaxy_db = lambda: db
        check(galaxy_library.galaxy_available(), "合成数据库能被 galaxy_available() 发现")
        games, messages = galaxy_library.scan_library(config)
        print_table("合成 Galaxy 库结果", games)
        print("\n  状态栏文案：")
        for message in messages:
            print(f"    · {message}")

        by_key = {(game.platform, game.app_id): game for game in games}
        cyber = by_key.get(("steam", "1091500"))
        check(cyber is not None, "库内 steam_1091500 被解析")
        if cyber is not None:
            check(cyber.installed, "库内已有 + 本机已安装 → installed=True")
            check(Path(cyber.install_dir).is_dir(), "已安装信息合并回库内条目", cyber.install_dir)
            check(bool(cyber.exe_path), "已安装信息补上了主 exe", cyber.exe_path)
        uninstalled = by_key.get(("steam", "555000"))
        check(uninstalled is not None and not uninstalled.installed, "未安装游戏 installed=False")
        check(any(g.name == "The Witcher 3: Wild Hunt" and g.platform == "gog" for g in games), "gog_ 前缀映射到 gog")
        check(any(g.name == "Epic Test Game" and g.platform == "epic" for g in games), "epic_ 前缀映射到 epic")
        check(not any(g.name == "Some DLC" for g in games), "ReleaseProperties.isDlc=1 的 DLC 被过滤")
        check(not any(g.name == "Xbox Only Game" for g in games), "非 Steam/Epic/GOG 的 releaseKey 被跳过")
        # 4 条有效库内 + 3 条不在库内的本机已安装游戏 = 7
        check(len(games) == 7, f"库内 4 条 + 未在库内的已安装 3 条 = 7（实际 {len(games)}）")

        broken = temp_root / "galaxy-broken.db"
        broken.write_bytes(b"this is not a sqlite database")
        galaxy_library.find_galaxy_db = lambda: broken
        games2, messages2 = galaxy_library.scan_library(config)
        check(all(game.installed for game in games2), "数据库损坏时降级为仅本机已安装游戏")
        check(len(games2) == len(installed_games), "数据库损坏时返回已安装游戏数量", f"{len(games2)} vs {len(installed_games)}")
        check(any("数据库读取失败" in message for message in messages2), "数据库损坏时有中文状态栏提示", str(messages2))
    finally:
        galaxy_library.find_galaxy_db = original_finder
        shutil.rmtree(temp_root, ignore_errors=True)
        check(not temp_root.exists(), "合成数据库临时目录已删除", str(temp_root))


def test_epic_synthetic() -> None:
    print("\n== 6. Epic 清单解析（合成数据，本机没装 Epic） ==")
    root = Path(tempfile.mkdtemp(prefix="fling-epic-"))
    try:
        game_dir = root / "GameInstall"
        game_dir.mkdir()
        (game_dir / "FakeGame.exe").write_bytes(b"MZ")
        ue_dir = root / "UE_5.4"
        ue_dir.mkdir()
        (ue_dir / "UnrealEditor.exe").write_bytes(b"MZ")
        manifest_dir = root / "Manifests"
        manifest_dir.mkdir()
        (manifest_dir / "fake.item").write_text(
            json.dumps(
                {
                    "DisplayName": "Fake Epic Game",
                    "InstallLocation": str(game_dir),
                    "LaunchExecutable": "FakeGame.exe",
                    "AppName": "FakeAppName",
                    "InstallSize": "123456789",
                }
            ),
            encoding="utf-8",
        )
        (manifest_dir / "ue.item").write_text(
            json.dumps({"DisplayName": "Unreal Engine", "InstallLocation": str(ue_dir), "AppName": "UE_5.4"}),
            encoding="utf-8",
        )
        (manifest_dir / "empty.item").write_text(
            json.dumps({"DisplayName": "No Location", "InstallLocation": "", "AppName": "NoLoc"}),
            encoding="utf-8",
        )
        games = epic._manifest_games(manifest_dir)
        check(len(games) == 1, f"Manifests 只解析出 1 个游戏（实际 {len(games)}）", str([g.name for g in games]))
        if games:
            game = games[0]
            check(game.name == "Fake Epic Game", "取 DisplayName 作为游戏名", game.name)
            check(Path(game.exe_path).name == "FakeGame.exe", "LaunchExecutable 定位到主 exe", game.exe_path)
            check(game.size_bytes == 123456789, "InstallSize 转为大小", str(game.size_bytes))
            check(game.platform == "epic", "platform=epic", game.platform)
        check(not any(game.name == "Unreal Engine" for game in games), "Unreal Engine 条目被跳过")
        check(not any(game.name == "No Location" for game in games), "空 InstallLocation 条目被跳过")

        launcher_path = root / "LauncherInstalled.dat"
        launcher_path.write_text(
            json.dumps(
                {
                    "InstallationList": [
                        {"AppName": "0123456789abcdef0123456789abcdef", "InstallLocation": str(game_dir)},
                        {"AppName": "UE_5.4", "InstallLocation": str(ue_dir)},
                    ]
                }
            ),
            encoding="utf-8",
        )
        launcher_games = epic._launcher_games(launcher_path)
        check(len(launcher_games) == 1, f"LauncherInstalled.dat 只解析出 1 个游戏（实际 {len(launcher_games)}）")
        if launcher_games:
            check(launcher_games[0].name == "GameInstall", "AppName 是 GUID 时用目录名", launcher_games[0].name)
    finally:
        shutil.rmtree(root, ignore_errors=True)
        check(not root.exists(), "Epic 合成数据临时目录已删除", str(root))


def test_gog_helpers() -> None:
    print("\n== 7. GOG 辅助解析（合成数据） ==")
    root = Path(tempfile.mkdtemp(prefix="fling-gog-"))
    try:
        game_dir = root / "Witcher"
        game_dir.mkdir()
        (game_dir / "Witcher.exe").write_bytes(b"MZ")
        values = {"path": str(game_dir), "exe": "Witcher.exe", "gamename": "The Witcher", "size": "12345"}
        exe_path = gog._exe_from_values(game_dir, values)
        check(Path(exe_path).name == "Witcher.exe", "注册表 exe 相对路径拼成绝对路径", exe_path)
        check(gog._size_from_values(values) == 12345, "注册表 size 解析", str(gog._size_from_values(values)))
        check(gog._is_galaxy_client("GOG GALAXY", base.to_path(r"C:\Program Files\GOG Galaxy")), "GOG Galaxy 客户端被判为非游戏")
        check(not gog._is_galaxy_client("The Witcher 3", game_dir), "普通游戏不会被误过滤")
    finally:
        shutil.rmtree(root, ignore_errors=True)
        check(not root.exists(), "GOG 合成数据临时目录已删除", str(root))


def test_manual() -> None:
    print("\n== 8. 自定义目录扫描（临时目录） ==")
    temp_root = Path(tempfile.mkdtemp(prefix="fling-manual-"))
    try:
        game_dir = temp_root / "DemoGames" / "Test Game"
        game_dir.mkdir(parents=True)
        (game_dir / "TestGame.exe").write_bytes(b"MZ fake exe")
        tool_dir = temp_root / "DemoGames" / "NotAGame"
        tool_dir.mkdir(parents=True)
        (tool_dir / "uninstall.exe").write_bytes(b"MZ")
        (tool_dir / "bin").mkdir()
        (tool_dir / "bin" / "tool.exe").write_bytes(b"MZ")

        config = Config({"manual_game_dirs": [str(temp_root)]})
        games, messages = manual.scan(config)
        print_table("manual.scan 结果", games)
        for message in messages:
            print(f"    · {message}")
        check(len(games) == 1, f"识别出 1 个自定义游戏（实际 {len(games)}）", str([g.name for g in games]))
        if games:
            game = games[0]
            check(game.name == "Test Game", f"游戏名取目录名（实际 {game.name}）")
            check(Path(game.exe_path).is_file(), "自定义游戏主 exe 存在", game.exe_path)
            check(game.platform == "manual", "自定义游戏 platform=manual", game.platform)
            check(game.size_bytes > 0, "自定义游戏统计到大小", str(game.size_bytes))
        all_games, _ = all_scanner.scan_installed(config)
        check(any(game.platform == "manual" for game in all_games), "all.scan_installed 会带上自定义目录游戏")
        check(len(messages) >= 1 and "自定义目录" in messages[0], "自定义目录有中文提示", str(messages))
    finally:
        shutil.rmtree(temp_root, ignore_errors=True)
        check(not temp_root.exists(), "临时目录已删除", str(temp_root))

    empty_games, empty_messages = manual.scan(Config())
    check(empty_games == [] and empty_messages == ["自定义目录：未设置"], "未配置自定义目录时优雅返回")

    # 用户直接把游戏目录本身加进设置：根目录没有直接 exe，主 exe 在 bin/x64 里
    direct_root = Path(tempfile.mkdtemp(prefix="fling-manual-direct-"))
    try:
        (direct_root / "bin" / "x64").mkdir(parents=True)
        (direct_root / "bin" / "x64" / "DirectGame.exe").write_bytes(b"MZ")
        games, _messages = manual.scan(Config({"manual_game_dirs": [str(direct_root)]}))
        check(len(games) == 1, f"直接添加游戏目录本身也能识别（实际 {len(games)}）", str([g.name for g in games]))
        if games:
            check(games[0].name == direct_root.name, "游戏名取根目录名", games[0].name)
            check(Path(games[0].exe_path).name == "DirectGame.exe", "主 exe 从 bin/x64 定位", games[0].exe_path)
    finally:
        shutil.rmtree(direct_root, ignore_errors=True)
        check(not direct_root.exists(), "直接添加目录的临时目录已删除", str(direct_root))


def main() -> int:
    setup_logging()
    print("=" * 72)
    print("风灵月影游戏管理器 2.0 — 扫描层自测")
    print(f"项目根：{ROOT}")
    print("=" * 72)
    config = Config()
    test_vdf()
    test_pick_main_exe()
    installed_games = test_real_scanners(config)
    test_library(config, installed_games)
    test_galaxy_synthetic(config, installed_games)
    test_epic_synthetic()
    test_gog_helpers()
    test_manual()

    print("\n" + "=" * 72)
    print(f"结果：{_PASS} 项通过，{_FAIL} 项失败，{_WARN} 项警告")
    print("=" * 72)
    return 0 if _FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
