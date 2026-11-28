"""Steam 官方中文名（读取 Steam 客户端本地缓存 appcache/appinfo.vdf）。

为什么不用 Web API：Steam 商店接口在本机走 TLS 会证书校验失败（代理/网络环境导致），
而 Steam 客户端的 appinfo.vdf 里本来就有每个游戏的官方多语言名
（``appinfo.common.name_localized.schinese``），完全离线、瞬间可用，还能覆盖
“库里未安装”的游戏，所以优先用它。

appinfo.vdf 结构（v28 / v29+ 都兼容）：
- 头部：magic(uint32) + universe(uint32)；v29+ 后面多一个 int64 指向字符串表
- 每条记录：appid(uint32) + size(uint32) + 60 字节头（v29+）/ 40 字节头（v28）
  + 二进制 VDF 数据（size 已经包含头，所以记录结束位置 = 起点 + 8 + size）
- v29+ 的 key 是字符串表下标（uint32），v28 是 null 结尾的 key 字符串

解析结果按 appinfo.vdf 的 (mtime, size) 缓存到数据目录 steam_names_zh.json，
Steam 更新缓存后会自动重建。
"""

from __future__ import annotations

import json
import os
import re
import struct
import time
from pathlib import Path

from . import cache, paths
from .logging_setup import get_logger

log = get_logger(__name__)

CACHE_NAME = "steam_names_zh.json"
_CJK = re.compile(r"[\u4e00-\u9fff]")
_MAGIC_V28 = 0x07564428
_HEADER_OFFSETS = (60, 40, 68, 48)  # v29+ / v28 / 兜底


def has_cjk(text: str) -> bool:
    return bool(_CJK.search(text or ""))


# ---------------------------------------------------------------- 定位
def _registry_value(root: str, path: str, name: str) -> str:
    try:
        import winreg  # type: ignore

        with winreg.OpenKey(getattr(winreg, root), path) as key:
            value, _ = winreg.QueryValueEx(key, name)
            return str(value or "")
    except Exception:
        return ""


def steam_install_path() -> Path | None:
    """Steam 安装目录（注册表优先，再试常见路径）。"""
    candidates: list[str] = []
    for root, path, name in (
        ("HKEY_CURRENT_USER", r"Software\Valve\Steam", "SteamPath"),
        ("HKEY_LOCAL_MACHINE", r"SOFTWARE\WOW6432Node\Valve\Steam", "InstallPath"),
        ("HKEY_LOCAL_MACHINE", r"SOFTWARE\Valve\Steam", "InstallPath"),
    ):
        value = _registry_value(root, path, name)
        if value:
            candidates.append(value)
    for env in ("ProgramFiles(x86)", "ProgramFiles"):
        base = os.environ.get(env)
        if base:
            candidates.append(os.path.join(base, "Steam"))
    candidates.extend([r"C:\Program Files (x86)\Steam", r"C:\Program Files\Steam"])
    for candidate in candidates:
        try:
            path = Path(candidate.replace("/", "\\"))
            if (path / "appcache" / "appinfo.vdf").is_file():
                return path
        except OSError:
            continue
    return None


def appinfo_path() -> Path | None:
    root = steam_install_path()
    if root is None:
        return None
    candidate = root / "appcache" / "appinfo.vdf"
    return candidate if candidate.is_file() else None


# ---------------------------------------------------------------- 解析
class _Reader:
    def __init__(self, buffer: bytes, table: list[str]):
        self.buf = buffer
        self.table = table

    def key(self, pos: int) -> tuple[str, int]:
        if self.table:
            (index,) = struct.unpack_from("<I", self.buf, pos)
            if index >= len(self.table):
                raise ValueError(f"字符串表下标越界：{index}")
            return self.table[index], pos + 4
        end = self.buf.index(b"\x00", pos)
        return self.buf[pos:end].decode("utf-8", "replace"), end + 1

    def parse(self, pos: int, out: dict) -> int:
        buf = self.buf
        while pos < len(buf):
            kind = buf[pos]
            pos += 1
            if kind in (0x08, 0x0A):
                return pos
            key, pos = self.key(pos)
            if kind == 0x00:
                child: dict = {}
                pos = self.parse(pos, child)
                out[key] = child
            elif kind == 0x01:
                end = buf.index(b"\x00", pos)
                out[key] = buf[pos:end].decode("utf-8", "replace")
                pos = end + 1
            elif kind == 0x02:
                out[key] = struct.unpack_from("<i", buf, pos)[0]
                pos += 4
            elif kind == 0x03:
                out[key] = struct.unpack_from("<f", buf, pos)[0]
                pos += 4
            elif kind == 0x07:
                out[key] = struct.unpack_from("<Q", buf, pos)[0]
                pos += 8
            elif kind == 0x09:
                out[key] = struct.unpack_from("<q", buf, pos)[0]
                pos += 8
            elif kind == 0x0B:
                (length,) = struct.unpack_from("<I", buf, pos)
                pos += 4 + length
                out[key] = None
            else:
                raise ValueError(f"未知的 VDF 类型 {kind}")
        raise ValueError("VDF 数据意外结束")


def _string_table(buffer: bytes, offset: int) -> list[str]:
    if offset <= 0 or offset + 4 > len(buffer):
        return []
    (count,) = struct.unpack_from("<I", buffer, offset)
    if count <= 0 or count > 2_000_000:
        return []
    pos = offset + 4
    table: list[str] = []
    for _ in range(count):
        try:
            end = buffer.index(b"\x00", pos)
        except ValueError:
            break
        table.append(buffer[pos:end].decode("utf-8", "replace"))
        pos = end + 1
    return table


def _parse_names(data: bytes) -> dict[str, str]:
    names: dict[str, str] = {}
    if len(data) < 16:
        return names
    magic, _universe = struct.unpack_from("<II", data, 0)
    pos = 8
    table: list[str] = []
    if magic > _MAGIC_V28:
        (table_offset,) = struct.unpack_from("<q", data, pos)
        pos += 8
        if table_offset > 0:
            table = _string_table(data, table_offset)
    reader = _Reader(data, table) if table else _Reader(data, [])
    parsed = 0
    while pos + 8 <= len(data):
        appid, size = struct.unpack_from("<II", data, pos)
        if appid == 0 or size == 0 or size > len(data):
            break
        end = pos + 8 + size
        if end > len(data) or size < 40:
            break
        tree: dict = {}
        if not table:
            # v28：key 是字符串，需要给它一份可读的 buffer
            reader = _Reader(data[pos + 8: end], [])
            payload = data[pos + 8: end]
            try:
                used = _Reader(payload, []).parse(0, tree)
            except Exception:
                used = -1
            ok = used == len(payload)
        else:
            payload = data
            ok = False
            for offset in _HEADER_OFFSETS:
                start = pos + 8 + offset
                if start >= end:
                    continue
                sub = _Reader(data, table)
                candidate: dict = {}
                try:
                    used = sub.parse(start, candidate)
                except Exception:
                    continue
                if used == end:
                    tree = candidate
                    ok = True
                    break
        if ok:
            appinfo = tree.get("appinfo") or {}
            common = appinfo.get("common") or {}
            if isinstance(common, dict):
                localized = common.get("name_localized") or {}
                zh = ""
                if isinstance(localized, dict):
                    for lang in ("schinese", "tchinese", "sChinese", "tChinese"):
                        value = localized.get(lang)
                        if isinstance(value, str) and has_cjk(value):
                            zh = value.strip()
                            break
                if not zh:
                    raw = common.get("name")
                    if isinstance(raw, str) and has_cjk(raw):
                        zh = raw.strip()
                if zh:
                    names[str(appid)] = zh
        parsed += 1
        pos = end
    log.info("Steam appinfo.vdf 解析完成：%d 条记录，%d 个中文名", parsed, len(names))
    return names


# ---------------------------------------------------------------- 对外
def localized_names(config=None, force: bool = False) -> dict[str, str]:
    """appid(str) → Steam 官方中文名。读本地缓存，必要时重建（按文件 mtime/size）。"""
    path = appinfo_path()
    if path is None:
        return {}
    try:
        stat = path.stat()
    except OSError:
        return {}
    cache_path = paths.data_dir() / CACHE_NAME
    stamp = {"appinfo": str(path), "mtime": int(stat.st_mtime), "size": int(stat.st_size)}
    if not force:
        cached = cache.load_json(cache_path, None)
        if isinstance(cached, dict) and cached.get("stamp") == stamp:
            names = cached.get("names")
            if isinstance(names, dict):
                return {str(k): str(v) for k, v in names.items()}
    started = time.time()
    try:
        data = path.read_bytes()
    except OSError as exc:
        log.warning("读取 appinfo.vdf 失败：%s", exc)
        return {}
    names = _parse_names(data)
    cache.save_json(cache_path, {"stamp": stamp, "names": names, "updated": time.strftime("%Y-%m-%d %H:%M")})
    log.info("Steam 中文名缓存已重建：%d 条，耗时 %.1fs", len(names), time.time() - started)
    return names
