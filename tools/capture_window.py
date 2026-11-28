# -*- coding: utf-8 -*-
"""用 PrintWindow 抓取程序窗口截图（不受遮挡影响），交付截图用。

用法：
    python tools/capture_window.py shots/main.png
    python tools/capture_window.py shots/main.png "风灵月影游戏管理器" "C:\\FLYYGLQ\\FlingGameManager.exe"
"""

from __future__ import annotations

import ctypes
import subprocess
import sys
import time
from ctypes import wintypes
from pathlib import Path

user32 = ctypes.windll.user32
gdi32 = ctypes.windll.gdi32
SRCCOPY = 0x00CC0020
PW_RENDERFULLCONTENT = 0x00000002
try:
    user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
except Exception:
    pass


def find_window(keyword: str) -> int:
    hits: list[int] = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def cb(hwnd, lparam):
        if not user32.IsWindowVisible(hwnd):
            return True
        buf = ctypes.create_unicode_buffer(512)
        user32.GetWindowTextW(hwnd, buf, 512)
        if keyword in buf.value:
            hits.append(hwnd)
        return True

    user32.EnumWindows(cb, 0)
    return hits[0] if hits else 0


def capture(hwnd: int, out_path: Path) -> bool:
    from PIL import Image

    rect = wintypes.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(rect))
    width, height = rect.right - rect.left, rect.bottom - rect.top
    if width <= 0 or height <= 0:
        return False
    hwnd_dc = user32.GetDC(hwnd)
    mem_dc = gdi32.CreateCompatibleDC(hwnd_dc)
    bitmap = gdi32.CreateCompatibleBitmap(hwnd_dc, width, height)
    old = gdi32.SelectObject(mem_dc, bitmap)
    ok = user32.PrintWindow(hwnd, mem_dc, PW_RENDERFULLCONTENT)
    if not ok:
        gdi32.BitBlt(mem_dc, 0, 0, width, height, hwnd_dc, 0, 0, SRCCOPY)
    bmi = ctypes.create_string_buffer(40)
    ctypes.memset(bmi, 0, 40)
    ctypes.c_uint32.from_buffer(bmi, 0).value = 40
    ctypes.c_int32.from_buffer(bmi, 4).value = width
    ctypes.c_int32.from_buffer(bmi, 8).value = -height
    ctypes.c_uint16.from_buffer(bmi, 12).value = 1
    ctypes.c_uint16.from_buffer(bmi, 14).value = 32
    buffer = ctypes.create_string_buffer(width * height * 4)
    lines = gdi32.GetDIBits(mem_dc, bitmap, 0, height, buffer, bmi, 0)
    gdi32.SelectObject(mem_dc, old)
    gdi32.DeleteObject(bitmap)
    gdi32.DeleteDC(mem_dc)
    user32.ReleaseDC(hwnd, hwnd_dc)
    if not lines:
        return False
    Image.frombuffer("RGB", (width, height), buffer, "raw", "BGRX", 0, 1).save(out_path)
    print(f"saved {out_path} ({width}x{height})")
    return True


def main() -> int:
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("shots/window.png")
    keyword = sys.argv[2] if len(sys.argv) > 2 else "风灵月影游戏管理器"
    exe = sys.argv[3] if len(sys.argv) > 3 else ""
    proc = subprocess.Popen([exe]) if exe else None
    time.sleep(8 if exe else 1)
    hwnd = find_window(keyword)
    ok = capture(hwnd, out) if hwnd else False
    if proc is not None:
        proc.terminate()
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
