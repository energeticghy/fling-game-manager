"""界面主题：颜色、字体、缩放。所有界面模块共用。"""

from __future__ import annotations

import ctypes
import sys

# ---- 调色板 -------------------------------------------------------
ACCENT = "#3b6ef5"
ACCENT_DARK = "#2a55cc"
ACCENT_SOFT = "#e6edff"
TEXT = "#1e2430"
TEXT_MUTED = "#5c6573"
TEXT_FAINT = "#8a93a2"
TEXT_ON_ACCENT = "#ffffff"

OK = "#1f9d63"
OK_SOFT = "#e3f6ec"
WARN = "#e08a1e"
WARN_SOFT = "#fdf0dc"
INFO = "#2f78d8"
INFO_SOFT = "#e4eefc"
DANGER = "#d64545"
DANGER_SOFT = "#fbe5e5"

PANEL_FALLBACK = "#eef1f6"
HEADER_BG = "#dfe5ee"
ROW_LINE = "#b9c2d0"
SCROLLBAR = "#9aa6b8"

# 半透明叠加用（PIL RGBA），值是 alpha
ROW_ALT_ALPHA = 14
ROW_HOVER_ALPHA = 26
ROW_SELECT_ALPHA = 46
HEADER_ALPHA = 60

FONT_FAMILY = "Microsoft YaHei UI"
FONT_FAMILY_FALLBACK = "Microsoft YaHei"
MONO_FAMILY = "Consolas"

_SCALE = 1.0


def set_scale(value: float) -> None:
    global _SCALE
    try:
        _SCALE = max(0.85, min(2.0, float(value)))
    except (TypeError, ValueError):
        _SCALE = 1.0


def get_scale() -> float:
    return _SCALE


def scale(value: float) -> int:
    return max(1, int(round(float(value) * _SCALE)))


def font(size: float = 10, weight: str = "normal", family: str | None = None) -> tuple:
    return (family or FONT_FAMILY, scale(size), weight)


def hex_to_rgb(value: str) -> tuple[int, int, int]:
    value = (value or "").strip().lstrip("#")
    if len(value) == 3:
        value = "".join(ch * 2 for ch in value)
    if len(value) != 6:
        return (0, 0, 0)
    try:
        return (int(value[0:2], 16), int(value[2:4], 16), int(value[4:6], 16))
    except ValueError:
        return (0, 0, 0)


def rgb_to_hex(rgb: tuple[int, int, int]) -> str:
    r, g, b = (max(0, min(255, int(v))) for v in rgb[:3])
    return f"#{r:02x}{g:02x}{b:02x}"


def mix(color_a: str, color_b: str, ratio: float) -> str:
    """ratio=0 → color_a，ratio=1 → color_b。"""
    a = hex_to_rgb(color_a)
    b = hex_to_rgb(color_b)
    r = ratio
    return rgb_to_hex((a[0] + (b[0] - a[0]) * r, a[1] + (b[1] - a[1]) * r, a[2] + (b[2] - a[2]) * r))


def init_dpi() -> None:
    """Windows 高 DPI：进程级 DPI 感知，避免界面发虚。"""
    if not sys.platform.startswith("win"):
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)  # PROCESS_SYSTEM_DPI_AWARE
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass
