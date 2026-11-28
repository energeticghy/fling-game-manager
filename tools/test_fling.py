"""风灵月影（flingtrainer.com）数据源自测（真实联网，只读旧版数据）。

运行：python tools/test_fling.py

覆盖验收项：
  a) catalog() 离线读缓存 → 768 条，打印前 5 条（slug / title_en / lastmod）
  b) catalog(refresh=True) 在线重建 → 条数、耗时、写回缓存格式
  c) title_en 回归：与 v1.6.1 旧缓存逐条比对（≥99%），并统计纯 slug 美化兜底规则
  d) detail(phantom-blade-zero-trainer) → 版本列表 + 页缓存命中
  e) download 真实下载 → 大小 1781760、sha256 与旧版 installed_trainers.json 一致
  f) 随机 3 个 slug 的 detail 解析稳定性
  g) Cloudflare 反爬行为演示（非浏览器 UA → 403；浏览器 Session → 200）

不修改 C:\\FLYYGLQ（只读）；下载到临时目录并在验证后删除。
"""

from __future__ import annotations

import random
import re
import shutil
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from flingmgr.cache import load_json  # noqa: E402
from flingmgr.config import Config  # noqa: E402
from flingmgr.fling import (  # noqa: E402
    FlingSourceError,
    HttpClient,
    HttpError,
    beautify_slug,
    catalog,
    detail,
    download,
    index_fetched,
)
from flingmgr.logging_setup import setup_logging  # noqa: E402
from flingmgr.paths import pages_cache_dir  # noqa: E402

OLD_HOME = Path(r"C:\FLYYGLQ")
OLD_CACHE = OLD_HOME / "cache" / "trainer_index.json"
OLD_INSTALLED = OLD_HOME / "installed_trainers.json"
PROJECT_CACHE = ROOT / "cache" / "trainer_index.json"

PHANTOM_SLUG = "phantom-blade-zero-trainer"
PHANTOM_FALLBACK = {
    "size_bytes": 1781760,
    "sha256": "d74f1ec7455b49f2691f9209f7c10f6e19d023882a7269eee0fa60968958f866",
    "file_title": "Phantom.Blade.Zero.v1.0.Plus.36.Trainer-FLiNG",
    "version": "1.0",
    "options": 36,
}

_results: list[tuple[str, bool, str]] = []


def section(title: str) -> None:
    print(f"\n=== {title} ===")


def ok(label: str, condition: bool, info: str = "") -> bool:
    _results.append((label, bool(condition), info))
    flag = "PASS" if condition else "FAIL"
    print(f"[{flag}] {label}" + (f" — {info}" if info else ""))
    return bool(condition)


def info(label: str, detail_text: str = "") -> None:
    print(f"[INFO] {label}" + (f" — {detail_text}" if detail_text else ""))


def timed(func, *args, **kwargs):
    started = time.time()
    value = func(*args, **kwargs)
    return value, time.time() - started


def load_baseline() -> dict[str, str]:
    """v1.6.1 旧缓存（优先只读的 C:\\FLYYGLQ 原文件）→ {slug: title_en}。"""
    path = OLD_CACHE if OLD_CACHE.exists() else PROJECT_CACHE
    data = load_json(path, {}) or {}
    entries = data.get("entries") or []
    baseline: dict[str, str] = {}
    for item in entries:
        if isinstance(item, dict) and item.get("slug"):
            baseline[str(item["slug"])] = str(item.get("title_en") or "")
    print(f"    基准旧缓存：{path}（{len(baseline)} 条，fetched={data.get('fetched')}）")
    return baseline


def phantom_expected() -> dict:
    """旧版下载记录（用来校验 sha256/大小）；读不到就用任务里给出的已知值。"""
    data = load_json(OLD_INSTALLED, {}) or {}
    record = data.get(PHANTOM_SLUG) if isinstance(data, dict) else None
    expected = dict(PHANTOM_FALLBACK)
    if isinstance(record, dict):
        expected["size_bytes"] = int(record.get("size_bytes") or expected["size_bytes"])
        expected["sha256"] = str(record.get("sha256") or expected["sha256"])
        expected["file_title"] = str(record.get("file_title") or expected["file_title"])
        print(f"    旧版下载记录：{OLD_INSTALLED} → size={expected['size_bytes']} sha256={expected['sha256']}")
    else:
        print("    旧版下载记录不可读，使用任务给出的已知 sha256/size")
    return expected


def clear_page_cache(slug: str) -> None:
    path = pages_cache_dir() / f"{slug}.json"
    try:
        if path.exists():
            path.unlink()
    except OSError:
        pass


def find_entry(entries, slug: str):
    for entry in entries:
        if entry.slug == slug:
            return entry
    return None


def main() -> int:
    log_path = setup_logging()
    print("=" * 78)
    print("风灵月影数据源自测  flingtrainer.com")
    print("=" * 78)
    print(f"项目根：{ROOT}")
    print(f"日志：{log_path}")

    baseline = load_baseline()
    expected = phantom_expected()

    # ------------------------------------------------------------------
    section("a) catalog() 离线读缓存")
    entries_offline, elapsed = timed(catalog)
    ok("a1 catalog() 返回 768 条", len(entries_offline) == 768, f"{len(entries_offline)} 条，耗时 {elapsed:.2f}s")
    fetched = index_fetched()
    ok("a2 index_fetched() 是 YYYY-MM-DD", bool(re.fullmatch(r"\d{4}-\d{2}-\d{2}", fetched)), f"fetched={fetched}")
    print("    前 5 条：")
    for entry in entries_offline[:5]:
        print(f"      {entry.slug:52s} | {entry.title_en:42s} | {entry.file_date}")
    ok(
        "a3 条目字段齐全（title_en/source/url）",
        all(e.source == "fling" and e.title_en and e.url.startswith("https://flingtrainer.com/trainer/") for e in entries_offline),
    )

    # ------------------------------------------------------------------
    section("b) catalog(refresh=True) 在线重建")
    try:
        entries_online, elapsed = timed(catalog, refresh=True)
        ok("b1 在线重建成功", True, f"{len(entries_online)} 条，耗时 {elapsed:.2f}s")
        ok("b2 条数 ≈768（700~800）", 700 <= len(entries_online) <= 800, f"{len(entries_online)} 条")
        ok("b3 重建后 index_fetched()=今天", index_fetched() == time.strftime("%Y-%m-%d"), index_fetched())
        raw = load_json(PROJECT_CACHE, {}) or {}
        raw_entries = raw.get("entries") or []
        fieldset_ok = all(set(item.keys()) == {"slug", "url", "title_en", "lastmod"} for item in raw_entries) if raw_entries else False
        ok(
            "b4 缓存写回格式兼容 v1.6.1（version=2 / entries 四字段 / fetched_ts）",
            raw.get("version") == 2 and bool(raw_entries) and fieldset_ok and "fetched_ts" in raw,
            f"version={raw.get('version')} entries={len(raw_entries)} keys={sorted(raw_entries[0].keys()) if raw_entries else '?'}",
        )
        ok("b5 缓存条数 = 返回值条数", len(raw_entries) == len(entries_online), f"{len(raw_entries)} vs {len(entries_online)}")
    except Exception as exc:
        entries_online = entries_offline
        ok("b1 在线重建成功", False, f"{type(exc).__name__}: {exc}")

    # ------------------------------------------------------------------
    section("c) title_en 与 v1.6.1 旧缓存回归")
    if entries_online:
        new_titles = {e.slug: e.title_en for e in entries_online}
        common = [slug for slug in baseline if slug in new_titles]
        mismatch = [(slug, baseline[slug], new_titles[slug]) for slug in common if baseline[slug] != new_titles[slug]]
        rate = (len(common) - len(mismatch)) / len(common) if common else 0.0
        missing = [slug for slug in baseline if slug not in new_titles]
        ok(
            "c1 线上标题与旧缓存一致率 ≥99%",
            rate >= 0.99,
            f"{len(common) - len(mismatch)}/{len(common)} = {rate:.2%}，缺 {len(missing)} 条、多 {len(new_titles) - len(common)} 条",
        )
        for item in mismatch[:5]:
            print(f"      不一致：{item}")
        # 纯 slug 美化规则只作为兜底：旧标题里的冒号/&/品牌大小写无法从 slug 还原
        rule_bad = [slug for slug in baseline if beautify_slug(slug) != baseline[slug]]
        rule_rate = (len(baseline) - len(rule_bad)) / len(baseline) if baseline else 0.0
        info(
            "c2 纯 slug 美化兜底规则与旧缓存一致率",
            f"{rule_rate:.2%}（{len(rule_bad)} 条不同：旧标题含冒号/&/品牌大小写，2.0 用站点文章标题补全后为 c1）",
        )
        for slug in [s for s in (e.slug for e in entries_online) if s in rule_bad][:3]:
            print(f"      规则差异示例：{slug} → 规则 {beautify_slug(slug)!r} / 旧缓存 {baseline[slug]!r}")
        ok(
            "c3 slug 美化规则单元校验",
            beautify_slug("ashes-of-the-singularity-ii-trainer") == "Ashes of the Singularity II"
            and beautify_slug("rage-2-trainer") == "Rage 2"
            and beautify_slug("the-witcher-3-wild-hunt-trainer") == "The Witcher 3 Wild Hunt"
            and beautify_slug("final-fantasy-vii-remake-trainer") == "Final Fantasy VII Remake",
            f"{beautify_slug('ashes-of-the-singularity-ii-trainer')!r} / {beautify_slug('rage-2-trainer')!r}",
        )
    else:
        ok("c1 title_en 回归", False, "没有在线条目")

    # ------------------------------------------------------------------
    section("d) detail(phantom-blade-zero-trainer)")
    phantom = find_entry(entries_online or entries_offline, PHANTOM_SLUG)
    if phantom is None:
        ok("d1 找到 phantom 条目", False)
    else:
        clear_page_cache(PHANTOM_SLUG)  # 强制真实抓一次详情页
        try:
            data, elapsed = timed(detail, phantom)
            versions = data.get("versions") or []
            ok("d1 至少 1 个版本", len(versions) >= 1, f"{len(versions)} 个版本，耗时 {elapsed:.2f}s")
            if versions:
                first = versions[0]
                print(
                    f"    file_title = {first.get('file_title')}\n"
                    f"    file_date  = {first.get('file_date')}\n"
                    f"    size       = {first.get('size')}（下载数 {first.get('downloads')}）\n"
                    f"    options    = {first.get('options')}\n"
                    f"    version    = {first.get('version')}\n"
                    f"    download_url = {first.get('download_url')}"
                )
                ok("d2 version=1.0 / options=36", str(first.get("version")) == "1.0" and int(first.get("options") or 0) == 36,
                   f"version={first.get('version')} options={first.get('options')}")
                ok("d3 download_url 是 /downloads/ 链接", str(first.get("download_url", "")).startswith("https://flingtrainer.com/downloads/"))
                ok("d4 notes 含功能数/版本信息", bool(data.get("notes")), data.get("notes"))
                ok("d5 page_url 正确", data.get("page_url", "").rstrip("/").endswith("/trainer/phantom-blade-zero-trainer"), data.get("page_url"))
                ok("d6 detail 后回填 entry.version/options", phantom.version == "1.0" and phantom.options == 36, f"version={phantom.version} options={phantom.options}")
            data2, elapsed2 = timed(detail, phantom)
            ok("d7 页缓存命中（第二次不联网）", elapsed2 < 0.5, f"第二次 {elapsed2:.3f}s")
            ok("d8 缓存命中结果一致", [v.get("download_url") for v in (data2.get("versions") or [])] == [v.get("download_url") for v in versions])
        except (HttpError, Exception) as exc:
            ok("d1 detail 成功", False, f"{type(exc).__name__}: {exc}")

    # ------------------------------------------------------------------
    section("e) download 真实下载 + sha256 校验（最强证据）")
    tmpdir = Path(tempfile.mkdtemp(prefix="fling_selftest_"))
    try:
        if phantom is None:
            ok("e1 下载成功", False, "phantom 条目缺失")
        else:
            progress_calls: list[tuple[int, int]] = []

            def on_progress(done: int, total: int) -> None:
                progress_calls.append((done, total))

            try:
                result, elapsed = timed(download, phantom, tmpdir, progress=on_progress)
                path = Path(result.get("path", ""))
                print(f"    filename = {result.get('filename')}")
                print(f"    path     = {path}")
                print(f"    size     = {result.get('size_bytes')} 字节")
                print(f"    sha256   = {result.get('sha256')}")
                print(f"    url      = {result.get('url')}")
                print(f"    进度回调  = {len(progress_calls)} 次，最后一次 {progress_calls[-1] if progress_calls else None}（total=0 表示站点 chunked 未知长度）")
                ok("e1 下载返回 kind=file 且文件存在", result.get("kind") == "file" and path.is_file(), f"耗时 {elapsed:.2f}s")
                ok("e2 文件大小 = 1781760", int(result.get("size_bytes") or 0) == expected["size_bytes"], f"{result.get('size_bytes')} vs {expected['size_bytes']}")
                ok("e3 sha256 与旧版记录一致", result.get("sha256") == expected["sha256"], str(result.get("sha256")))
                disk_size = path.stat().st_size if path.is_file() else -1
                ok("e4 落盘大小与返回值一致", disk_size == int(result.get("size_bytes") or 0), f"{disk_size}")
                head = path.read_bytes()[:2] if path.is_file() else b""
                ok("e5 是真实 PE 可执行文件（MZ 头）", head == b"MZ", repr(head))
                ok("e6 文件名清洗为旧版风格 .exe", str(result.get("filename", "")).startswith("Phantom_Blade_Zero_v1_0") and str(result.get("filename", "")).endswith(".exe"), str(result.get("filename")))
                ok("e7 进度回调被调用", bool(progress_calls), f"{len(progress_calls)} 次")
                try:
                    download(phantom, tmpdir, version="9.9.9")
                    ok("e9 指定不存在的版本 → 中文错误", False, "没有抛出异常")
                except FlingSourceError as exc:
                    ok("e9 指定不存在的版本 → 中文错误", "未找到版本" in str(exc), str(exc)[:120])
            except (HttpError, Exception) as exc:
                ok("e1 下载成功", False, f"{type(exc).__name__}: {exc}")
                if isinstance(exc, HttpError):
                    print(f"    诊断：status={exc.status} kind={exc.kind}")
                    print(f"    响应头：{exc.headers}")
                    print(f"    body 片段：{exc.snippet[:300]}")
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)
        ok("e8 临时目录已清理", not tmpdir.exists(), f"已删除 {tmpdir}")

    # ------------------------------------------------------------------
    section("f) 随机 3 个 slug 的 detail 解析稳定性")
    pool = [e for e in (entries_online or entries_offline) if e.slug != PHANTOM_SLUG]
    random.seed(20261128)
    sample = random.sample(pool, 3) if len(pool) >= 3 else pool
    for entry in sample:
        clear_page_cache(entry.slug)
        try:
            data, elapsed = timed(detail, entry)
            versions = data.get("versions") or []
            first = versions[0] if versions else {}
            print(
                f"    {entry.slug:50s} versions={len(versions):2d} "
                f"first={str(first.get('version') or '-'):10s} options={int(first.get('options') or 0):3d} "
                f"date={first.get('file_date') or '-'} title={data.get('title_en')!r} ({elapsed:.2f}s)"
            )
            ok(
                f"f:{entry.slug} 解析稳定",
                bool(versions)
                and all(v.get("file_title") and v.get("download_url") for v in versions)
                and str(first.get("download_url", "")).startswith("https://flingtrainer.com/downloads/"),
                f"{len(versions)} 个版本",
            )
        except (HttpError, Exception) as exc:
            ok(f"f:{entry.slug} 解析稳定", False, f"{type(exc).__name__}: {exc}")

    # ------------------------------------------------------------------
    section("g) Cloudflare 反爬行为演示（旧版说明：需浏览器 UA + 详情页 cookie + Referer）")
    try:
        import requests

        target = "https://flingtrainer.com/trainer/phantom-blade-zero-trainer/"
        bad = requests.get(target, headers={"User-Agent": "python-requests/2.34.2"}, timeout=30)
        info("非浏览器 UA 的 HTTP 状态", f"{bad.status_code}（期望 403 = Cloudflare 拦截）")
        client = HttpClient(Config())
        try:
            good = client.get(target)
            info("2.0 HttpClient（Chrome UA + 浏览器头）的 HTTP 状态", f"{good.status_code}，正文 {len(good.text)} 字符")
            ok("g1 浏览器 Session 可正常访问详情页", good.status_code == 200)
        finally:
            client.close()
    except Exception as exc:
        info("Cloudflare 演示跳过", f"{type(exc).__name__}: {exc}")

    # ------------------------------------------------------------------
    section("h) 网络失败回退旧缓存（模拟断网）")
    try:
        import flingmgr.fling.source as source_mod

        class _BrokenClient:
            def __init__(self, *args, **kwargs) -> None:
                pass

            def get(self, *args, **kwargs):
                raise HttpError(
                    "模拟断网：无法连接 flingtrainer.com",
                    url=str(args[0]) if args else "",
                    kind="network",
                )

            def close(self) -> None:
                pass

            def _timeout(self, which: str = "request") -> float:
                return 30.0

        original = source_mod.HttpClient
        source_mod.HttpClient = lambda *a, **k: _BrokenClient()  # type: ignore[assignment]
        try:
            fallback_entries, elapsed = timed(catalog, refresh=True)
        finally:
            source_mod.HttpClient = original  # type: ignore[assignment]
        ok(
            "h1 抓取失败时回退旧缓存（不抛异常）",
            len(fallback_entries) == 768,
            f"{len(fallback_entries)} 条，耗时 {elapsed:.2f}s",
        )
        ok("h2 回退后 index_fetched() 不变", index_fetched() == time.strftime("%Y-%m-%d"), index_fetched())
    except Exception as exc:
        ok("h1 抓取失败时回退旧缓存", False, f"{type(exc).__name__}: {exc}")

    # ------------------------------------------------------------------
    section("汇总")
    passed = sum(1 for _, flag, _ in _results if flag)
    failed = [(label, note) for label, flag, note in _results if not flag]
    print(f"通过 {passed}/{len(_results)} 项")
    for label, note in failed:
        print(f"  FAIL: {label} — {note}")
    print("\n结论：" + ("全部通过 ✔" if not failed else f"有 {len(failed)} 项失败 ✘"))
    return 0 if not failed else 1


if __name__ == "__main__":
    raise SystemExit(main())
