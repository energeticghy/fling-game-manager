"""壁纸与磨砂面板。

处理流程：
1. 壁纸原图 **cover 裁切** 到目标尺寸（保持比例、居中裁切）；
2. 降饱和（默认 55%）+ 压亮（默认 95%）= 窗口底图 ``base``；
   降饱和是关键：不降的话暖色壁纸会把磨砂面板染成粉红/橙色；
3. 磨砂面板 ``panel`` = 底图与白色按 scrim% 混合（默认 35），
   即旧版说明里的「从底图裁切 + 混白，比例就是磨砂不透明度」。

Tk 控件不支持真透明，所以 list / 面板都是先用 PIL 把半透明内容合成进
图片再 ``ImageTk.PhotoImage`` 贴上去，这样壁纸才能真的透出来。

本模块不做任何 Tk 相关的操作，纯 PIL，可单独测试；加载失败绝不让程序崩溃。
"""

from __future__ import annotations

import math
from pathlib import Path

from PIL import Image, ImageEnhance, ImageFilter

from . import paths, theme
from .logging_setup import get_logger

_log = get_logger(__name__)

# 底图默认调色参数（旧版实测值，别随手改）
DEFAULT_SATURATION = 0.55
DEFAULT_BRIGHTNESS = 0.95

_MIN_SCRIM = 0
_MAX_SCRIM = 95

# 占位渐变图的原始尺寸（按需 cover 到目标尺寸）
_FALLBACK_SIZE = (1600, 900)

# 缓存上限：每张底图 1280x800 RGB 约 3MB，留够 resize 抖动用又不吃太多内存
_BASE_CACHE_LIMIT = 4
_PANEL_CACHE_LIMIT = 5


def _clamp(value: float, low: float, high: float) -> float:
    try:
        value = float(value)
    except (TypeError, ValueError):
        return low
    return max(low, min(high, value))


def _normalize_size(size) -> tuple[int, int]:
    try:
        width, height = int(size[0]), int(size[1])
    except (TypeError, ValueError, IndexError):
        return (900, 600)
    return (max(1, width), max(1, height))


def _as_rgb(image: Image.Image) -> Image.Image:
    if image.mode != "RGB":
        return image.convert("RGB")
    return image


def _cover(image: Image.Image, size: tuple[int, int]) -> Image.Image:
    """等比缩放到「盖满」目标尺寸，再居中裁切（不拉伸变形）。"""
    width, height = size
    src_w, src_h = image.size
    if src_w <= 0 or src_h <= 0:
        return _placeholder(size)
    ratio = max(width / src_w, height / src_h)
    new_w = max(width, int(math.ceil(src_w * ratio)))
    new_h = max(height, int(math.ceil(src_h * ratio)))
    if (new_w, new_h) != (src_w, src_h):
        image = image.resize((new_w, new_h), Image.LANCZOS)
    left = max(0, (new_w - width) // 2)
    top = max(0, (new_h - height) // 2)
    return image.crop((left, top, left + width, top + height))


def _placeholder(size: tuple[int, int]) -> Image.Image:
    """壁纸缺失/损坏时的渐变占位图（蓝灰天空色 + 暖光），绝不抛异常。"""
    width, height = _normalize_size(size)
    # 四角色渐变：直接画 2x2 再放大，得到非常平滑的渐变
    corners = Image.new("RGB", (2, 2))
    corners.putpixel((0, 0), (104, 124, 154))
    corners.putpixel((1, 0), (150, 169, 194))
    corners.putpixel((0, 1), (192, 204, 220))
    corners.putpixel((1, 1), (232, 238, 246))
    gradient = corners.resize((width, height), Image.BICUBIC)
    # 两团柔光，避免占位图太单调
    glow = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    from PIL import ImageDraw

    draw = ImageDraw.Draw(glow)
    draw.ellipse(
        [
            int(-width * 0.15),
            int(-height * 0.35),
            int(width * 0.55),
            int(height * 0.45),
        ],
        fill=(255, 246, 226, 66),
    )
    draw.ellipse(
        [
            int(width * 0.55),
            int(height * 0.15),
            int(width * 1.25),
            int(height * 1.05),
        ],
        fill=(214, 230, 255, 58),
    )
    glow = glow.filter(ImageFilter.GaussianBlur(max(12, width // 48)))
    return Image.alpha_composite(gradient.convert("RGBA"), glow).convert("RGB")


_PLACEHOLDER_CACHE: dict[tuple[int, int], Image.Image] = {}


def _cached_placeholder(size: tuple[int, int]) -> Image.Image:
    image = _PLACEHOLDER_CACHE.get(size)
    if image is None:
        image = _placeholder(size)
        _PLACEHOLDER_CACHE[size] = image
        while len(_PLACEHOLDER_CACHE) > 3:
            _PLACEHOLDER_CACHE.pop(next(iter(_PLACEHOLDER_CACHE)))
    return image


def compose_wallpaper(
    image: Image.Image,
    size: tuple[int, int],
    saturation: float = DEFAULT_SATURATION,
    brightness: float = DEFAULT_BRIGHTNESS,
) -> Image.Image:
    """纯函数：把任意图片合成成窗口底图（cover 裁切 + 降饱和 + 压亮）。

    - ``saturation`` / ``brightness`` 是 PIL ``ImageEnhance`` 的倍率：
      1.0 = 不变，0.55 = 保留 55%，0.95 = 压到 95%。
    - 返回值永远是 RGB，且不修改传入的 image。
    """
    if image is None:
        return _cached_placeholder(_normalize_size(size)).copy()
    target = _normalize_size(size)
    try:
        base = _cover(_as_rgb(image), target)
    except Exception:  # pragma: no cover - 只有坏图才会走到
        _log.exception("壁纸合成失败，使用占位图")
        return _cached_placeholder(target).copy()
    saturation = _clamp(saturation, 0.0, 2.0)
    brightness = _clamp(brightness, 0.1, 2.0)
    if abs(saturation - 1.0) > 1e-3:
        base = ImageEnhance.Color(base).enhance(saturation)
    brightness *= _auto_brightness(base)
    brightness = _clamp(brightness, 0.1, 3.0)
    if abs(brightness - 1.0) > 1e-3:
        base = ImageEnhance.Brightness(base).enhance(brightness)
    return base


def _auto_brightness(image: Image.Image) -> float:
    """深色壁纸自动提亮，保证磨砂面板上的深色文字看得清。

    浅色壁纸（平均亮度 ≥ 150）返回 1.0 不动；越暗提亮越明显，最多 2.2 倍。
    用户换了一张很暗的壁纸时，界面不会变成“黑底黑字”。
    """
    try:
        small = image.convert("L").resize((32, 32), Image.BOX)
        total = sum(small.getdata())
        mean = total / float(small.width * small.height)
    except Exception:
        return 1.0
    if mean >= 138 or mean <= 1:
        return 1.0
    return min(1.75, 138.0 / mean)


class Wallpaper:
    """窗口壁纸 + 磨砂面板底图。

    典型用法::

        wp = Wallpaper()                  # 默认 data/background.png
        bg = wp.base((1280, 800))         # 窗口最底层图（降饱和 + 压亮）
        panel = wp.panel((1280, 800))     # 磨砂面板底（混白 35%）
        color = wp.tint()                 # 给 ttk 等不支持透明的控件兜底用

    - 构造/``load`` 永远不会抛异常：文件缺失、格式坏掉都会退化成渐变占位图；
    - ``base``/``panel`` 内部按 (尺寸, scrim) 缓存，resize 时只重算一两次；
    - 返回的图片是缓存里的共享对象，**调用方不要原地修改**（需要画东西请先 copy）。
    """

    def __init__(self, path=None):
        self._path: Path | None = None
        self._source: Image.Image = _cached_placeholder(_FALLBACK_SIZE)
        self._available = False
        self._base_cache: dict[tuple[int, int], Image.Image] = {}
        self._panel_cache: dict[tuple[int, int, int], Image.Image] = {}
        self._tint_cache: dict[tuple[int, int, int], str] = {}
        if path is None:
            path = paths.background_image_path()
        self.load(path)

    # ------------------------------------------------------------------ 加载
    def load(self, path) -> None:
        """加载壁纸；失败时退化为渐变占位图并记 warning（不抛异常）。"""
        target = Path(path) if path else None
        source: Image.Image | None = None
        if target is not None:
            try:
                with Image.open(target) as opened:
                    opened.load()
                    source = _as_rgb(opened)
                _log.info("壁纸已加载：%s（%dx%d）", target, source.width, source.height)
            except Exception as exc:
                _log.warning("壁纸加载失败，使用渐变占位图：%s（%s）", target, exc)
                source = None
        else:
            _log.warning("未指定壁纸路径，使用渐变占位图")
        self._path = target
        self._available = source is not None
        self._source = source if source is not None else _cached_placeholder(_FALLBACK_SIZE)
        self._base_cache.clear()
        self._panel_cache.clear()
        self._tint_cache.clear()

    def available(self) -> bool:
        """是否成功用上了真实壁纸（False 表示当前是渐变占位图）。"""
        return self._available

    @property
    def path(self) -> Path | None:
        return self._path

    @property
    def source_size(self) -> tuple[int, int]:
        return self._source.size

    def clear_cache(self) -> None:
        self._base_cache.clear()
        self._panel_cache.clear()
        self._tint_cache.clear()

    # ------------------------------------------------------------------ 底图
    def base(self, size: tuple[int, int]) -> Image.Image:
        """窗口底图：cover 裁切 + 降饱和 55% + 压亮 95%。"""
        target = _normalize_size(size)
        cached = self._base_cache.get(target)
        if cached is not None:
            return cached
        base = compose_wallpaper(self._source, target)
        self._base_cache[target] = base
        while len(self._base_cache) > _BASE_CACHE_LIMIT:
            self._base_cache.pop(next(iter(self._base_cache)))
        return base

    def panel(self, size, scrim: int = 35) -> Image.Image:
        """磨砂面板底图 = 底图混白 scrim%（0 = 完全透明到底图，95 = 几乎白色）。"""
        target = _normalize_size(size)
        amount = int(round(_clamp(scrim, _MIN_SCRIM, _MAX_SCRIM)))
        key = (target[0], target[1], amount)
        cached = self._panel_cache.get(key)
        if cached is not None:
            return cached
        base = self.base(target)
        if amount <= 0:
            panel = base
        else:
            white = Image.new("RGB", target, (255, 255, 255))
            panel = Image.blend(base, white, amount / 100.0)
        self._panel_cache[key] = panel
        while len(self._panel_cache) > _PANEL_CACHE_LIMIT:
            self._panel_cache.pop(next(iter(self._panel_cache)))
        return panel

    def tint(self, size=None, scrim: int = 35) -> str:
        """面板的代表色（hex）：给 ttk.Treeview / Combobox 这类不支持透明的控件兜底。

        ``size`` 不传时取一个中等尺寸估算平均色（平均色对尺寸不敏感）。
        """
        if size is None:
            target = (640, 360)
        else:
            target = _normalize_size(size)
        amount = int(round(_clamp(scrim, _MIN_SCRIM, _MAX_SCRIM)))
        key = (target[0], target[1], amount)
        cached = self._tint_cache.get(key)
        if cached is not None:
            return cached
        panel = self.panel(target, amount)
        tiny = panel.resize((1, 1), Image.BOX)
        rgb = tiny.getpixel((0, 0))
        value = theme.rgb_to_hex(rgb[:3])
        self._tint_cache[key] = value
        while len(self._tint_cache) > 24:
            self._tint_cache.pop(next(iter(self._tint_cache)))
        return value

    def __repr__(self) -> str:  # pragma: no cover - 排查用
        source = f"{self._path}" if self._path else "<占位渐变>"
        return f"Wallpaper({source}, available={self._available}, size={self._source.size})"

