"""程序自绘图标（不用 emoji —— Windows 上 Tk 找不到彩色 emoji 字体，会变成灰黑轮廓）。

做法：用 PIL 在 4 倍尺寸的透明画布上绘制，再 LANCZOS 缩小到目标尺寸，
得到抗锯齿的小图标；转成 ``ImageTk.PhotoImage`` 后缓存并**长期持有引用**，
否则图片对象被 GC 回收，界面上图标会凭空消失。

用法::

    from flingmgr import icons
    photo = icons.get_icon("dot_green", 16)        # -> ImageTk.PhotoImage
    canvas.create_image(x, y, image=photo)

``get_icon`` 需要已经存在 Tk 根窗口；纯 PIL 场景（导出预览图）用
``render_icon(name, size)`` / ``render_sheet(...)``。
"""

from __future__ import annotations

import math

from PIL import Image, ImageDraw, ImageFont, ImageTk

from . import theme

_SUPERSAMPLE = 4  # 4 倍超采样自绘后缩小，边缘才不毛糙

# 颜色（部分取 theme，部分是本模块专用）
_ACCENT = theme.ACCENT
_ACCENT_DARK = theme.ACCENT_DARK
_OK = theme.OK
_WARN = theme.WARN
_INFO = theme.INFO
_DANGER = theme.DANGER
_MUTED = theme.TEXT_MUTED
_FAINT = theme.TEXT_FAINT
_DARK = theme.TEXT
_AMBER = "#f2b134"
_AMBER_DARK = "#a86e12"
_AMBER_LIGHT = "#f7c95c"
_PINK = "#e0568f"
_PINK_DARK = "#b53066"

# 必需图标（顺序即预览图标墙顺序）
ICON_NAMES: tuple[str, ...] = (
    "dot_green",
    "dot_orange",
    "dot_blue",
    "dot_red",
    "dot_grey",
    "cross_red",
    "check_green",
    "bulb_amber",
    "download_blue",
    "refresh",
    "folder",
    "play",
    "trash",
    "warning",
    "xiaoxing",
    "fling",
    "search",
    "close",
    "arrow_up",
    "arrow_down",
    "external",
)

# 名字 -> 绘制函数，函数签名 (S) -> RGBA Image（S 为超采样后的边长）
_DRAWERS: dict[str, callable] = {}
_CACHE: dict[tuple[str, int], ImageTk.PhotoImage] = {}
_CACHE_OWNER = None


# ---------------------------------------------------------------- 绘图小工具
def _rgba(color: str, alpha: int = 255) -> tuple[int, int, int, int]:
    r, g, b = theme.hex_to_rgb(color)
    return (r, g, b, max(0, min(255, int(alpha))))


def _dark(color: str, ratio: float) -> str:
    return theme.mix(color, "#000000", max(0.0, min(1.0, ratio)))


def _light(color: str, ratio: float) -> str:
    return theme.mix(color, "#ffffff", max(0.0, min(1.0, ratio)))


def _layer(size: int) -> Image.Image:
    return Image.new("RGBA", (size, size), (0, 0, 0, 0))


def _circle(
    draw: ImageDraw.ImageDraw,
    cx: float,
    cy: float,
    radius: float,
    fill=None,
    outline=None,
    width: int = 0,
) -> None:
    draw.ellipse(
        [cx - radius, cy - radius, cx + radius, cy + radius],
        fill=fill,
        outline=outline,
        width=width,
    )


def _round_caps(draw: ImageDraw.ImageDraw, points, color, width: int) -> None:
    """粗折线 + 圆头圆角，模拟 SVG 的 stroke-linecap="round"。"""
    width = max(1, int(round(width)))
    draw.line(points, fill=color, width=width, joint="curve")
    radius = width / 2.0
    for x, y in points:
        _circle(draw, x, y, radius, fill=color)


def _round_rect(
    draw: ImageDraw.ImageDraw,
    box,
    radius: float,
    fill=None,
    outline=None,
    width: int = 0,
) -> None:
    draw.rounded_rectangle(box, radius=radius, fill=fill, outline=outline, width=width)


# ---------------------------------------------------------------- 图标绘制
def _dot(color: str, ring_alpha: int = 40):
    def draw_icon(size: int) -> Image.Image:
        image = _layer(size)
        draw = ImageDraw.Draw(image)
        center = size / 2.0
        radius = size * 0.35
        # 外圈柔光，浅色底上更容易看清
        draw.ellipse(
            [
                center - radius * 1.18,
                center - radius * 1.18,
                center + radius * 1.18,
                center + radius * 1.18,
            ],
            fill=_rgba(color, ring_alpha),
        )
        _circle(draw, center, center, radius, fill=_rgba(color))
        # 底部暗边，圆形更立体
        rim = _layer(size)
        ImageDraw.Draw(rim).arc(
            [center - radius, center - radius, center + radius, center + radius],
            start=18,
            end=162,
            fill=_rgba(_dark(color, 0.3), 120),
            width=max(1, int(size * 0.045)),
        )
        image.alpha_composite(rim)
        # 高光
        highlight = _layer(size)
        ImageDraw.Draw(highlight).ellipse(
            [
                center - radius * 0.66,
                center - radius * 0.70,
                center - radius * 0.04,
                center - radius * 0.20,
            ],
            fill=(255, 255, 255, 120),
        )
        image.alpha_composite(highlight)
        return image

    return draw_icon


def _draw_check_green(size: int) -> Image.Image:
    image = _layer(size)
    draw = ImageDraw.Draw(image)
    points = [
        (size * 0.16, size * 0.54),
        (size * 0.40, size * 0.78),
        (size * 0.85, size * 0.24),
    ]
    width = max(1, int(size * 0.17))
    # 淡淡的白描边，放在深色图片上也看得清
    _round_caps(draw, points, (255, 255, 255, 90), width + max(2, int(size * 0.10)))
    _round_caps(draw, points, _rgba(_OK), width)
    return image


def _draw_cross_red(size: int) -> Image.Image:
    image = _layer(size)
    draw = ImageDraw.Draw(image)
    center = size / 2.0
    radius = size * 0.44
    _circle(draw, center, center, radius, fill=_rgba(theme.DANGER_SOFT), outline=_rgba(_DANGER, 120))
    width = max(1, int(size * 0.14))
    _round_caps(draw, [(size * 0.31, size * 0.31), (size * 0.69, size * 0.69)], _rgba(_DANGER), width)
    _round_caps(draw, [(size * 0.69, size * 0.31), (size * 0.31, size * 0.69)], _rgba(_DANGER), width)
    return image


def _draw_bulb_amber(size: int) -> Image.Image:
    image = _layer(size)
    draw = ImageDraw.Draw(image)
    cx = size * 0.5
    # 灯泡玻璃
    _circle(draw, cx, size * 0.40, size * 0.23, fill=_rgba(_AMBER_LIGHT), outline=_rgba(_AMBER_DARK, 200), width=max(1, int(size * 0.045)))
    # 颈部
    _round_rect(
        draw,
        [cx - size * 0.10, size * 0.56, cx + size * 0.10, size * 0.70],
        radius=size * 0.05,
        fill=_rgba(_AMBER_LIGHT),
        outline=_rgba(_AMBER_DARK, 200),
        width=max(1, int(size * 0.04)),
    )
    # 灯座两道线
    for y, half in ((0.75, 0.14), (0.82, 0.11)):
        _round_caps(
            draw,
            [(cx - size * half, size * y), (cx + size * half, size * y)],
            _rgba(_AMBER_DARK),
            max(1, int(size * 0.055)),
        )
    # 高光
    highlight = _layer(size)
    ImageDraw.Draw(highlight).ellipse(
        [
            cx - size * 0.15,
            size * 0.28,
            cx - size * 0.02,
            size * 0.42,
        ],
        fill=(255, 255, 255, 110),
    )
    image.alpha_composite(highlight)
    return image


def _draw_download_blue(size: int) -> Image.Image:
    image = _layer(size)
    draw = ImageDraw.Draw(image)
    width = max(1, int(size * 0.11))
    _round_caps(draw, [(size * 0.5, size * 0.12), (size * 0.5, size * 0.56)], _rgba(_INFO), width)
    # 箭头
    draw.polygon(
        [(size * 0.27, size * 0.47), (size * 0.73, size * 0.47), (size * 0.5, size * 0.76)],
        fill=_rgba(_INFO),
    )
    # 托盘
    _round_caps(
        draw,
        [
            (size * 0.18, size * 0.64),
            (size * 0.18, size * 0.86),
            (size * 0.82, size * 0.86),
            (size * 0.82, size * 0.64),
        ],
        _rgba(_INFO),
        max(1, int(size * 0.09)),
    )
    return image


def _draw_refresh(size: int) -> Image.Image:
    image = _layer(size)
    draw = ImageDraw.Draw(image)
    width = max(1, int(size * 0.11))
    center = size / 2.0
    radius = size * 0.33
    box = [center - radius, center - radius, center + radius, center + radius]
    start, end = 35, 320
    draw.arc(box, start=start, end=end, fill=_rgba(_MUTED), width=width)
    # 箭头（在弧的起点处，切线方向）
    angle = math.radians(start)
    tip = (center + radius * math.cos(angle), center + radius * math.sin(angle))
    tangent = angle - math.pi / 2.0
    back = size * 0.20
    left = (
        tip[0] - back * math.cos(tangent - math.pi / 7.0),
        tip[1] - back * math.sin(tangent - math.pi / 7.0),
    )
    right = (
        tip[0] - back * math.cos(tangent + math.pi / 7.0),
        tip[1] - back * math.sin(tangent + math.pi / 7.0),
    )
    draw.polygon([tip, left, right], fill=_rgba(_MUTED))
    return image


def _draw_folder(size: int) -> Image.Image:
    image = _layer(size)
    draw = ImageDraw.Draw(image)
    body = [size * 0.10, size * 0.34, size * 0.90, size * 0.80]
    _round_rect(draw, [size * 0.10, size * 0.26, size * 0.48, size * 0.40], radius=size * 0.05, fill=_rgba("#c9962f"))
    _round_rect(draw, body, radius=size * 0.09, fill=_rgba(_AMBER_LIGHT), outline=_rgba("#c08a1e"), width=max(1, int(size * 0.035)))
    _round_caps(
        draw,
        [(size * 0.20, size * 0.56), (size * 0.48, size * 0.56)],
        _rgba("#ffffff", 150),
        max(1, int(size * 0.045)),
    )
    return image


def _draw_play(size: int) -> Image.Image:
    image = _layer(size)
    draw = ImageDraw.Draw(image)
    center = size / 2.0
    _circle(draw, center, center, size * 0.44, fill=_rgba(_OK))
    draw.polygon(
        [
            (size * 0.40, size * 0.30),
            (size * 0.40, size * 0.70),
            (size * 0.74, size * 0.50),
        ],
        fill=(255, 255, 255, 245),
    )
    return image


def _draw_trash(size: int) -> Image.Image:
    image = _layer(size)
    draw = ImageDraw.Draw(image)
    width = max(1, int(size * 0.075))
    _round_caps(draw, [(size * 0.24, size * 0.28), (size * 0.76, size * 0.28)], _rgba(_DANGER), width)
    _round_caps(
        draw,
        [(size * 0.40, size * 0.18), (size * 0.60, size * 0.18)],
        _rgba(_DANGER),
        max(1, int(size * 0.06)),
    )
    _round_rect(
        draw,
        [size * 0.30, size * 0.34, size * 0.70, size * 0.84],
        radius=size * 0.07,
        outline=_rgba(_DANGER),
        width=width,
    )
    _round_caps(draw, [(size * 0.42, size * 0.44), (size * 0.42, size * 0.74)], _rgba(_DANGER), max(1, int(size * 0.05)))
    _round_caps(draw, [(size * 0.58, size * 0.44), (size * 0.58, size * 0.74)], _rgba(_DANGER), max(1, int(size * 0.05)))
    return image


def _draw_warning(size: int) -> Image.Image:
    image = _layer(size)
    draw = ImageDraw.Draw(image)
    draw.polygon(
        [(size * 0.5, size * 0.10), (size * 0.95, size * 0.86), (size * 0.05, size * 0.86)],
        fill=_rgba(_AMBER_LIGHT),
        outline=_rgba(_AMBER_DARK),
    )
    width = max(1, int(size * 0.09))
    _round_caps(draw, [(size * 0.5, size * 0.36), (size * 0.5, size * 0.60)], _rgba(_AMBER_DARK), width)
    _circle(draw, size * 0.5, size * 0.71, size * 0.055, fill=_rgba(_AMBER_DARK))
    return image


def _star_polygon(cx: float, cy: float, outer: float, inner: float, points: int = 4):
    coords = []
    for index in range(points * 2):
        angle = -math.pi / 2.0 + index * math.pi / points
        radius = outer if index % 2 == 0 else inner
        coords.append((cx + radius * math.cos(angle), cy + radius * math.sin(angle)))
    return coords


def _draw_xiaoxing(size: int) -> Image.Image:
    image = _layer(size)
    draw = ImageDraw.Draw(image)
    # 四角星 = 「小幸」来源标记
    draw.polygon(_star_polygon(size * 0.46, size * 0.52, size * 0.40, size * 0.11), fill=_rgba(_PINK))
    draw.polygon(_star_polygon(size * 0.46, size * 0.52, size * 0.20, size * 0.06), fill=_rgba(_light(_PINK, 0.45)))
    draw.polygon(_star_polygon(size * 0.76, size * 0.26, size * 0.16, size * 0.05), fill=_rgba("#ffd166"))
    return image


def _draw_fling(size: int) -> Image.Image:
    """风灵月影：三道风纹。"""
    image = _layer(size)
    draw = ImageDraw.Draw(image)
    strokes = (
        (0.30, 0.86, _ACCENT, 0.10),
        (0.50, 0.72, _light(_ACCENT, 0.22), 0.085),
        (0.70, 0.56, _light(_ACCENT, 0.44), 0.07),
    )
    for base_y, length, color, width_ratio in strokes:
        points = []
        steps = 14
        for step in range(steps + 1):
            t = step / steps
            x = size * (0.12 + length * t)
            y = size * base_y + size * 0.055 * math.sin(t * math.pi * 2.1) * (1 - 0.4 * t)
            points.append((x, y))
        _round_caps(draw, points, _rgba(color), max(1, int(size * width_ratio)))
    return image


def _draw_search(size: int) -> Image.Image:
    image = _layer(size)
    draw = ImageDraw.Draw(image)
    width = max(1, int(size * 0.10))
    center = size * 0.44
    radius = size * 0.24
    draw.ellipse(
        [center - radius, center - radius, center + radius, center + radius],
        outline=_rgba(_MUTED),
        width=width,
    )
    _round_caps(
        draw,
        [(size * 0.62, size * 0.62), (size * 0.84, size * 0.84)],
        _rgba(_MUTED),
        width,
    )
    return image


def _draw_close(size: int) -> Image.Image:
    image = _layer(size)
    draw = ImageDraw.Draw(image)
    width = max(1, int(size * 0.11))
    _round_caps(draw, [(size * 0.26, size * 0.26), (size * 0.74, size * 0.74)], _rgba(_FAINT), width)
    _round_caps(draw, [(size * 0.74, size * 0.26), (size * 0.26, size * 0.74)], _rgba(_FAINT), width)
    return image


def _chevron(size: int, up: bool) -> Image.Image:
    image = _layer(size)
    draw = ImageDraw.Draw(image)
    width = max(1, int(size * 0.11))
    if up:
        points = [(size * 0.26, size * 0.62), (size * 0.5, size * 0.38), (size * 0.74, size * 0.62)]
    else:
        points = [(size * 0.26, size * 0.38), (size * 0.5, size * 0.62), (size * 0.74, size * 0.38)]
    _round_caps(draw, points, _rgba(_MUTED), width)
    return image


def _draw_external(size: int) -> Image.Image:
    image = _layer(size)
    draw = ImageDraw.Draw(image)
    width = max(1, int(size * 0.09))
    # 框
    _round_rect(
        draw,
        [size * 0.14, size * 0.30, size * 0.70, size * 0.86],
        radius=size * 0.08,
        outline=_rgba(_MUTED),
        width=width,
    )
    # 箭头
    _round_caps(
        draw,
        [(size * 0.48, size * 0.52), (size * 0.84, size * 0.16)],
        _rgba(_MUTED),
        width,
    )
    draw.polygon(
        [
            (size * 0.62, size * 0.14),
            (size * 0.88, size * 0.12),
            (size * 0.86, size * 0.38),
        ],
        fill=_rgba(_MUTED),
    )
    return image


_DRAWERS.update(
    {
        "dot_green": _dot(_OK),
        "dot_orange": _dot(_WARN),
        "dot_blue": _dot(_INFO),
        "dot_red": _dot(_DANGER),
        "dot_grey": _dot(_FAINT, ring_alpha=26),
        "cross_red": _draw_cross_red,
        "check_green": _draw_check_green,
        "bulb_amber": _draw_bulb_amber,
        "download_blue": _draw_download_blue,
        "refresh": _draw_refresh,
        "folder": _draw_folder,
        "play": _draw_play,
        "trash": _draw_trash,
        "warning": _draw_warning,
        "xiaoxing": _draw_xiaoxing,
        "fling": _draw_fling,
        "search": _draw_search,
        "close": _draw_close,
        "arrow_up": lambda size: _chevron(size, True),
        "arrow_down": lambda size: _chevron(size, False),
        "external": _draw_external,
    }
)


# ---------------------------------------------------------------- 对外接口
def render_icon(name: str, size: int = 16) -> Image.Image:
    """纯 PIL 渲染（不依赖 Tk），返回 size x size 的 RGBA 图。"""
    size = max(8, min(256, int(size or 16)))
    drawer = _DRAWERS.get(name) or _DRAWERS["dot_grey"]
    big = drawer(size * _SUPERSAMPLE)
    return big.resize((size, size), Image.LANCZOS)


def get_icon(name: str, size: int = 16) -> ImageTk.PhotoImage:
    """返回缓存的 ``ImageTk.PhotoImage``；缓存同时起到「保持引用」的作用。"""
    import tkinter

    global _CACHE_OWNER
    owner = tkinter._default_root  # noqa: SLF001 - 判断 Tk 解释器是否换了
    if owner is not _CACHE_OWNER:
        _CACHE.clear()
        _CACHE_OWNER = owner
    size = max(8, min(256, int(size or 16)))
    key = (name if name in _DRAWERS else "dot_grey", size)
    photo = _CACHE.get(key)
    if photo is None:
        photo = ImageTk.PhotoImage(render_icon(key[0], size))
        _CACHE[key] = photo
    return photo


def icon_names() -> tuple[str, ...]:
    return ICON_NAMES


def render_sheet(names=None, cell: int = 64, columns: int = 7, background: str = "#f4f7fb") -> Image.Image:
    """把图标排成一张预览大图（纯 PIL，工具/预览脚本用）。"""
    names = list(names or ICON_NAMES)
    cell = int(max(40, min(160, cell)))
    columns = max(1, min(len(names), int(columns or 7)))
    rows = max(1, math.ceil(len(names) / columns))
    label_h = int(cell * 0.36)
    width = columns * cell
    height = rows * (cell + label_h)
    image = Image.new("RGB", (width, height), background)
    draw = ImageDraw.Draw(image)
    font = _sheet_font(max(9, int(cell * 0.13)))
    icon_size = int(cell * 0.56)
    for index, name in enumerate(names):
        row, column = divmod(index, columns)
        cx = column * cell + cell / 2.0
        icon = render_icon(name, icon_size)
        image.paste(icon, (int(cx - icon_size / 2), int(row * (cell + label_h) + cell * 0.18)), icon)
        text = name
        text_width = draw.textlength(text, font=font) if font else 0
        draw.text(
            (cx - text_width / 2.0, row * (cell + label_h) + cell * 0.88),
            text,
            fill=(70, 80, 96),
            font=font,
        )
    return image


def _sheet_font(px: int):
    for path in (r"C:\Windows\Fonts\msyh.ttc", r"C:\Windows\Fonts\msyhbd.ttc", r"C:\Windows\Fonts\simhei.ttf"):
        try:
            return ImageFont.truetype(path, px)
        except Exception:
            continue
    try:
        return ImageFont.load_default()
    except Exception:  # pragma: no cover
        return None
