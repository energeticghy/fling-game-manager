"""扁平化基础控件 + 磨砂玻璃底。

Tk 的 Frame / Label / Canvas 都不支持真透明，所以这里的做法是：

- ``_FrostedCanvas``：把「当前位置对应的磨砂面板」用 PIL 裁出来当画布底图，
  再在上面用 canvas item 画文字/图标；窗口 resize 时防抖 160ms 重裁；
- ``PillButton`` / ``TabBar`` / ``SearchBox`` / ``Chip`` / ``Card`` 都建立在这套底图上，
  所以它们看起来是「浮在壁纸上的玻璃」，而不是一块块纯色；
- 真正不透明的控件（ttk.Combobox / ttk.Checkbutton / tk.Entry）用面板平均色兜底，
  这是 Tk 的硬限制，见 ``setup_ttk_styles``。

子控件的磨砂上下文通过祖先链上的 ``_frosted_ctx`` 传递（wallpaper / scrim / solid），
因此嵌套在 ``FrostedPanel`` 里的按钮会自动和父级用同一张底图、同一 scrim，拼缝看不出来。
"""

from __future__ import annotations

import tkinter as tk
from tkinter import font as tkfont
from tkinter import ttk

from PIL import Image, ImageDraw, ImageTk

from . import icons, theme
from .logging_setup import get_logger

_log = get_logger(__name__)

# 全局默认上下文：lead 在启动时调用 setup_ttk_styles(root, wallpaper, scrim) 后，
# 没有显式传 wallpaper 的单控件（PillButton 等）也能拿到同一张壁纸。
_ACTIVE_WALLPAPER = None
_ACTIVE_SCRIM = 35
_ACTIVE_ROOT = None

_ROUND_CACHE: dict[tuple, Image.Image] = {}
_ROUND_CACHE_LIMIT = 160
_SS = 4  # 圆角图 4 倍超采样再缩小，边缘才平滑


# ---------------------------------------------------------------- 小工具
def _fallback_bg() -> str:
    return theme.PANEL_FALLBACK


def rgba(color: str, alpha: int = 255) -> tuple[int, int, int, int]:
    red, green, blue = theme.hex_to_rgb(color)
    return (red, green, blue, max(0, min(255, int(alpha))))


def _rounded_image(
    width: int,
    height: int,
    radius: float,
    fill=None,
    outline=None,
    outline_width: int = 0,
) -> Image.Image:
    """生成带透明圆角的图（缓存），用于在磨砂底图上「贴」胶囊/圆角卡片。"""
    width = max(1, int(width))
    height = max(1, int(height))
    radius = max(0.0, min(min(width, height) / 2.0, float(radius)))
    key = (
        width,
        height,
        round(radius, 1),
        fill,
        outline,
        int(outline_width),
    )
    cached = _ROUND_CACHE.get(key)
    if cached is not None:
        return cached
    image = Image.new("RGBA", (width * _SS, height * _SS), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle(
        [0, 0, width * _SS - 1, height * _SS - 1],
        radius=radius * _SS,
        fill=fill,
        outline=outline,
        width=max(1, int(outline_width * _SS)) if outline else 0,
    )
    image = image.resize((width, height), Image.LANCZOS)
    _ROUND_CACHE[key] = image
    while len(_ROUND_CACHE) > _ROUND_CACHE_LIMIT:
        _ROUND_CACHE.pop(next(iter(_ROUND_CACHE)))
    return image


def resolve_context(widget):
    """向上找磨砂/纯色上下文，返回 ``(wallpaper, scrim, solid)``。

    查找顺序（从控件自身往父级走）：
    1. 祖先上有 ``_frosted_ctx``（FrostedPanel / TabBar / Card.body ...）→ 用它的
       wallpaper + scrim（图片底）或 solid（纯色底）；
    2. 祖先是一个带 ``bg`` 的普通 Tk 控件（Frame/Label/Canvas）→ 用它实际的背景色，
       这样嵌在不透明 Frame 里的按钮不会画出一块壁纸；
    3. 最后退回 ``setup_ttk_styles`` 设置的全局壁纸；
    4. 都没有则 ``(None, scrim, None)``，控件退化为平均色。
    """
    node = widget
    while node is not None:
        context = getattr(node, "_frosted_ctx", None)
        if context is not None:
            return (
                context.get("wallpaper"),
                int(context.get("scrim", _ACTIVE_SCRIM)),
                context.get("solid"),
            )
        try:
            background = node.cget("bg")
        except (tk.TclError, AttributeError):
            background = None
        if isinstance(background, str) and background:
            return (None, int(_ACTIVE_SCRIM), background)
        node = getattr(node, "master", None)
    if _ACTIVE_WALLPAPER is not None:
        return (_ACTIVE_WALLPAPER, int(_ACTIVE_SCRIM), None)
    return (None, int(_ACTIVE_SCRIM), None)


def frosted_picture(widget, wallpaper, scrim: int = 35) -> Image.Image | None:
    """返回 widget 所在区域对应的磨砂面板裁切图（RGB）。

    注意：是按**窗口坐标**裁的，所以同一窗口里不同位置的控件拼起来壁纸是连续的；
    窗口尺寸变了就必须重新调用（各控件内部已对 <Configure> 做防抖重裁）。
    """
    if wallpaper is None:
        return None
    try:
        width = max(1, int(widget.winfo_width()))
        height = max(1, int(widget.winfo_height()))
        toplevel = widget.winfo_toplevel()
        root_w = max(1, int(toplevel.winfo_width()))
        root_h = max(1, int(toplevel.winfo_height()))
        offset_x = int(widget.winfo_rootx()) - int(toplevel.winfo_rootx())
        offset_y = int(widget.winfo_rooty()) - int(toplevel.winfo_rooty())
        panel = wallpaper.panel((root_w, root_h), scrim)
        panel_w, panel_h = panel.size
        if offset_x < 0 or offset_y < 0 or offset_x + width > panel_w or offset_y + height > panel_h:
            # 还没映射好 / 超出窗口：夹到面板范围内，边缘补底色
            offset_x = max(0, min(offset_x, panel_w - 1))
            offset_y = max(0, min(offset_y, panel_h - 1))
            region = panel.crop(
                (offset_x, offset_y, min(panel_w, offset_x + width), min(panel_h, offset_y + height))
            )
            if region.size == (width, height):
                return region
            canvas = Image.new("RGB", (width, height), region.getpixel((0, 0)))
            canvas.paste(region, (0, 0))
            return canvas
        return panel.crop((offset_x, offset_y, offset_x + width, offset_y + height))
    except Exception:
        _log.debug("磨砂底图裁切失败，退回纯色", exc_info=True)
        return None


def panel_color(wallpaper=None, scrim: int = 35) -> str:
    """面板代表色：给 ttk / tk 控件这种不支持透明的控件兜底。"""
    if wallpaper is not None:
        try:
            return wallpaper.tint(scrim=scrim)
        except Exception:
            _log.debug("取面板平均色失败", exc_info=True)
    return _fallback_bg()


def _context_wallpaper(master):
    wallpaper, scrim, solid = resolve_context(master)
    if solid is not None and wallpaper is None:
        return None, scrim, solid
    return wallpaper, scrim, solid


def _after_safe(widget, delay: int, callback) -> None:
    """after() 的保险版：控件/窗口已销毁时静默丢弃，不让 TclError 冒到控制台。"""

    def run():
        try:
            callback()
        except tk.TclError:
            pass
        except Exception:  # pragma: no cover - 只记日志
            _log.debug("延迟回调失败", exc_info=True)

    try:
        widget.after(max(0, int(delay)), run)
    except Exception:
        pass


# ---------------------------------------------------------------- 磨砂画布
class _FrostedCanvas(tk.Canvas):
    """带磨砂底图的画布基类：底图按控件在窗口里的位置裁切，resize 防抖重裁。"""

    def __init__(self, master, *, wallpaper=None, scrim: int = 35, solid=None, **kwargs):
        kwargs.setdefault("highlightthickness", 0)
        kwargs.setdefault("bd", 0)
        kwargs.setdefault("bg", solid or _fallback_bg())
        super().__init__(master, **kwargs)
        self._wp = wallpaper
        self._scrim = int(scrim)
        self._solid = solid
        self._frosted_ctx = {"wallpaper": wallpaper, "scrim": self._scrim, "solid": solid}
        self._bg_photo = None
        self._bg_item = None
        self._last_bg: Image.Image | None = None
        self._bg_size = (0, 0)
        self._bg_job = None
        self.bind("<Configure>", self._on_bg_configure, add="+")
        self.bind("<Map>", self._on_bg_map, add="+")
        self.bind("<Destroy>", self._on_bg_destroy, add="+")

    # -- 事件 -----------------------------------------------------------
    def _on_bg_configure(self, event):
        size = (int(event.width), int(event.height))
        if size == self._bg_size:
            return
        self._bg_size = size
        self._cancel_bg_job()
        self._bg_job = self.after(160, self._bg_settle)
        # 拖动 resize 的过程中先用拉伸图顶着，避免露出纯色大块
        self._refresh_background(quick=True)
        self._on_resize(event)

    def _on_bg_map(self, _event=None):
        _after_safe(self, 20, lambda: self._refresh_background(quick=False))

    def _on_bg_destroy(self, _event=None):
        self._cancel_bg_job()

    def _bg_settle(self):
        self._bg_job = None
        self._refresh_background(quick=False)
        self._on_resize(None)

    def _cancel_bg_job(self):
        if self._bg_job is not None:
            try:
                self.after_cancel(self._bg_job)
            except Exception:
                pass
            self._bg_job = None

    # -- 底色 -----------------------------------------------------------
    def _base_bg(self, width: int, height: int, quick: bool) -> Image.Image:
        if self._solid:
            return Image.new("RGB", (width, height), self._solid)
        if self._wp is not None:
            if quick and self._last_bg is not None:
                try:
                    return self._last_bg.resize((width, height), Image.BOX)
                except Exception:
                    pass
            image = frosted_picture(self, self._wp, self._scrim)
            if image is not None:
                return image
        return Image.new("RGB", (width, height), panel_color(self._wp, self._scrim))

    def _refresh_background(self, quick: bool = False) -> None:
        width = int(self.winfo_width())
        height = int(self.winfo_height())
        if width < 2 or height < 2:
            return
        image = self._base_bg(width, height, quick)
        self._decorate(image, width, height)
        self._last_bg = image
        self._bg_photo = ImageTk.PhotoImage(image, master=self)
        if self._bg_item is None:
            self._bg_item = self.create_image(0, 0, anchor="nw", image=self._bg_photo)
        else:
            self.itemconfigure(self._bg_item, image=self._bg_photo)
        self.tag_lower(self._bg_item)

    # -- 钩子 -----------------------------------------------------------
    def _decorate(self, image: Image.Image, width: int, height: int) -> None:
        """子类在底图上画半透明装饰（圆角块等）。"""

    def _on_resize(self, event) -> None:
        """子类在尺寸变化时重新布局 canvas item。"""

    def average_hex(self) -> str:
        """当前底图的平均色（给 ttk 控件兜底用）。"""
        if self._last_bg is None:
            return self._solid or panel_color(self._wp, self._scrim)
        pixel = self._last_bg.resize((1, 1), Image.BOX).getpixel((0, 0))
        return theme.rgb_to_hex(pixel)

    def refresh_background(self) -> None:
        self._refresh_background(quick=False)


class FrostedPanel(_FrostedCanvas):
    """一块磨砂玻璃背景画布，可当容器用。

    子控件用 ``add()`` 以 canvas window 方式放进来：它们通过 ``_frosted_ctx``
    继承同一张底图，所以看起来是同一块玻璃上的内容。
    """

    def __init__(self, master, *, wallpaper=None, scrim: int = 35, solid=None, **kwargs):
        if wallpaper is None and solid is None:
            context_wp, _context_scrim, context_solid = resolve_context(master)
            wallpaper = context_wp
            solid = context_solid
        super().__init__(master, wallpaper=wallpaper, scrim=scrim, solid=solid, **kwargs)

    def add(self, widget, x=0, y=0, anchor="nw", **place):
        return self.create_window(x, y, window=widget, anchor=anchor, **place)


# ---------------------------------------------------------------- 标签栏
class TabBar(_FrostedCanvas):
    """扁平标签栏：普通标签是文字，当前项是白色胶囊 + 蓝色文字（旧版观感）。"""

    def __init__(self, master, tabs, on_change, *, wallpaper=None, scrim: int = 35, font_size: int = 11):
        self._tabs = [str(item) for item in tabs]
        self._on_change = on_change
        self._font_size = int(font_size)
        self._font_bold = tkfont.Font(root=master, font=theme.font(font_size, "bold"))
        self._font_normal = tkfont.Font(root=master, font=theme.font(font_size))
        self._active_index = 0
        self._hover_index = -1
        self._tab_boxes: list[tuple[int, int]] = []
        context_wp, context_scrim, context_solid = resolve_context(master)
        if wallpaper is not None:
            context_wp = wallpaper
        tab_height = max(theme.scale(32), self._font_bold.metrics("linespace") + theme.scale(8))
        panel_height = max(theme.scale(48), tab_height + theme.scale(14))
        self._tab_height = tab_height
        super().__init__(master, wallpaper=context_wp, scrim=scrim, solid=context_solid, height=panel_height)
        self._scrim = int(scrim)
        self._frosted_ctx = {"wallpaper": context_wp, "scrim": self._scrim, "solid": context_solid}
        self.bind("<Button-1>", self._on_click)
        self.bind("<Motion>", self._on_motion)
        self.bind("<Leave>", self._on_leave)
        self.bind("<Map>", lambda _e: self.after(10, self._redraw_labels), add="+")
        self.bind("<Configure>", lambda _e: self._redraw_labels(), add="+")

    # -- 布局 -----------------------------------------------------------
    def _layout(self, width: int) -> None:
        boxes: list[tuple[int, int]] = []
        cursor = theme.scale(10)
        for label in self._tabs:
            text_width = self._font_bold.measure(label)
            box_width = text_width + theme.scale(26)
            boxes.append((cursor, cursor + box_width))
            cursor += box_width + theme.scale(4)
        self._tab_boxes = boxes

    def _decorate(self, image: Image.Image, width: int, height: int) -> None:
        self._layout(width)
        tab_height = self._tab_height
        top = (height - tab_height) // 2
        radius = tab_height / 2.0
        for index, (left, right) in enumerate(self._tab_boxes):
            if right > width:
                break
            if index == self._active_index:
                capsule = _rounded_image(right - left, tab_height, radius, fill=rgba("#ffffff", 242))
                image.paste(capsule, (left, top), capsule)
            elif index == self._hover_index:
                capsule = _rounded_image(right - left, tab_height, radius, fill=rgba("#ffffff", 92))
                image.paste(capsule, (left, top), capsule)
        # 底部分隔线
        if height > 2:
            line = _rounded_image(width, 1, 0, fill=rgba(theme.ROW_LINE, 90))
            image.paste(line, (0, height - 1), line)

    def _on_resize(self, _event) -> None:
        self._redraw_labels()

    def _redraw_labels(self) -> None:
        width = int(self.winfo_width())
        height = int(self.winfo_height())
        if width < 2 or height < 2:
            return
        self._layout(width)
        self.delete("tab_label")
        if self._bg_item is not None:
            self.tag_lower(self._bg_item)
        center_y = height // 2
        for index, label in enumerate(self._tabs):
            left, right = self._tab_boxes[index]
            if right > width:
                break
            active = index == self._active_index
            hover = index == self._hover_index
            font = self._font_bold if active else self._font_normal
            if active:
                color = theme.ACCENT
            elif hover:
                color = theme.TEXT
            else:
                # 亮壁纸上 TEXT_MUTED 偏淡，压深一点更实
                color = theme.mix(theme.TEXT_MUTED, theme.TEXT, 0.45)
            self.create_text(
                (left + right) // 2,
                center_y,
                text=label,
                font=font,
                fill=color,
                anchor="center",
                tags=("tab_label",),
            )

    # -- 交互 -----------------------------------------------------------
    def _index_at(self, x: int) -> int:
        for index, (left, right) in enumerate(self._tab_boxes):
            if left <= x <= right:
                return index
        return -1

    def _on_click(self, event):
        index = self._index_at(int(event.x))
        if index < 0:
            return
        self.focus_set()
        self.set_active(index, notify=True)

    def _on_motion(self, event):
        index = self._index_at(int(event.x))
        if index != self._hover_index:
            self._hover_index = index
            self._refresh_background(quick=False)
            self._redraw_labels()

    def _on_leave(self, _event):
        if self._hover_index != -1:
            self._hover_index = -1
            self._refresh_background(quick=False)
            self._redraw_labels()

    def set_active(self, index: int, notify: bool = False) -> None:
        if not self._tabs:
            return
        index = max(0, min(len(self._tabs) - 1, int(index)))
        changed = index != self._active_index
        self._active_index = index
        if changed or notify:
            self._refresh_background(quick=False)
            self._redraw_labels()
        if notify and self._on_change is not None:
            try:
                self._on_change(index)
            except Exception:
                _log.exception("TabBar.on_change 回调异常")

    def active_index(self) -> int:
        return self._active_index


# ---------------------------------------------------------------- 胶囊按钮
class PillButton(_FrostedCanvas):
    """圆角胶囊按钮。

    - ``kind="primary"``：主题蓝实心，页面主操作；
    - ``kind="ghost"``：白色半透明 + 细边框，次要操作；
    - ``kind="small"``：更小更淡的一档。
    """

    def __init__(self, master, text, command=None, *, kind: str = "ghost", icon=None, font_size: int = 10, width=None, height=None):
        if kind not in ("primary", "ghost", "small"):
            kind = "ghost"
        self._kind = kind
        self._command = command
        self._text = str(text or "")
        self._icon_name = icon
        self._enabled = True
        self._hover = False
        self._pressed = False
        self._icon_anchor = None
        weight = "bold" if kind == "primary" else "normal"
        self._font = tkfont.Font(root=master, font=theme.font(font_size, weight))
        self._icon_size = theme.scale(14 if kind != "small" else 12) if icon else 0
        self._pad_x = theme.scale(10 if kind == "small" else (18 if kind == "primary" else 14))
        self._gap = theme.scale(6) if icon else 0
        self._fixed_width = width is not None
        self._requested_width = theme.scale(width) if width else None
        min_height = self._font.metrics("linespace") + theme.scale(10)
        if height is not None:
            button_height = max(theme.scale(height), min_height)
        elif kind == "primary":
            button_height = max(theme.scale(34), min_height)
        elif kind == "small":
            button_height = max(theme.scale(26), min_height)
        else:
            button_height = max(theme.scale(32), min_height)
        self._height_px = button_height
        button_width = self._requested_width or self._auto_width()
        wallpaper, scrim, solid = resolve_context(master)
        super().__init__(master, wallpaper=wallpaper, scrim=scrim, solid=solid, width=button_width, height=button_height)
        self.configure(height=self._height_px)
        self._sync_geometry()
        self._redraw_content()
        self._apply_cursor()
        self.bind("<Enter>", self._on_enter)
        self.bind("<Leave>", self._on_leave)
        self.bind("<Button-1>", self._on_press)
        self.bind("<ButtonRelease-1>", self._on_release)
        _after_safe(self, 5, lambda: self._refresh_background(False))

    # -- 尺寸 -----------------------------------------------------------
    def _auto_width(self) -> int:
        text_width = self._font.measure(self._text)
        total = text_width + self._pad_x * 2
        if self._icon_size:
            total += self._icon_size + self._gap
        return max(theme.scale(52), total)

    def _sync_geometry(self) -> None:
        width = self._requested_width or self._auto_width()
        self.configure(width=width, height=self._height_px)

    # -- 绘制 -----------------------------------------------------------
    def _palette(self):
        kind = self._kind
        enabled = self._enabled
        hover = self._hover and enabled
        pressed = self._pressed and hover
        if not enabled:
            return {
                "fill": rgba("#ffffff", 110),
                "border": rgba(theme.ROW_LINE, 80),
                "text": theme.TEXT_FAINT,
                "icon_badge": None,
            }
        if kind == "primary":
            base = theme.ACCENT
            if pressed:
                base = theme.mix(base, "#000000", 0.10)
            elif hover:
                base = theme.mix(base, "#ffffff", 0.12)
            return {"fill": rgba(base, 250), "border": None, "text": theme.TEXT_ON_ACCENT, "icon_badge": rgba("#ffffff", 60)}
        if kind == "small":
            fill_alpha = 205 if hover else 175
            border_alpha = 130 if not hover else 170
            return {
                "fill": rgba("#ffffff", fill_alpha),
                "border": rgba(theme.ROW_LINE, border_alpha),
                "text": theme.TEXT_MUTED,
                "icon_badge": None,
            }
        fill_alpha = 238 if hover else 208
        return {
            "fill": rgba("#ffffff", fill_alpha),
            "border": rgba(theme.ACCENT if hover else theme.ROW_LINE, 150 if hover else 150),
            "text": theme.TEXT,
            "icon_badge": None,
        }

    def _decorate(self, image: Image.Image, width: int, height: int) -> None:
        palette = self._palette()
        radius = height / 2.0
        shadow = _rounded_image(width, height, radius, fill=(20, 30, 50, 22))
        if height > 3:
            image.paste(shadow, (0, max(1, theme.scale(1))), shadow)
        body = _rounded_image(
            width,
            height,
            radius,
            fill=palette["fill"],
            outline=palette["border"],
            outline_width=1,
        )
        image.paste(body, (0, 0), body)
        if palette["icon_badge"] and self._icon_anchor is not None:
            center_x, center_y = self._icon_anchor
            badge_size = self._icon_size + theme.scale(6)
            badge = _rounded_image(badge_size, badge_size, badge_size / 2.0, fill=palette["icon_badge"])
            image.paste(
                badge,
                (int(center_x - badge_size / 2), int(center_y - badge_size / 2)),
                badge,
            )

    def _redraw_content(self) -> None:
        width = int(self.winfo_width())
        height = int(self.winfo_height())
        if width < 2 or height < 2:
            width, height = self._requested_width or self._auto_width(), self._height_px
        self.delete("pill_content")
        palette = self._palette()
        text_width = self._font.measure(self._text)
        icon_size = self._icon_size
        gap = self._gap
        total = text_width + (icon_size + gap if icon_size else 0)
        start_x = max(theme.scale(8), (width - total) // 2)
        center_y = height // 2
        if icon_size:
            photo = icons.get_icon(self._icon_name, icon_size)
            self._icon_photo = photo  # 保持引用
            self.create_image(start_x, center_y, anchor="w", image=photo, tags=("pill_content",))
            self._icon_anchor = (start_x + icon_size / 2.0, center_y)
            start_x += icon_size + gap
        else:
            self._icon_anchor = None
        self.create_text(
            start_x,
            center_y,
            text=self._text,
            anchor="w",
            font=self._font,
            fill=palette["text"],
            tags=("pill_content",),
        )
        if self._bg_item is not None:
            self.tag_lower(self._bg_item)

    def _on_resize(self, _event) -> None:
        self._redraw_content()

    # -- 交互 -----------------------------------------------------------
    def _apply_cursor(self) -> None:
        try:
            self.configure(cursor="hand2" if self._enabled else "")
        except Exception:
            pass

    def _on_enter(self, _event):
        if not self._enabled:
            return
        self._hover = True
        self._refresh_background(False)
        self._redraw_content()

    def _on_leave(self, _event):
        self._hover = False
        self._pressed = False
        self._refresh_background(False)
        self._redraw_content()

    def _on_press(self, _event):
        if not self._enabled:
            return
        self._pressed = True
        self._refresh_background(False)
        self._redraw_content()

    def _on_release(self, event):
        if not self._enabled or not self._pressed:
            return
        self._pressed = False
        self._refresh_background(False)
        self._redraw_content()
        inside = 0 <= int(event.x) <= self.winfo_width() and 0 <= int(event.y) <= self.winfo_height()
        if inside:
            self.invoke()

    # -- 对外 -----------------------------------------------------------
    def invoke(self) -> None:
        if not self._enabled or self._command is None:
            return
        try:
            self._command()
        except Exception:
            _log.exception("PillButton 回调异常")

    def set_enabled(self, enabled: bool) -> None:
        enabled = bool(enabled)
        if enabled == self._enabled:
            return
        self._enabled = enabled
        self._pressed = False
        self._hover = False
        self._apply_cursor()
        self._refresh_background(False)
        self._redraw_content()

    def is_enabled(self) -> bool:
        return self._enabled

    def set_text(self, text) -> None:
        text = str(text or "")
        if text == self._text:
            return
        self._text = text
        self._sync_geometry()
        self._redraw_content()
        self.after(5, lambda: self._refresh_background(False))

    def text(self) -> str:
        return self._text


# ---------------------------------------------------------------- 搜索框
class SearchBox(tk.Frame):
    """圆角搜索框：占位提示 + 清空按钮 + 180ms 防抖 on_change。"""

    def __init__(self, master, on_change=None, *, width: int = 260, placeholder: str = "搜索…"):
        super().__init__(master)
        self._on_change = on_change
        self._placeholder = str(placeholder or "搜索…")
        self._placeholder_active = False
        self._focused = False
        self._suppress = False
        self._change_job = None
        wallpaper, scrim, solid = resolve_context(master)
        if solid:
            base_color = solid
        else:
            base_color = panel_color(wallpaper, scrim)
        self._field_color = theme.mix(base_color, "#ffffff", 0.88)
        self._border_idle = rgba(theme.ROW_LINE, 170)
        self._border_focus = rgba(theme.ACCENT, 190)
        self._font = tkfont.Font(root=master, font=theme.font(10))
        box_height = max(theme.scale(34), self._font.metrics("linespace") + theme.scale(12))
        self._box_width = theme.scale(width)
        self._box_height = box_height
        self._icon_size = theme.scale(15)
        self._pad_left = theme.scale(10)
        self.configure(width=self._box_width, height=box_height)
        self.pack_propagate(False)
        self.grid_propagate(False)
        self._canvas = _FrostedCanvas(self, wallpaper=wallpaper, scrim=scrim, solid=solid, width=self._box_width, height=box_height)
        self._canvas._decorate = self._decorate_canvas  # type: ignore[method-assign]
        self._canvas.place(x=0, y=0, relwidth=1, relheight=1)
        # 搜索图标
        self._search_photo = icons.get_icon("search", self._icon_size)
        self._canvas.create_image(self._pad_left + self._icon_size // 2, box_height // 2, image=self._search_photo, tags=("search_icon",))
        # 清空按钮（×），有内容时才显示
        self._close_photo = icons.get_icon("close", theme.scale(11))
        self._clear_half = theme.scale(11)
        clear_center = self._box_width - self._pad_left - self._clear_half
        self._clear_center = clear_center
        self._clear_item = self._canvas.create_image(
            clear_center, box_height // 2, image=self._close_photo, tags=("clear_button",)
        )
        self._canvas.tag_bind("clear_button", "<Button-1>", self._on_clear_click)
        self._canvas.tag_bind("clear_button", "<Enter>", lambda _e: self._canvas.configure(cursor="hand2"))
        self._canvas.tag_bind("clear_button", "<Leave>", lambda _e: self._canvas.configure(cursor=""))
        # 输入框
        self._entry = tk.Entry(
            self,
            bd=0,
            highlightthickness=0,
            relief="flat",
            bg=self._field_color,
            fg=theme.TEXT,
            insertbackground=theme.TEXT,
            font=self._font,
        )
        entry_left = self._pad_left + self._icon_size + theme.scale(8)
        entry_right = self._pad_left + self._clear_half * 2 + theme.scale(8)
        self._entry.place(x=entry_left, rely=0.5, anchor="w", relwidth=1, width=-(entry_left + entry_right), height=self._font.metrics("linespace"))
        self._var = tk.StringVar(master=self)
        self._var.trace_add("write", self._on_var_write)
        self._entry.configure(textvariable=self._var)
        self._entry.bind("<FocusIn>", self._on_focus_in)
        self._entry.bind("<FocusOut>", self._on_focus_out)
        self._entry.bind("<Escape>", lambda _e: self._clear(fire=True))
        self._show_placeholder()
        _after_safe(self._canvas, 10, self._canvas.refresh_background)

    # -- 画布装饰 -------------------------------------------------------
    def _decorate_canvas(self, image: Image.Image, width: int, height: int) -> None:
        radius = height / 2.0
        border = self._border_focus if self._focused else self._border_idle
        body = _rounded_image(width, height, radius, fill=rgba(self._field_color, 255), outline=border, outline_width=1)
        image.paste(body, (0, 0), body)

    def _update_clear_visibility(self) -> None:
        has_text = bool(self.get()) and not self._placeholder_active
        try:
            self._canvas.itemconfigure(self._clear_item, state="normal" if has_text else "hidden")
        except Exception:
            pass

    # -- 占位 / 防抖 ----------------------------------------------------
    def _show_placeholder(self) -> None:
        self._suppress = True
        self._placeholder_active = True
        self._var.set(self._placeholder)
        self._entry.configure(fg=theme.TEXT_FAINT)
        self._suppress = False
        self._update_clear_visibility()

    def _hide_placeholder(self) -> None:
        self._suppress = True
        self._placeholder_active = False
        self._var.set("")
        self._entry.configure(fg=theme.TEXT)
        self._suppress = False
        self._update_clear_visibility()

    def _on_var_write(self, *_args):
        if self._suppress or self._placeholder_active:
            return
        self._update_clear_visibility()
        self._schedule_change()

    def _schedule_change(self) -> None:
        if self._change_job is not None:
            try:
                self.after_cancel(self._change_job)
            except Exception:
                pass
        self._change_job = self.after(180, self._fire_change)

    def _fire_change(self) -> None:
        self._change_job = None
        if self._on_change is None:
            return
        try:
            self._on_change(self.get())
        except Exception:
            _log.exception("SearchBox.on_change 回调异常")

    def _on_focus_in(self, _event):
        if self._placeholder_active:
            self._hide_placeholder()
        self._focused = True
        self._canvas.refresh_background()

    def _on_focus_out(self, _event):
        self._focused = False
        if not self._var.get() and not self._placeholder_active:
            self._show_placeholder()
        self._canvas.refresh_background()

    def _on_clear_click(self, _event):
        self._clear(fire=True)
        return "break"

    def _clear(self, fire: bool = False) -> None:
        if self._placeholder_active:
            self._hide_placeholder()
            self._show_placeholder()
        else:
            self._suppress = True
            self._var.set("")
            self._suppress = False
            self._show_placeholder()
        self._entry.focus_set()
        self._update_clear_visibility()
        if fire:
            self._schedule_change()

    # -- 对外 -----------------------------------------------------------
    def get(self) -> str:
        if self._placeholder_active:
            return ""
        return self._var.get()

    def set(self, text) -> None:
        """设置文本（不触发 on_change，避免调用方初始化时回调自己）。"""
        if self._change_job is not None:
            try:
                self.after_cancel(self._change_job)
            except Exception:
                pass
            self._change_job = None
        self._suppress = True
        self._placeholder_active = False
        text = str(text or "")
        self._var.set(text)
        self._entry.configure(fg=theme.TEXT)
        self._suppress = False
        if not text:
            self._show_placeholder()
        self._update_clear_visibility()

    def focus(self) -> None:
        self._entry.focus_set()

    def entry(self) -> tk.Entry:
        return self._entry


# ---------------------------------------------------------------- 小标签
class Chip(_FrostedCanvas):
    """平台 / 来源小标签（Steam / Epic / GOG / 风灵月影 / 小幸）。"""

    def __init__(self, master, text, *, color: str = "#3b6ef5", width=None):
        self._text = str(text or "")
        self._color = color or theme.ACCENT
        self._font = tkfont.Font(root=master, font=theme.font(9))
        height = max(theme.scale(22), self._font.metrics("linespace") + theme.scale(6))
        chip_width = theme.scale(width) if width else self._font.measure(self._text) + theme.scale(22)
        wallpaper, scrim, solid = resolve_context(master)
        super().__init__(master, wallpaper=wallpaper, scrim=scrim, solid=solid, width=chip_width, height=height)
        self._chip_height = height
        self._label_id = self.create_text(
            chip_width // 2,
            height // 2,
            text=self._text,
            font=self._font,
            fill=theme.mix(self._color, "#101522", 0.22),
            anchor="center",
            tags=("chip_text",),
        )
        _after_safe(self, 5, lambda: self._refresh_background(False))

    def _decorate(self, image: Image.Image, width: int, height: int) -> None:
        radius = height / 2.0
        body = _rounded_image(
            width,
            height,
            radius,
            fill=rgba(self._color, 46),
            outline=rgba(self._color, 130),
            outline_width=1,
        )
        image.paste(body, (0, 0), body)

    def _on_resize(self, _event) -> None:
        width = int(self.winfo_width())
        height = int(self.winfo_height())
        if width < 2 or height < 2:
            return
        self.coords(self._label_id, width // 2, height // 2)
        if self._bg_item is not None:
            self.tag_lower(self._bg_item)

    def text(self) -> str:
        return self._text


# ---------------------------------------------------------------- 卡片
class _CardCanvas(_FrostedCanvas):
    def __init__(self, master, *, wallpaper=None, scrim: int = 45, solid=None, card_fill: str = "#ffffff", **kwargs):
        self._card_fill = card_fill
        super().__init__(master, wallpaper=wallpaper, scrim=scrim, solid=solid, **kwargs)

    def _decorate(self, image: Image.Image, width: int, height: int) -> None:
        radius = theme.scale(10)
        panel = _rounded_image(
            width,
            height,
            radius,
            fill=rgba(self._card_fill, 255),
            outline=rgba(theme.mix(theme.ROW_LINE, "#ffffff", 0.3), 130),
            outline_width=1,
        )
        image.paste(panel, (0, 0), panel)


class Card(tk.Frame):
    """圆角卡片面板（设置页分组用）。

    ``self.body`` 是放子控件的普通 Frame（bg 已配成卡片底色，可直接往里 pack）。

    卡片放在不透明页面里时，Canvas 底色直接用页面纯色，圆角外才和页面无缝；
    放在磨砂页面上时，圆角外是磨砂壁纸，卡片本体仍是浅色圆角块。
    """

    def __init__(self, master, *, title=None, wallpaper=None, scrim: int = 45, padding: int = 12):
        super().__init__(master)
        context_wp, _context_scrim, context_solid = resolve_context(master)
        self._pad = theme.scale(padding)
        self._title = title
        if context_solid is not None:
            # 不透明页面：底图 = 页面色，卡片填 = 页面色提亮
            canvas_wallpaper, canvas_scrim, canvas_solid = None, 0, context_solid
            card_fill = theme.mix(context_solid, "#ffffff", 0.55)
        else:
            if wallpaper is None:
                wallpaper = context_wp
            canvas_wallpaper, canvas_scrim, canvas_solid = wallpaper, scrim, None
            tint = wallpaper.tint(scrim=scrim) if wallpaper is not None else _fallback_bg()
            card_fill = theme.mix(tint, "#ffffff", 0.5)
        self._card_fill = card_fill
        self.configure(bg=card_fill)
        title_font = tkfont.Font(root=self, font=theme.font(11, "bold"))
        self._title_font = title_font
        self._title_height = title_font.metrics("linespace") + theme.scale(8) if title else 0
        self._canvas = _CardCanvas(
            self,
            wallpaper=canvas_wallpaper,
            scrim=canvas_scrim,
            solid=canvas_solid,
            card_fill=card_fill,
        )
        self._canvas.place(x=0, y=0, relwidth=1, relheight=1)
        if title:
            self._canvas.create_text(
                self._pad + theme.scale(2),
                self._pad,
                text=str(title),
                font=title_font,
                fill=theme.TEXT,
                anchor="nw",
                tags=("card_title",),
            )
        self.body = tk.Frame(self, bg=card_fill, highlightthickness=0, bd=0)
        self.body.pack(fill="both", expand=True, padx=self._pad, pady=(self._pad + self._title_height, self._pad))
        self.body._frosted_ctx = {"wallpaper": None, "scrim": 0, "solid": card_fill}


# ---------------------------------------------------------------- 提示气泡
class Tooltip:
    """轻量提示气泡：跟随鼠标，深色底 + 白字，可延迟显示。

    - ``tooltip.bind(widget, "说明文字")``：悬停自动显示；
    - ``tooltip.show(text, x, y)`` / ``tooltip.hide()``：给 CanvasTable 这种
      自己算行位置的地方用。
    """

    def __init__(self, master=None, *, delay: int = 480, bg: str = "#2c3442", fg: str = "#f4f7fc", font_size: int = 9):
        self._master = master
        self._delay = max(0, int(delay))
        self._bg = bg
        self._fg = fg
        self._font_size = int(font_size)
        self._window = None
        self._label = None
        self._job = None
        self._text = ""

    @property
    def _root(self):
        if self._master is not None:
            try:
                return self._master.winfo_toplevel()
            except Exception:
                return None
        return tk._default_root  # noqa: SLF001

    def bind(self, widget, text=None):
        def on_enter(_event):
            self.show(text or "", delay=self._delay)

        def on_leave(_event):
            self.hide()

        widget.bind("<Enter>", on_enter, add="+")
        widget.bind("<Leave>", on_leave, add="+")
        widget.bind("<ButtonPress>", lambda _e: self.hide(), add="+")
        return self

    def show(self, text, x=None, y=None, *, delay: int | None = None):
        text = str(text or "")
        if not text:
            self.hide()
            return
        if x is not None and y is not None:
            self._x, self._y = int(x), int(y)
        else:
            root = self._root
            if root is None:
                return
            self._x, self._y = root.winfo_pointerx() + theme.scale(14), root.winfo_pointery() + theme.scale(18)
        self._text = text
        wait = self._delay if delay is None else max(0, int(delay))
        self._cancel_job()
        if wait <= 0:
            self._display()
        else:
            self._job = None
            root = self._root
            if root is not None:
                self._job = root.after(wait, self._display)

    def move(self, x, y):
        self._x, self._y = int(x), int(y)
        if self._window is not None:
            self._place()

    def _display(self):
        self._job = None
        root = self._root
        if root is None or not self._text:
            return
        if self._window is None:
            try:
                window = tk.Toplevel(root)
                window.overrideredirect(True)
                window.attributes("-topmost", True)
                try:
                    window.attributes("-alpha", 0.97)
                except Exception:
                    pass
                label = tk.Label(
                    window,
                    text=self._text,
                    bg=self._bg,
                    fg=self._fg,
                    font=theme.font(self._font_size),
                    justify="left",
                    anchor="w",
                    padx=theme.scale(10),
                    pady=theme.scale(6),
                    wraplength=theme.scale(380),
                )
                label.pack()
                window.update_idletasks()
                self._window = window
                self._label = label
            except Exception:
                _log.debug("提示气泡创建失败", exc_info=True)
                self._window = None
                return
        else:
            self._label.configure(text=self._text)
            self._window.update_idletasks()
        self._place()
        try:
            self._window.deiconify()
            self._window.lift()
        except Exception:
            pass

    def _place(self):
        if self._window is None:
            return
        self._window.update_idletasks()
        width = self._window.winfo_reqwidth()
        height = self._window.winfo_reqheight()
        screen_w = self._window.winfo_screenwidth()
        screen_h = self._window.winfo_screenheight()
        x = max(0, min(self._x, screen_w - width - 6))
        y = max(0, min(self._y, screen_h - height - 6))
        self._window.geometry(f"+{x}+{y}")

    def _cancel_job(self):
        if self._job is not None:
            root = self._root
            if root is not None:
                try:
                    root.after_cancel(self._job)
                except Exception:
                    pass
            self._job = None

    def hide(self):
        self._cancel_job()
        if self._window is not None:
            try:
                self._window.withdraw()
            except Exception:
                pass

    def destroy(self):
        self._cancel_job()
        if self._window is not None:
            try:
                self._window.destroy()
            except Exception:
                pass
        self._window = None
        self._label = None


# ---------------------------------------------------------------- 状态文字
class StatusText(tk.Label):
    """状态栏文字，切换内容时带一个很短的颜色淡入（可关）。"""

    def __init__(self, master, text: str = "", *, font_size: int = 9, color: str | None = None, bg: str | None = None):
        wallpaper, scrim, solid = resolve_context(master)
        if bg is None:
            if solid:
                bg = solid
            elif wallpaper is not None:
                bg = wallpaper.tint(scrim=scrim)
            else:
                bg = _fallback_bg()
        self._target_fg = color or theme.TEXT_MUTED
        super().__init__(
            master,
            text=str(text or ""),
            bg=bg,
            fg=self._target_fg,
            font=theme.font(font_size),
            anchor="w",
            bd=0,
            highlightthickness=0,
            padx=theme.scale(2),
        )
        self._fade_job = None

    def set_text(self, text, fade: bool = True) -> None:
        text = str(text or "")
        if text == self.cget("text"):
            return
        self.configure(text=text)
        if not fade:
            self.configure(fg=self._target_fg)
            return
        self._cancel_fade()
        background = self.cget("bg")

        def step(index: int) -> None:
            ratio = min(1.0, index / 8.0)
            self.configure(fg=theme.mix(background, self._target_fg, ratio))
            if index < 8:
                self._fade_job = self.after(22, lambda: step(index + 1))
            else:
                self._fade_job = None

        step(0)

    def set(self, text, fade: bool = True) -> None:
        self.set_text(text, fade=fade)

    def _cancel_fade(self):
        if self._fade_job is not None:
            try:
                self.after_cancel(self._fade_job)
            except Exception:
                pass
            self._fade_job = None

    def destroy(self):
        self._cancel_fade()
        super().destroy()


# ---------------------------------------------------------------- ttk 样式
_CHECK_IMAGE_CACHE: dict[str, list] = {}


def _check_images(root):
    """自绘 ttk.Checkbutton 的方形指示器（clam 自带的是个「叉」，太丑）。"""
    key = str(root)
    cached = _CHECK_IMAGE_CACHE.get(key)
    if cached is not None:
        return cached
    size = theme.scale(18)
    right_gap = theme.scale(6)
    width = size + right_gap
    radius = max(2, theme.scale(3))
    images: list = []

    def make(selected: bool, disabled: bool = False):
        image = Image.new("RGBA", (width * _SS, size * _SS), (0, 0, 0, 0))
        draw = ImageDraw.Draw(image)
        if selected:
            fill = rgba(theme.mix(theme.ACCENT, "#ffffff", 0.45 if disabled else 0.0), 255)
            border = rgba(theme.mix(theme.ACCENT, "#000000", 0.1), 255)
        else:
            fill = rgba("#ffffff", 230)
            border = rgba(theme.mix(theme.ROW_LINE, "#ffffff", 0.3), 255)
        draw.rounded_rectangle(
            [0, 0, size * _SS - 1, size * _SS - 1],
            radius=radius * _SS,
            fill=fill,
            outline=border,
            width=max(1, _SS // 2),
        )
        if selected:
            stroke = max(2, int(size * 0.16)) * _SS
            draw.line(
                [
                    (size * _SS * 0.24, size * _SS * 0.52),
                    (size * _SS * 0.43, size * _SS * 0.72),
                    (size * _SS * 0.78, size * _SS * 0.30),
                ],
                fill=(255, 255, 255, 255),
                width=stroke,
                joint="curve",
            )
        photo = ImageTk.PhotoImage(image.resize((width, size), Image.LANCZOS), master=root)
        images.append(photo)
        return photo

    off = make(False)
    on = make(True)
    off_disabled = make(False, disabled=True)
    on_disabled = make(True, disabled=True)
    _CHECK_IMAGE_CACHE[key] = [off, on, off_disabled, on_disabled]
    return _CHECK_IMAGE_CACHE[key]


def setup_ttk_styles(root, wallpaper=None, scrim: int = 35) -> None:
    """把 Combobox / Entry / Scrollbar / Checkbutton 压成扁平风格。

    Tk 的 ttk 控件不支持透明，这里用「面板平均色」兜底（旧版同样做法）；
    想完全透明请用本模块的 Canvas 系列控件。
    """
    global _ACTIVE_WALLPAPER, _ACTIVE_SCRIM, _ACTIVE_ROOT
    if root is None:
        return
    _ACTIVE_ROOT = root
    _ACTIVE_WALLPAPER = wallpaper
    _ACTIVE_SCRIM = int(scrim)
    # 优先用调用方显式设置的 root 背景色：不透明 Frame 页面（常见做法）里的 ttk 控件
    # 会因此和页面同色；没设置时才退回磨砂面板平均色。
    base = None
    try:
        root_bg = root.cget("bg")
    except Exception:
        root_bg = ""
    if isinstance(root_bg, str) and root_bg.startswith("#") and len(root_bg) in (4, 7):
        base = root_bg
    if base is None:
        base = panel_color(wallpaper, scrim)
    if not hasattr(root, "_frosted_ctx"):
        try:
            root._frosted_ctx = {"wallpaper": wallpaper, "scrim": int(scrim), "solid": None}
        except Exception:
            pass
    try:
        root.configure(bg=base)
    except Exception:
        pass
    style = ttk.Style(root)
    try:
        style.theme_use("clam")
    except Exception:
        _log.debug("clam 主题不可用", exc_info=True)
    field_bg = theme.mix(base, "#ffffff", 0.72)
    field_hover = theme.mix(base, "#ffffff", 0.85)
    border = theme.mix(theme.ROW_LINE, base, 0.35)
    font_normal = theme.font(10)
    # 扁平化基础样式
    style.configure("TFrame", background=base)
    style.configure("TLabel", background=base, foreground=theme.TEXT)
    style.configure("Muted.TLabel", background=base, foreground=theme.TEXT_MUTED)
    style.configure("TLabelframe", background=base, foreground=theme.TEXT, bordercolor=border, relief="flat")
    style.configure("TLabelframe.Label", background=base, foreground=theme.TEXT_MUTED)
    style.configure("TSeparator", background=border)
    style.configure("TButton", background=field_bg, foreground=theme.TEXT, bordercolor=border, relief="flat", padding=(10, 5), font=font_normal)
    style.map(
        "TButton",
        background=[("pressed", theme.mix(base, theme.ROW_LINE, 0.5)), ("active", field_hover)],
        bordercolor=[("focus", theme.ACCENT)],
    )
    # Combobox
    style.configure(
        "TCombobox",
        fieldbackground=field_bg,
        background=field_hover,
        foreground=theme.TEXT,
        arrowcolor=theme.TEXT_MUTED,
        bordercolor=border,
        lightcolor=field_bg,
        darkcolor=field_bg,
        padding=(8, 4),
        relief="flat",
        font=font_normal,
    )
    style.map(
        "TCombobox",
        fieldbackground=[("readonly", field_bg), ("disabled", base)],
        foreground=[("readonly", theme.TEXT), ("disabled", theme.TEXT_FAINT)],
        selectbackground=[("readonly", field_bg)],
        selectforeground=[("readonly", theme.TEXT)],
        bordercolor=[("focus", theme.ACCENT)],
        arrowcolor=[("active", theme.ACCENT)],
    )
    # Entry
    style.configure(
        "TEntry",
        fieldbackground=field_bg,
        foreground=theme.TEXT,
        insertcolor=theme.TEXT,
        bordercolor=border,
        lightcolor=field_bg,
        darkcolor=field_bg,
        padding=(8, 4),
    )
    style.map(
        "TEntry",
        fieldbackground=[("disabled", base)],
        bordercolor=[("focus", theme.ACCENT)],
    )
    # 滚动条
    for orient in ("Vertical", "Horizontal"):
        style.configure(
            f"{orient}.TScrollbar",
            background=theme.SCROLLBAR,
            troughcolor=base,
            bordercolor=base,
            arrowcolor=theme.TEXT_MUTED,
            lightcolor=theme.SCROLLBAR,
            darkcolor=theme.SCROLLBAR,
            relief="flat",
            gripcount=0,
        )
        style.map(
            f"{orient}.TScrollbar",
            background=[("active", theme.mix(theme.SCROLLBAR, "#ffffff", 0.2))],
            arrowcolor=[("active", theme.ACCENT)],
        )
    # 复选框：clam 自带的 selected 指示器是个「叉」，换成自绘的圆角方块 + 对勾
    try:
        off_image, on_image, off_disabled, on_disabled = _check_images(root)
        style.element_create(
            "Custom.Checkbutton.indicator",
            "image",
            off_image,
            ("selected", on_image),
            ("disabled", off_disabled),
            ("disabled", "selected", on_disabled),
        )
        style.layout(
            "TCheckbutton",
            [
                (
                    "Checkbutton.padding",
                    {
                        "sticky": "nswe",
                        "children": [
                            ("Custom.Checkbutton.indicator", {"side": "left", "sticky": ""}),
                            (
                                "Checkbutton.focus",
                                {
                                    "side": "left",
                                    "sticky": "w",
                                    "children": [("Checkbutton.label", {"sticky": "nswe"})],
                                },
                            ),
                        ],
                    },
                )
            ],
        )
    except tk.TclError:
        _log.debug("自绘 Checkbutton 指示器不可用，退回 clam 默认", exc_info=True)
    style.configure(
        "TCheckbutton",
        background=base,
        foreground=theme.TEXT,
        focuscolor=base,
        font=font_normal,
        padding=(0, theme.scale(2)),
    )
    style.map(
        "TCheckbutton",
        background=[("active", base)],
        foreground=[("disabled", theme.TEXT_FAINT)],
    )
    style.configure("TRadiobutton", background=base, foreground=theme.TEXT, focuscolor=base, font=font_normal)
    style.map("TRadiobutton", background=[("active", base)])
    # Combobox 下拉列表（Windows 上这条 option 才是列表配色）
    try:
        root.option_add("*TCombobox*Listbox.background", field_bg)
        root.option_add("*TCombobox*Listbox.foreground", theme.TEXT)
        root.option_add("*TCombobox*Listbox.selectBackground", theme.ACCENT)
        root.option_add("*TCombobox*Listbox.selectForeground", theme.TEXT_ON_ACCENT)
        root.option_add("*TCombobox*Listbox.font", font_normal)
    except Exception:
        pass
