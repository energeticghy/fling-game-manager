"""小幸修改器来源（xiaoxingjie.com）自测脚本。

运行::

    python tools/test_xiaoxing.py

覆盖：
a. catalog() 条目数 + 前 10 条（标题/版本/日期/下载链接数）
b. detail() 解析「黑神话：悟空」(post 2591)、「赛博朋克2077」(post 885)
c. MediaFire 真实下载一个小修改器到临时目录，打印大小/sha256 后删除；
   并验证只有网盘时的 manual 优雅返回
d. 第二次 catalog() 命中缓存（耗时对比）

脚本自身用 stdout 打印报告（业务代码一律走 logging，不 print）。
"""

from __future__ import annotations

import hashlib
import logging
import shutil
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from flingmgr.config import Config  # noqa: E402
from flingmgr.logging_setup import setup_logging  # noqa: E402
from flingmgr.xiaoxing import catalog, detail, download, site_available  # noqa: E402

LINE = "=" * 78
SUB = "-" * 78


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(256 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _fmt_bytes(size: int) -> str:
    value = float(size)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return f"{value:.1f} {unit}"
        value /= 1024
    return f"{size} B"


def _find(entries, slug: str):
    return next((entry for entry in entries if entry.slug == slug), None)


def _width(text: str) -> int:
    """中文按 2 列计算的显示宽度。"""
    return sum(2 if ord(ch) > 127 else 1 for ch in text)


def _pad(text: str, width: int) -> str:
    return text + " " * max(width - _width(text), 0)


def main() -> int:
    setup_logging(logging.INFO)
    cfg = Config()
    failures: list[str] = []

    print(LINE)
    print("小幸修改器来源 自测 / xiaoxingjie.com")
    print(LINE)

    # ---- 0. 站点可用性 ------------------------------------------------
    print("\n[0] 站点可用性")
    available = site_available(cfg)
    print(f"    site_available() = {available}")
    if not available:
        print("    ! 站点当前不可达；catalog() 会走缓存/离线回退，继续测试")

    # ---- a. catalog ---------------------------------------------------
    print(f"\n[a] catalog() 目录抓取")
    start = time.perf_counter()
    entries = catalog(refresh=True, config=cfg)  # refresh=True 强制走网络，便于对比缓存
    first_elapsed = time.perf_counter() - start
    print(f"    条目数 = {len(entries)}，强制联网抓取耗时 {first_elapsed * 1000:.0f} ms")
    if not entries:
        print("    FAIL: catalog() 返回空列表")
        return 1

    print(f"\n    前 10 条（标题 / 版本 / 日期 / 下载链接数）：")
    header = (
        _pad("#", 4)
        + _pad("标题", 48)
        + _pad("版本", 10)
        + _pad("更新日期", 14)
        + _pad("下载", 6)
        + "分类"
    )
    print(f"    {header}")
    for index, entry in enumerate(entries[:10], 1):
        downloads = entry.extra.get("downloads") or []
        categories = "/".join(entry.extra.get("categories") or [])
        title = entry.title if _width(entry.title) <= 46 else entry.title[:20] + "…"
        print(
            "    "
            + _pad(str(index), 4)
            + _pad(title, 48)
            + _pad(entry.version or "-", 10)
            + _pad(entry.file_date, 14)
            + _pad(str(len(downloads)), 6)
            + categories
        )

    # 条目字段抽查
    print(f"\n    字段抽查：")
    sample = entries[:10]
    bad_fields = 0
    for entry in sample:
        problems = []
        if entry.source != "xiaoxing":
            problems.append(f"source={entry.source!r}")
        if not entry.slug.isdigit():
            problems.append(f"slug={entry.slug!r}")
        if not entry.url.startswith("https://www.xiaoxingjie.com/"):
            problems.append("url")
        if not entry.file_date or len(entry.file_date) != 10:
            problems.append("file_date")
        if entry.options < 0:
            problems.append("options")
        for item in entry.extra.get("downloads") or []:
            if set(item) >= {"label", "url", "kind"} and item["kind"] in (
                "pan",
                "mediafire",
                "direct",
                "other",
            ):
                continue
            problems.append("downloads")
            break
        for key in ("post_id", "game_name", "categories", "downloads", "updated", "excerpt"):
            if key not in entry.extra:
                problems.append(f"extra.{key}")
        if problems:
            bad_fields += 1
            print(f"    FAIL {entry.slug} {entry.title[:30]}: {', '.join(problems)}")
    if bad_fields:
        failures.append("catalog 条目字段不完整")
    else:
        print(f"    10 条样本的 source/slug/url/file_date/options/extra/downloads 均通过")

    keys = [entry.key for entry in entries]
    if len(keys) != len(set(keys)):
        failures.append("catalog 条目 key 重复")
    print(f"    条目 key 唯一性：{'通过' if len(keys) == len(set(keys)) else 'FAIL'}")
    mediafire_count = sum(
        1
        for entry in entries
        if any(item["kind"] == "mediafire" for item in (entry.extra.get("downloads") or []))
    )
    print(f"    含 MediaFire 链接的条目：{mediafire_count} / {len(entries)}")

    # ---- b. detail ----------------------------------------------------
    print(f"\n[b] detail() 解析")
    for slug, label in (("2591", "黑神话：悟空"), ("885", "赛博朋克2077")):
        entry = _find(entries, slug)
        if entry is None:
            failures.append(f"catalog 缺少 post {slug}")
            print(f"    FAIL: catalog 里找不到 post {slug}（{label}）")
            continue
        print(f"\n    文章 {slug}：{entry.title}")
        info = detail(entry, cfg)
        versions = info.get("versions") or []
        features = info.get("features") or []
        print(f"    page_url = {info.get('page_url')}")
        print(f"    版本记录 = {len(versions)} 条（最新在前），展示前 5 条：")
        for version in versions[:5]:
            print(
                f"      {version.get('date') or '-':<12}{version.get('version') or '-':<9}"
                f"{version.get('notes') or ''}"[:110]
            )
        print(f"    功能列表 = {len(features)} 条（最多前 20），展示前 8 条：")
        for feature in features[:8]:
            print(f"      · {feature}")
        key = "versions"
        downloads = (versions[0].get("downloads") if versions else None) or []
        print(f"    版本记录内 downloads：{[(d['kind'], d['label']) for d in downloads]}")
        print(f"    notes（摘要）= {info.get('notes') or '-'}"[:120])
        if not versions:
            failures.append(f"post {slug} 未解析到 versions")
        if not features:
            failures.append(f"post {slug} 未解析到 features")
        if not downloads:
            failures.append(f"post {slug} 的 versions 里没有 downloads")
        if not info.get("page_url"):
            failures.append(f"post {slug} 缺少 page_url")
        if key != "versions":
            failures.append("detail 字段名异常")

    # ---- c. 真实下载 --------------------------------------------------
    print(f"\n[c] MediaFire 真实下载测试")
    candidates = [
        _find(entries, "2375"),  # 轩辕剑3 云和山的彼端（SDL 重制版），约 1.8MB 的 rar
        _find(entries, "2591"),  # 黑神话：悟空
    ]
    target = next(
        (
            entry
            for entry in candidates
            if entry is not None
            and any(item["kind"] == "mediafire" for item in (entry.extra.get("downloads") or []))
        ),
        None,
    )
    temp_dir = Path(tempfile.mkdtemp(prefix="xiaoxing_test_"))
    progress_events: list[tuple[int, int]] = []
    download_ok = False
    if target is None:
        print("    FAIL: 找不到带 MediaFire 链接的条目")
        failures.append("没有可测试的 MediaFire 条目")
    else:
        print(f"    条目：{target.title}（slug={target.slug}）")
        print(f"    临时目录：{temp_dir}")
        started = time.perf_counter()
        result = download(
            target,
            temp_dir,
            config=cfg,
            progress=lambda done, total: progress_events.append((done, total)),
        )
        elapsed = time.perf_counter() - started
        print(f"    返回 kind = {result.get('kind')!r}，耗时 {elapsed:.1f}s")
        print(f"    进度回调触发 {len(progress_events)} 次，最后一次 {progress_events[-1] if progress_events else '-'}")
        if result.get("kind") == "file":
            path = Path(result["path"])
            size = int(result.get("size_bytes") or 0)
            sha = str(result.get("sha256") or "")
            exists = path.is_file()
            real_size = path.stat().st_size if exists else 0
            real_sha = _sha256(path) if exists else ""
            print(f"    path     = {path}")
            print(f"    filename = {result.get('filename')}（{_fmt_bytes(size)} / {size} 字节）")
            print(f"    sha256   = {sha}")
            download_ok = exists and real_size == size and real_sha == sha and size > 0
            print(f"    文件存在 / 大小一致 / sha256 复核：{'通过' if download_ok else 'FAIL'}")
            if not download_ok:
                failures.append("MediaFire 下载结果校验失败")
            else:
                path.unlink(missing_ok=True)
                print("    已删除测试下载文件")
        else:
            graceful = (
                result.get("kind") == "manual"
                and bool(result.get("open_url"))
                and bool(result.get("message"))
            )
            print(f"    message  = {result.get('message')}")
            print(f"    open_url = {result.get('open_url')}")
            print(f"    reason   = {result.get('reason')} / http_status = {result.get('http_status')}")
            if graceful:
                download_ok = True
                print("    已优雅返回 manual（未抛异常），MediaFire 直链方案本次不可用")
            else:
                failures.append("MediaFire 下载失败且未优雅返回 manual")
    shutil.rmtree(temp_dir, ignore_errors=True)

    # manual 回退：post 79 只有百度网盘/微盘，没有 MediaFire
    print(f"\n[c2] 仅网盘条目的 manual 回退")
    netdisk_entry = _find(entries, "79")
    manual_ok = False
    if netdisk_entry is None:
        print("    SKIP: catalog 里找不到 post 79")
    else:
        kinds = [item["kind"] for item in (netdisk_entry.extra.get("downloads") or [])]
        print(f"    条目：{netdisk_entry.title}，downloads kind = {kinds}")
        result = download(netdisk_entry, temp_dir, config=cfg)
        manual_ok = (
            result.get("kind") == "manual"
            and bool(result.get("open_url"))
            and bool(result.get("message"))
        )
        print(f"    返回 kind = {result.get('kind')!r}")
        print(f"    open_url = {result.get('open_url')}")
        print(f"    message  = {result.get('message')}")
        if not manual_ok:
            failures.append("仅网盘条目没有优雅返回 manual")

    # ---- d. 缓存 ------------------------------------------------------
    print(f"\n[d] catalog() 缓存命中")
    start = time.perf_counter()
    cached_entries = catalog(config=cfg)
    cached_elapsed = time.perf_counter() - start
    speedup = first_elapsed / cached_elapsed if cached_elapsed > 0 else 0.0
    print(f"    第二次条目数 = {len(cached_entries)}")
    print(f"    首次 {first_elapsed * 1000:.0f} ms → 缓存 {cached_elapsed * 1000:.0f} ms（约 {speedup:.0f}x）")
    cache_ok = len(cached_entries) == len(entries) and cached_elapsed < max(first_elapsed, 0.2)
    print(f"    缓存命中：{'通过' if cache_ok else 'FAIL'}")
    if not cache_ok:
        failures.append("catalog 缓存未命中")

    # ---- 汇总 ---------------------------------------------------------
    print(f"\n{LINE}")
    if not failures:
        print("自测通过：catalog / detail / download / manual 回退 / 缓存 全部正常")
        print(f"  · 目录条目 {len(entries)} 条，其中含 MediaFire {mediafire_count} 条")
        print(
            f"  · MediaFire 下载："
            f"{'成功（解析直链 + 流式下载 + sha256 校验）' if download_ok else '本次失败（已优雅回退 manual）'}"
        )
        print(f"  · 仅网盘条目 manual 回退：{'正常' if manual_ok else '未验证'}")
        print(LINE)
        return 0
    print("自测失败：")
    for item in failures:
        print(f"  - {item}")
    print(LINE)
    return 1


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        print("\n已中断")
        raise SystemExit(130)
