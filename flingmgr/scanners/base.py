"""扫描层公共工具：VDF 解析、注册表读取、主 exe 定位、目录大小统计、进度回调。

约定：这里的函数都“不抛异常”——读不到就返回空值/空列表，由各平台扫描器
决定如何降级并给出中文状态栏提示。日志统一用 ``get_logger(__name__)``，
禁止 print 到 stdout。
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Callable, Iterable, Iterator

from ..logging_setup import get_logger
from ..models import compact

try:  # 扫描层只在 Windows 上使用；导入失败也不应炸掉整个程序
    import winreg
except Exception:  # pragma: no cover - 非 Windows 环境的兜底
    winreg = None

if winreg is not None:  # pragma: no branch - 正常 Windows 分支
    HKCU = winreg.HKEY_CURRENT_USER
    HKLM = winreg.HKEY_LOCAL_MACHINE
else:  # pragma: no cover
    HKCU = None
    HKLM = None

log = get_logger(__name__)

# 明显不是“游戏主程序”的 exe 名字（安装器 / 运行库 / 崩溃上报 / 反作弊服务）
NON_GAME_EXE = re.compile(
    r"^(?:"
    r"unins\d*|uninstall\w*|uninst\w*|setup\w*|install\w*|installer\w*"
    r"|update\w*|updater\w*|patcher\w*"
    r"|vcredist\w*|vc_redist\w*|dxsetup\w*|dxwebsetup\w*|directx\w*|dotnet\w*"
    r"|crashreport\w*|crashpad\w*|errorreport\w*|reportsender\w*"
    r"|ffmpeg\w*|7za|7z|makecab|cleanup"
    r"|steamerrorreporter|steamservice|steamwebhelper|steam"
    r"|epicwebhelper|easyanticheat\w*|battleye\w*|beservice\w*"
    r")$",
    re.IGNORECASE,
)

# 这些子目录里的 exe 不作为主程序候选（整目录都是运行库/工具）
EXE_SKIP_DIRS = {
    "redist",
    "redists",
    "redistributables",
    "_commonredist",
    "commonredist",
    "directx",
    "vcredist",
    "dotnet",
    "support",
    "thirdparty",
    "crashreporters",
    "crashreport",
    "installers",
}

# 若文件名夹带这些词且整段名字都很短，视为工具（例如 installer.exe / unins000.exe）
_MIN_GAME_STEM_LEN = 2


# ---------------------------------------------------------------- 文本 / VDF
def read_text(path: Path | str, default: str = "") -> str:
    """按常见编码读取文本；失败返回 default，绝不抛异常。"""
    try:
        data = Path(path).read_bytes()
    except OSError:
        return default
    for encoding in ("utf-8-sig", "utf-8", "cp1252", "utf-16"):
        try:
            return data.decode(encoding)
        except (UnicodeDecodeError, LookupError):
            continue
    return data.decode("utf-8", errors="ignore") or default


_VDF_TOKEN = re.compile(r'"((?:[^"\\]|\\.)*)"|([{}])')


def _vdf_unescape(text: str) -> str:
    return text.replace("\\\\", "\\").replace('\\"', '"').replace("\\n", "\n").replace("\\t", "\t")


def _vdf_block(tokens: list[tuple[str, str]], index: int) -> tuple[dict, int]:
    result: dict[str, object] = {}
    size = len(tokens)
    while index < size:
        kind, value = tokens[index]
        if kind == "brace":
            if value == "}":
                return result, index + 1
            index += 1
            continue
        key = value
        index += 1
        if index >= size:
            result[key] = ""
            break
        kind2, value2 = tokens[index]
        if kind2 == "brace" and value2 == "{":
            child, index = _vdf_block(tokens, index + 1)
            result[key] = child
        elif kind2 == "str":
            result[key] = value2
            index += 1
        else:  # 对不上的花括号：跳过，尽量把后面的键值救回来
            index += 1
    return result, index


def parse_vdf(text: str) -> dict:
    """解析 Valve KeyValues（libraryfolders.vdf / appmanifest_*.acf）。

    支持新旧两种 libraryfolders 格式；遇到坏数据尽量返回已解析部分。
    """
    tokens: list[tuple[str, str]] = []
    for match in _VDF_TOKEN.finditer(text or ""):
        if match.group(1) is not None:
            tokens.append(("str", _vdf_unescape(match.group(1))))
        else:
            tokens.append(("brace", match.group(2)))
    if not tokens:
        return {}
    parsed, _ = _vdf_block(tokens, 0)
    return parsed if isinstance(parsed, dict) else {}


def vdf_get(data: dict, key: str, default=None):
    """大小写不敏感地取一个 VDF 键。"""
    if not isinstance(data, dict):
        return default
    if key in data:
        return data[key]
    lowered = key.lower()
    for name, value in data.items():
        if str(name).lower() == lowered:
            return value
    return default


def vdf_find(data: dict, *keys: str, default=None):
    """逐层按键取值（大小写不敏感），任一层缺失返回 default。"""
    current = data
    for key in keys:
        if not isinstance(current, dict):
            return default
        current = vdf_get(current, key)
        if current is None:
            return default
    return current


# ---------------------------------------------------------------- 路径
def to_path(value) -> Path | None:
    """把配置/注册表里的路径字符串变成 Path；空值返回 None。"""
    text = str(value or "").strip().strip('"').strip()
    if not text:
        return None
    try:
        text = os.path.expandvars(os.path.expanduser(text)).replace("/", "\\")
    except Exception:
        pass
    try:
        return Path(text)
    except (OSError, ValueError):
        return None


def path_key(path: Path | str | None) -> str:
    """路径比较用的归一化键（Windows 大小写不敏感）。"""
    if not path:
        return ""
    try:
        return os.path.normcase(os.path.abspath(str(path)))
    except (OSError, ValueError):
        return str(path).lower()


def unique_paths(paths: Iterable[Path | str | None]) -> list[Path]:
    """去重且保持顺序的路径列表。"""
    out: list[Path] = []
    seen: set[str] = set()
    for item in paths:
        path = item if isinstance(item, Path) else to_path(item)
        if path is None:
            continue
        key = path_key(path)
        if not key or key in seen:
            continue
        seen.add(key)
        out.append(path)
    return out


# ---------------------------------------------------------------- 注册表
def reg_value(hive, subkey: str, name: str = "", default: str = "") -> str:
    """读一个注册表字符串值；不存在/无权限返回 default。"""
    if winreg is None or hive is None:
        return default
    try:
        with winreg.OpenKey(hive, subkey) as key:
            value, _kind = winreg.QueryValueEx(key, name)
    except OSError:
        return default
    if isinstance(value, bytes):
        try:
            return value.decode("utf-16-le", errors="ignore").strip("\x00") or default
        except Exception:
            return default
    text = str(value).strip()
    return text or default


def reg_values(hive, subkey: str, limit: int = 128) -> dict[str, str]:
    """读一个注册表键下的全部字符串值，键名统一小写。"""
    if winreg is None or hive is None:
        return {}
    out: dict[str, str] = {}
    try:
        with winreg.OpenKey(hive, subkey) as key:
            index = 0
            while index < limit:
                try:
                    name, value, _kind = winreg.EnumValue(key, index)
                except OSError:
                    break
                index += 1
                if not name:
                    continue
                if isinstance(value, bytes):
                    try:
                        value = value.decode("utf-16-le", errors="ignore").strip("\x00")
                    except Exception:
                        value = ""
                out[str(name).lower()] = str(value).strip()
    except OSError:
        return {}
    return out


def reg_subkeys(hive, subkey: str, limit: int = 512) -> list[str]:
    """列出一个注册表键的子键名；不存在/无权限返回空列表。"""
    if winreg is None or hive is None:
        return []
    names: list[str] = []
    try:
        with winreg.OpenKey(hive, subkey) as key:
            index = 0
            while index < limit:
                try:
                    name = winreg.EnumKey(key, index)
                except OSError:
                    break
                index += 1
                names.append(str(name))
    except OSError:
        return []
    return names


# ---------------------------------------------------------------- exe / 大小
def iter_exes(root: Path | str, max_depth: int = 3) -> Iterator[tuple[Path, int]]:
    """递归列出目录下的 .exe（默认最多 3 层），返回 (路径, 相对深度)。"""
    root_path = to_path(root) if not isinstance(root, Path) else root
    if root_path is None:
        return
    stack: list[tuple[Path, int]] = [(root_path, 0)]
    while stack:
        current, depth = stack.pop()
        try:
            with os.scandir(current) as scanner:
                entries = sorted(scanner, key=lambda entry: entry.name.lower())
        except OSError:
            continue
        subdirs: list[Path] = []
        for entry in entries:
            try:
                if entry.is_dir(follow_symlinks=False):
                    subdirs.append(Path(entry.path))
                elif entry.is_file(follow_symlinks=False) and entry.name.lower().endswith(".exe"):
                    yield Path(entry.path), depth
            except OSError:
                continue
        if depth < max_depth:
            for subdir in reversed(subdirs):
                stack.append((subdir, depth + 1))


def is_game_exe_name(stem: str) -> bool:
    """粗略判断一个 exe 文件名是否“像游戏主程序”。"""
    stem = (stem or "").strip()
    if len(stem) < _MIN_GAME_STEM_LEN:
        return False
    return not NON_GAME_EXE.match(stem)


def pick_main_exe(install_dir: Path | str | None, name_hint: str = "") -> str:
    """在游戏目录里挑最像“主程序”的 exe，返回绝对路径（找不到返回空串）。

    打分规则（从高到低）：
    * ``bin/x64``、``bin/win64`` 里的 exe（UE / 多数 3A 的标准位置）
    * 文件名与游戏名（或目录名）紧凑形式完全一致
    * 根目录的 exe
    * 名字里带 launcher / prelauncher（通常是官方启动器）
    同时排除安装器、运行库、崩溃上报等 exe，以及运行库子目录里的 exe。
    """
    root = to_path(install_dir) if not isinstance(install_dir, Path) else install_dir
    if root is None or not root.is_dir():
        return ""
    hint = compact(name_hint or root.name)

    best_key: tuple | None = None
    best_path = ""
    for path, depth in iter_exes(root, max_depth=3):
        try:
            parts = tuple(part.lower() for part in path.relative_to(root).parts[:-1])
        except ValueError:
            continue
        if any(part in EXE_SKIP_DIRS for part in parts):
            continue
        stem = path.stem
        if not is_game_exe_name(stem):
            continue

        score = 0
        if parts == ("bin", "x64") or parts == ("bin", "win64"):
            score += 50
        compact_stem = compact(stem)
        if hint and compact_stem == hint:
            score += 40
        if not parts:
            score += 20
        if "launcher" in stem.lower() or "launcher" in compact_stem:
            score += 30
        score -= depth * 2

        key = (-score, depth, len(stem), str(path).lower())
        if best_key is None or key < best_key:
            best_key = key
            best_path = str(path)
    return best_path


def dir_size(path: Path | str | None) -> int:
    """统计目录总字节数（跳过无权限项，绝不抛异常）。"""
    root = to_path(path) if not isinstance(path, Path) else path
    if root is None or not root.is_dir():
        return 0
    total = 0
    try:
        for current, _dirs, files in os.walk(root, onerror=lambda _err: None):
            for name in files:
                try:
                    total += os.path.getsize(os.path.join(current, name))
                except OSError:
                    continue
    except OSError:
        return total
    return total


# ---------------------------------------------------------------- 回调 / 格式化
def notify(progress: Callable[[str], None] | None, message: str) -> None:
    """安全地回调状态栏文案（回调自身出错不影响扫描）。"""
    if progress is None:
        return
    try:
        progress(message)
    except Exception:  # pragma: no cover - UI 关闭/异常时的兜底
        log.debug("进度回调失败：%s", message, exc_info=True)


def format_size(size_bytes: int) -> str:
    """字节数转成人看的大小。"""
    size = float(size_bytes or 0)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024 or unit == "TB":
            if unit == "B":
                return f"{int(size)} B"
            return f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} TB"
