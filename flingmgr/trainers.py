"""修改器下载 / 安装 / 启动 / 更新检查。

两个来源（风灵月影、小幸）共用同一套流程；具体抓取/下载由各自 source 模块负责。
旧版（v1.6.1）的 trainers/<slug>/ 目录布局与 trainer-info.json 字段保持兼容，
所以升级到 2.0 后老用户已下载的修改器仍然能被识别。
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
import shutil
import subprocess
import sys
import time
import zipfile
from pathlib import Path
from typing import Any, Callable

from . import paths
from .config import Config, TrainerRegistry
from .models import TrainerEntry, parse_version

log = logging.getLogger(__name__)

ProgressCb = Callable[[int, int], None]
StatusCb = Callable[[str], None]

CREATE_NO_WINDOW = 0x08000000
_ARCHIVE_SUFFIXES = {".zip", ".7z", ".rar", ".tar", ".gz", ".tgz"}
_EXE_SUFFIXES = {".exe"}
_BAD_FILENAME = re.compile(r'[\\/:*?"<>|\r\n]+')


def source_module(source: str):
    """延迟导入来源模块，缺失时给出清晰错误。"""
    if source == "fling":
        from .fling import source as mod

        return mod
    if source == "xiaoxing":
        from .xiaoxing import source as mod

        return mod
    raise ValueError(f"未知修改器来源：{source}")


def safe_filename(name: str, fallback: str = "trainer.exe") -> str:
    cleaned = _BAD_FILENAME.sub("_", (name or "").strip()).strip(" .")
    return cleaned or fallback


def _tail(data: bytes | str | None, limit: int = 400) -> str:
    if not data:
        return ""
    if isinstance(data, bytes):
        data = data.decode("utf-8", "replace")
    return data[-limit:].strip()


def sha256_file(path: Path, chunk: int = 1 << 20) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            data = fh.read(chunk)
            if not data:
                break
            digest.update(data)
    return digest.hexdigest()


def now_text() -> str:
    return time.strftime("%Y-%m-%d %H:%M")


class TrainerManager:
    def __init__(self, config: Config, registry: TrainerRegistry):
        self.config = config
        self.registry = registry

    # ---- 目录 -----------------------------------------------------
    def folder_name(self, entry: TrainerEntry) -> str:
        if entry.source == "fling":
            return entry.slug
        return f"{entry.source}-{entry.slug}"

    def entry_dir(self, entry: TrainerEntry) -> Path:
        return self.config.trainer_root() / self.folder_name(entry)

    def info_path(self, entry: TrainerEntry) -> Path:
        return self.entry_dir(entry) / "trainer-info.json"

    # ---- 目录 / 详情 / 更新检查 ------------------------------------
    def catalog(self, source: str, refresh: bool = False, status: StatusCb | None = None) -> list[TrainerEntry]:
        mod = source_module(source)
        return mod.catalog(refresh=refresh, config=self.config, progress=status)

    def detail(self, entry: TrainerEntry) -> dict[str, Any]:
        mod = source_module(entry.source)
        return mod.detail(entry, config=self.config)

    def installed_info(self, entry: TrainerEntry) -> dict[str, Any] | None:
        return self.registry.get(entry.key)

    def exe_of(self, entry: TrainerEntry) -> Path | None:
        info = self.installed_info(entry)
        if info:
            raw = str(info.get("path") or "")
            if raw:
                path = Path(raw)
                if path.exists():
                    return path
        exe = self._find_exe(self.entry_dir(entry))
        return exe

    def check_update(self, entry: TrainerEntry) -> dict[str, Any]:
        """比对站点最新版本与本地记录；结果写回登记表。"""
        info = self.installed_info(entry)
        if not info:
            return {"state": "not-installed"}
        try:
            detail = self.detail(entry)
        except Exception as exc:  # 网络/解析失败不该让界面崩
            log.warning("检查更新失败 %s: %s", entry.key, exc)
            return {"state": "error", "message": f"检查失败：{exc}"}
        versions = detail.get("versions") or []
        latest = versions[0] if versions else {}
        latest_version = str(latest.get("version") or "")
        latest_date = str(latest.get("file_date") or "")
        latest_title = str(latest.get("file_title") or "")
        info = dict(info)
        info["latest_version"] = latest_version
        info["latest_date"] = latest_date
        info["latest_title"] = latest_title
        info["checked_at"] = now_text()
        self.registry.put(entry.key, info)
        self.registry.save()
        changed = False
        cur_version = parse_version(str(info.get("version") or "")) or str(info.get("version") or "")
        new_version = parse_version(latest_version) or latest_version
        if latest_date and latest_date != str(info.get("file_date") or ""):
            changed = True
        if new_version and new_version != cur_version:
            changed = True
        if latest_title and latest_title != str(info.get("file_title") or ""):
            changed = True
        if changed and (latest_date or latest_version):
            return {
                "state": "update",
                "latest_version": latest_version,
                "latest_date": latest_date,
                "current_version": info.get("version", ""),
                "current_date": info.get("file_date", ""),
            }
        return {"state": "latest", "latest_version": latest_version, "latest_date": latest_date}

    # ---- 下载安装 --------------------------------------------------
    def install(
        self,
        entry: TrainerEntry,
        version: str | None = None,
        progress: ProgressCb | None = None,
        status: StatusCb | None = None,
    ) -> dict[str, Any]:
        mod = source_module(entry.source)
        dest = self.entry_dir(entry)
        dest.mkdir(parents=True, exist_ok=True)
        if status:
            status(f"正在下载「{entry.display_title}」…")
        result = mod.download(
            entry,
            dest,
            version=version,
            config=self.config,
            progress=progress,
        )
        if result.get("kind") == "manual":
            return result

        path = Path(str(result.get("path") or ""))
        if not path.exists():
            raise RuntimeError("下载完成但找不到文件")
        if path.suffix.lower() in _ARCHIVE_SUFFIXES:
            if status:
                status("正在解压…")
            extracted = self._extract(path, dest)
            if self.config.keep_archive is False:
                try:
                    path.unlink()
                except OSError:
                    pass
            exe = self._find_exe(extracted)
        else:
            exe = path

        if not exe:
            raise RuntimeError("下载包里没有找到修改器 exe")

        info: dict[str, Any] = {
            "source": entry.source,
            "slug": entry.slug,
            "title": entry.title,
            "title_zh": entry.extra.get("title_zh", ""),
            "game": entry.game_name,
            "version": parse_version(str(result.get("version") or ""))
            or str(entry.version or "")
            or parse_version(exe.name),
            "file_title": result.get("file_title") or path.name,
            "options": int(result.get("options") or entry.options or 0),
            "file_date": result.get("file_date") or entry.file_date,
            "path": str(exe),
            "archive": str(path) if path.suffix.lower() in _ARCHIVE_SUFFIXES else "",
            "downloaded_at": now_text(),
            "sha256": result.get("sha256") or sha256_file(exe),
            "size_bytes": int(exe.stat().st_size),
            "archive_size": int(result.get("size_bytes") or 0),
            "trainer_url": entry.url,
            "checked_at": now_text(),
        }
        self.registry.put(entry.key, info)
        self.registry.save()
        # 同目录再写一份，方便直接拷走整个文件夹
        from . import cache

        cache.save_json(self.info_path(entry), info)
        if status:
            status(f"已安装「{entry.display_title}」")
        return {"kind": "installed", "path": str(exe), "info": info}

    def _extract(self, archive: Path, dest: Path) -> Path:
        """解压 zip / 7z / rar / tar 到 dest/payload 子目录。

        小幸的修改器大多是 .rar（solid），Windows 自带的 tar 解不了，
        所以按「zipfile → 7-Zip → UnRAR → WinRAR → bsdtar」顺序尝试。
        """
        target = dest / "payload"
        if target.exists():
            shutil.rmtree(target, ignore_errors=True)
        target.mkdir(parents=True, exist_ok=True)
        suffix = archive.suffix.lower()
        if suffix == ".zip":
            try:
                with zipfile.ZipFile(archive) as zf:
                    for member in zf.infolist():
                        name = member.filename.replace("\\", "/")
                        if name.startswith("/") or ".." in Path(name).parts:
                            continue
                        zf.extract(member, target)
                return target
            except Exception as exc:
                log.warning("zipfile 解压失败，改用外部工具：%s", exc)

        for label, cmd in self._archive_commands(archive, target):
            try:
                proc = subprocess.run(
                    cmd,
                    capture_output=True,
                    creationflags=CREATE_NO_WINDOW if sys.platform.startswith("win") else 0,
                )
            except Exception as exc:
                log.debug("%s 不可用：%s", label, exc)
                continue
            if proc.returncode == 0:
                log.info("用 %s 解压成功：%s", label, archive.name)
                return target
            log.debug("%s 解压失败（%s）：%s", label, proc.returncode, _tail(proc.stderr))

        hint = "（.rar 需要 7-Zip 或 WinRAR）" if suffix == ".rar" else ""
        raise RuntimeError(
            f"无法解压 {archive.name}{hint}。请安装 7-Zip（https://www.7-zip.org/）后重试，"
            "或手动解压把修改器 exe 放进修改器目录。"
        )

    def _archive_commands(self, archive: Path, target: Path) -> list[tuple[str, list[str]]]:
        """返回可尝试的解压命令（命令名 → argv）。"""
        commands: list[tuple[str, list[str]]] = []
        env = os.environ
        seven_candidates = [
            shutil.which("7z"),
            shutil.which("7za"),
            r"C:\Program Files\7-Zip\7z.exe",
            r"C:\Program Files (x86)\7-Zip\7z.exe",
            os.path.join(env.get("ProgramW6432", r"C:\Program Files"), "7-Zip", "7z.exe"),
            os.path.join(env.get("LOCALAPPDATA", ""), "Programs", "7-Zip", "7z.exe"),
        ]
        for candidate in seven_candidates:
            if candidate and Path(candidate).exists():
                commands.append(("7-Zip", [candidate, "x", "-y", f"-o{target}", str(archive)]))
                break
        unrar = shutil.which("unrar") or r"C:\Program Files\WinRAR\UnRAR.exe"
        if Path(unrar).exists():
            commands.append(("UnRAR", [unrar, "x", "-y", str(archive), str(target) + os.sep]))
        winrar = shutil.which("winrar") or r"C:\Program Files\WinRAR\WinRAR.exe"
        if Path(winrar).exists():
            commands.append(("WinRAR", [winrar, "x", "-y", str(archive), str(target) + os.sep]))
        tar = shutil.which("tar") if sys.platform.startswith("win") else shutil.which("bsdtar")
        if tar:
            commands.append(("bsdtar", [tar, "-xf", str(archive), "-C", str(target)]))
        return commands

    def _find_exe(self, root: Path) -> Path | None:
        if not root.exists():
            return None
        candidates: list[Path] = []
        for path in root.rglob("*"):
            if path.is_file() and path.suffix.lower() in _EXE_SUFFIXES:
                candidates.append(path)
        if not candidates:
            return None

        def score(path: Path) -> tuple[int, int, int]:
            name = path.name.lower()
            return (
                1 if "trainer" in name else 0,
                1 if path.parent == root else 0,
                path.stat().st_size,
            )

        candidates.sort(key=score, reverse=True)
        return candidates[0]

    # ---- 启动 / 卸载 ----------------------------------------------
    def launch(self, entry: TrainerEntry, as_admin: bool = False) -> dict[str, Any]:
        exe = self.exe_of(entry)
        if not exe:
            return {"ok": False, "message": "还没下载该修改器"}
        workdir = str(exe.parent)
        try:
            if as_admin:
                if not sys.platform.startswith("win"):
                    return {"ok": False, "message": "仅 Windows 支持管理员启动"}
                import ctypes

                result = ctypes.windll.shell32.ShellExecuteW(
                    None, "runas", str(exe), None, workdir, 1
                )
                if result <= 32:
                    return {"ok": False, "message": f"提权启动失败（{result}）"}
                return {"ok": True, "admin": True}
            flags = CREATE_NO_WINDOW if sys.platform.startswith("win") else 0
            subprocess.Popen(
                [str(exe)],
                cwd=workdir,
                close_fds=True,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=flags,
            )
            return {"ok": True, "admin": False}
        except Exception as exc:
            log.warning("启动修改器失败 %s: %s", exe, exc)
            return {"ok": False, "message": f"启动失败：{exc}"}

    def uninstall(self, entry: TrainerEntry) -> bool:
        folder = self.entry_dir(entry)
        ok = True
        try:
            if folder.exists():
                shutil.rmtree(folder, ignore_errors=True)
        except Exception as exc:
            log.warning("删除修改器目录失败 %s: %s", folder, exc)
            ok = False
        self.registry.remove(entry.key)
        self.registry.save()
        return ok

    # ---- 辅助 ------------------------------------------------------
    def open_page(self, entry: TrainerEntry) -> None:
        import webbrowser

        webbrowser.open(entry.url)

    def open_folder(self, entry: TrainerEntry) -> None:
        folder = self.entry_dir(entry)
        folder.mkdir(parents=True, exist_ok=True)
        if sys.platform.startswith("win"):
            os.startfile(str(folder))  # noqa: S606
