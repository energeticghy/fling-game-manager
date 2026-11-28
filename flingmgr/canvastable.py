"""Canvas 自绘表格（替代 ttk.Treeview）。

为什么不用 Treeview：Treeview 整块只能设一个纯色，列表铺满页面时壁纸就被一大块
不透明颜色盖住。这里的做法是：

1. 用 :class:`flingmgr.background.Wallpaper` 裁出表格区域对应的**磨砂面板**底图；
2. 把表头、行底色、选中/悬浮色、行分隔线、操作胶囊按钮**按 alpha 合成进 PIL 图片**；
3. 图片用 ``ImageTk.PhotoImage`` 贴到 Canvas 上，文字和图标再用 canvas item 画在图片之上。

所以行与行之间能透出壁纸，选中行也是半透明叠加；800 行只合成可见的 ~20 行，滚动流畅。

行 / 列 dict 的字段见任务契约：
- 列：``key, title, width, min_width, stretch, anchor, sortable``（另支持可选 ``priority``）
- 行：``key, cells, icon, action, action_kind, disabled, tooltip``（另支持 ``row_bg / hover_bg``）
"""

from __future__ import annotations

import time
import tkinter as tk
from tkinter import font as tkfont

from PIL import Image, ImageDraw, ImageTk

from . import icons, theme
from .logging_setup import get_logger
from .widgets import Tooltip, frosted_picture, panel_color, resolve_context, rgba
from .widgets import _rounded_image as _rounded  # 同项目内部复用圆角图缓存

_log = get_logger(__name__)

# 鼠标事件 state 位（Windows/X11 通用）
_STATE_SHIFT = 0x0001
_STATE_CONTROL = 0x0004

# 操作胶囊的配色/图标：action_kind -> (底色, 描边, 文字色, 图标)
_PILL_STYLES = {
    "launch": (theme.OK_SOFT, theme.OK, "#146b43", "check_green"),
    "update": (theme.WARN_SOFT, theme.WARN, "#8a5410", "bulb_amber"),
    "download": (theme.INFO_SOFT, theme.INFO, "#1f5da8", "download_blue"),
}
_PILL_DEFAULT = ("#ffffff", theme.ROW_LINE, theme.TEXT_MUTED, None)


class CanvasTable(tk.Frame):
    """半透明自绘表格。"""

    def __init__(
        self,
        master,
        columns,
        *,
        wallpaper=None,
        scrim: int = 35,
        row_height: int = 34,
        header_height: int = 40,
        on_sort=None,
        on_activate=None,
        on_action=None,
        on_select=None,
        empty_text: str = "没有数据",
        height=None,
    ):
        super().__init__(master)
        context_wallpaper, context_scrim, context_solid = resolve_context(master)
        self._wallpaper = wallpaper if wallpaper is not None else context_wallpaper
        self._scrim = int(scrim) if scrim is not None else int(context_scrim)
        self._solid_bg = context_solid if self._wallpaper is None else None
        self._on_sort = on_sort
        self._on_activate = on_activate
        self._on_action = on_action
        self._on_select = on_select
        self._empty_text = str(empty_text or "没有数据")

        # ---- 字体与尺寸 ----
        self._font = tkfont.Font(root=self, font=theme.font(10))
        self._font_bold = tkfont.Font(root=self, font=theme.font(10, "bold"))
        self._font_header = tkfont.Font(root=self, font=theme.font(10, "bold"))
        self._font_small = tkfont.Font(root=self, font=theme.font(9))
        self._font_pill = tkfont.Font(root=self, font=theme.font(8))
        self._font_empty = tkfont.Font(root=self, font=theme.font(11))
        self._icon_size = theme.scale(16)
        self._icon_gutter = self._icon_size + theme.scale(8)
        self._cell_pad = theme.scale(10)
        self._sbar_w = theme.scale(10)
        self._header_h = max(theme.scale(header_height), self._font_header.metrics("linespace") + theme.scale(12))
        self._row_h = max(theme.scale(row_height), self._font.metrics("linespace") + theme.scale(10))
        self._pill_icon_size = theme.scale(13)
        self._pill_gap = theme.scale(4)
        self._pill_pad = theme.scale(9)
        self._pill_h = min(self._row_h - theme.scale(8), self._font_small.metrics("linespace") + theme.scale(8))

        # ---- 数据 ----
        self._columns_raw: list[dict] = []
        self._cols: list[dict] = []
        self._rows: list[dict] = []
        self._row_index: dict[str, int] = {}
        self._selected: set[str] = set()
        self._anchor_key: str | None = None
        self._focus_key: str | None = None
        self._sort_key: str | None = None
        self._sort_desc = False
        self._action_key = None
        self._content_h = 0

        # ---- 滚动 / 悬停 ----
        self._scroll = 0.0
        self._target_scroll = 0.0
        self._anim_job = None
        self._hover_index = -1
        self._hover_pill_key = None
        self._pill_boxes: dict[str, dict] = {}
        self._pressed_pill: str | None = None
        self._thumb_box = None
        self._track_box = None
        self._dragging_sbar = False
        self._drag_offset = 0.0
        self._drag_scroll = 0.0

        # ---- 缓存 / 会话 ----
        self._backdrop_base: Image.Image | None = None
        self._backdrop_key = None
        self._last_backdrop: Image.Image | None = None
        self._overlay_cache: dict[tuple, Image.Image] = {}
        self._pill_cache: dict[tuple, Image.Image] = {}
        self._text_cache: dict[tuple, str] = {}
        self._bg_photo: ImageTk.PhotoImage | None = None
        self._bg_item = None
        self._empty_capsule_photo = None
        self._icon_refs: list = []
        self._visible_first = 0
        self._visible_last = 0
        self._layout_width = 0
        self._size = (0, 0)
        self._resize_job = None
        self._tooltip = Tooltip(self, delay=600)
        self._tooltip_job = None
        self._tooltip_row_key = None
        self.last_redraw_ms = 0.0
        self.last_set_rows_ms = 0.0

        # ---- 画布 ----
        self._canvas = tk.Canvas(
            self,
            highlightthickness=0,
            bd=0,
            bg=self._solid_bg or panel_color(self._wallpaper, self._scrim),
            takefocus=1,
        )
        self._canvas.pack(fill="both", expand=True)
        if height is not None:
            try:
                self._canvas.configure(height=theme.scale(height))
            except Exception:
                pass
        self._bind_events()

        if columns:
            self.set_columns(columns)
        else:
            self._redraw()

    # ================================================================ 公开 API
    def set_columns(self, columns) -> None:
        self._columns_raw = [dict(item) for item in (columns or [])]
        self._normalize_columns()
        valid_keys = {column["key"] for column in self._cols}
        if self._sort_key not in valid_keys:
            self._sort_key = None
            self._sort_desc = False
        self._layout_width = 0
        self._backdrop_base = None
        self._backdrop_key = None
        self._last_backdrop = None
        self._redraw()

    def set_rows(self, rows) -> None:
        started = time.perf_counter()
        normalized: list[dict] = []
        for index, raw in enumerate(rows or []):
            if not isinstance(raw, dict):
                continue
            key = raw.get("key")
            key = str(key) if key is not None else f"row{index}"
            cells_raw = raw.get("cells") or {}
            cells = {}
            if isinstance(cells_raw, dict):
                for cell_key, value in cells_raw.items():
                    cells[str(cell_key)] = "" if value is None else str(value)
            action = raw.get("action")
            normalized.append(
                {
                    "key": key,
                    "cells": cells,
                    "icon": raw.get("icon"),
                    "action": None if action is None else str(action),
                    "action_kind": raw.get("action_kind"),
                    "disabled": bool(raw.get("disabled", False)),
                    "tooltip": raw.get("tooltip"),
                    "row_bg": raw.get("row_bg"),
                    "hover_bg": raw.get("hover_bg"),
                }
            )
        self._rows = normalized
        self._row_index = {row["key"]: index for index, row in enumerate(normalized)}
        self._selected &= set(self._row_index)
        if self._focus_key not in self._row_index:
            self._focus_key = None
        if self._anchor_key not in self._row_index:
            self._anchor_key = None
        self._content_h = len(self._rows) * self._row_h
        self._hover_index = -1
        self._hover_pill_key = None
        self._pill_boxes.clear()
        self._scroll = self._clamp_scroll(self._scroll)
        self._target_scroll = self._scroll
        self.last_set_rows_ms = (time.perf_counter() - started) * 1000.0
        self._redraw()

    def selected_keys(self) -> list[str]:
        return [row["key"] for row in self._rows if row["key"] in self._selected]

    def clear_selection(self) -> None:
        if not self._selected:
            return
        self._selected.clear()
        self._notify_select()
        self._redraw()

    def select_keys(self, keys) -> None:
        """批量设置选中（额外的便利方法，不在硬性契约里）。"""
        wanted = {str(key) for key in (keys or [])}
        self._selected = {key for key in wanted if key in self._row_index}
        if self._selected and self._focus_key not in self._selected:
            self._focus_key = next(iter(self._selected))
        self._notify_select()
        self._redraw()

    def sort_indicator(self) -> tuple[str | None, bool]:
        return (self._sort_key, self._sort_desc)

    def refresh(self) -> None:
        self._backdrop_base = None
        self._backdrop_key = None
        self._last_backdrop = None
        self._layout_width = 0
        self._redraw(quick=False)

    def row_count(self) -> int:
        return len(self._rows)

    def rows(self) -> list[dict]:
        return list(self._rows)

    def canvas(self) -> tk.Canvas:
        return self._canvas

    def destroy(self):
        self._cancel_jobs()
        try:
            self._tooltip.destroy()
        except Exception:
            pass
        super().destroy()

    # ================================================================ 事件绑定
    def _bind_events(self) -> None:
        canvas = self._canvas
        canvas.bind("<Configure>", self._on_configure)
        canvas.bind("<Button-1>", self._on_press)
        canvas.bind("<ButtonRelease-1>", self._on_release)
        canvas.bind("<Double-Button-1>", self._on_double_click)
        canvas.bind("<Motion>", self._on_motion)
        canvas.bind("<Leave>", self._on_leave)
        canvas.bind("<MouseWheel>", self._on_wheel)
        canvas.bind("<Up>", lambda event: self._key_move(-1, event) or "break")
        canvas.bind("<Down>", lambda event: self._key_move(1, event) or "break")
        canvas.bind("<Prior>", lambda event: self._key_page(-1) or "break")
        canvas.bind("<Next>", lambda event: self._key_page(1) or "break")
        canvas.bind("<Home>", lambda event: self._key_edge(0) or "break")
        canvas.bind("<End>", lambda event: self._key_edge(-1) or "break")
        canvas.bind("<space>", lambda event: self._key_activate() or "break")
        canvas.bind("<Control-a>", lambda event: self._key_select_all() or "break")
        canvas.bind("<Control-A>", lambda event: self._key_select_all() or "break")

    # ================================================================ 布局
    def _normalize_columns(self) -> None:
        columns: list[dict] = []
        for index, raw in enumerate(self._columns_raw):
            key = str(raw.get("key") or f"col{index}")
            width = raw.get("width") or 120
            min_width = raw.get("min_width") or max(48, int(float(width) * 0.5))
            anchor = raw.get("anchor") or "w"
            if anchor not in ("w", "e", "center"):
                anchor = "w"
            columns.append(
                {
                    "key": key,
                    "title": str(raw.get("title") or ""),
                    "width": theme.scale(width),
                    "min_width": theme.scale(min_width),
                    "stretch": bool(raw.get("stretch", False)),
                    "anchor": anchor,
                    "sortable": bool(raw.get("sortable", True)),
                    "priority": int(raw.get("priority") or 0),
                    "x": 0,
                    "w": theme.scale(width),
                }
            )
        self._cols = columns
        self._action_key = None
        for column in columns:
            key = column["key"].lower()
            title = column["title"]
            if key in ("action", "ops", "operation", "操作") or title in ("操作", "动作"):
                self._action_key = column["key"]
                break

    def _layout_columns(self, width: int) -> None:
        columns = self._cols
        if not columns:
            return
        available = max(1, width - self._sbar_w)
        # 每次都从列定义里的基准宽度重算（不能沿用上一次压缩后的 w，否则 resize 会越缩越小）
        for column in columns:
            column["w"] = column["width"]
        natural = sum(column["width"] for column in columns)
        weights = [column["width"] for column in columns]
        if natural <= available:
            extra = available - natural
            stretch = [index for index, column in enumerate(columns) if column["stretch"]]
            if not stretch:
                stretch = [len(columns) - 1]
            base_total = sum(weights[index] for index in stretch) or 1
            distributed = 0
            for position, index in enumerate(stretch):
                if position == len(stretch) - 1:
                    share = extra - distributed
                else:
                    share = int(extra * weights[index] / base_total)
                    distributed += share
                columns[index]["w"] = weights[index] + max(0, share)
        else:
            deficit = natural - available
            order = sorted(
                range(len(columns)),
                key=lambda index: (
                    columns[index]["priority"],
                    0 if columns[index]["stretch"] else 1,
                    -columns[index]["width"],
                ),
            )
            for index in order:
                if deficit <= 0:
                    break
                column = columns[index]
                slack = column["width"] - column["min_width"]
                if slack <= 0:
                    continue
                take = min(slack, deficit)
                column["w"] = column["width"] - take
                deficit -= take
            # 压到 min_width 还不够：整体按比例再压（保底 36px，宁可截断不溢出）
            if deficit > 0:
                floor = max(theme.scale(36), 24)
                for column in columns:
                    slack = column["w"] - floor
                    if slack > 0 and deficit > 0:
                        take = min(slack, deficit)
                        column["w"] -= take
                        deficit -= take
        # 防止拉伸取整差 1px 留下缝隙
        total = sum(column["w"] for column in columns)
        if total < available and columns:
            columns[-1]["w"] += available - total
        cursor = 0
        for column in columns:
            column["x"] = cursor
            cursor += column["w"]
        self._layout_width = width

    def _ensure_layout(self, width: int) -> None:
        if width == self._layout_width and self._cols:
            return
        self._layout_columns(width)

    def _column_at(self, x: int):
        for column in self._cols:
            if column["x"] <= x <= column["x"] + column["w"]:
                return column
        return None

    # ================================================================ 配置 / resize
    def _on_configure(self, event) -> None:
        size = (int(event.width), int(event.height))
        if size == self._size:
            return
        self._size = size
        self._content_h = len(self._rows) * self._row_h
        self._scroll = self._clamp_scroll(self._scroll)
        self._target_scroll = self._scroll
        self._ensure_layout(size[0])
        # 拖动 resize 时先用拉伸底图顶着，200ms 防抖后再重裁壁纸
        self._redraw(quick=True)
        if self._resize_job is not None:
            try:
                self.after_cancel(self._resize_job)
            except Exception:
                pass
        self._resize_job = self.after(200, self._on_resize_settled)

    def _on_resize_settled(self) -> None:
        self._resize_job = None
        self._backdrop_base = None
        self._backdrop_key = None
        self._redraw(quick=False)

    def _cancel_jobs(self) -> None:
        for attribute in ("_resize_job", "_anim_job", "_tooltip_job"):
            job = getattr(self, attribute, None)
            if job is not None:
                try:
                    self.after_cancel(job)
                except Exception:
                    pass
                setattr(self, attribute, None)

    # ================================================================ 底图
    def _backdrop_key_now(self, width: int, height: int):
        try:
            toplevel = self._canvas.winfo_toplevel()
            return (
                width,
                height,
                self._canvas.winfo_rootx(),
                self._canvas.winfo_rooty(),
                toplevel.winfo_width(),
                toplevel.winfo_height(),
                self._scrim,
            )
        except Exception:
            return (width, height, 0, 0, 0, 0, self._scrim)

    def _get_backdrop(self, width: int, height: int, quick: bool) -> Image.Image:
        if quick and self._last_backdrop is not None:
            try:
                if self._last_backdrop.size == (width, height):
                    return self._last_backdrop
                return self._last_backdrop.resize((width, height), Image.BOX)
            except Exception:
                pass
        if self._solid_bg is not None:
            return Image.new("RGB", (width, height), self._solid_bg)
        if self._wallpaper is not None:
            key = self._backdrop_key_now(width, height)
            if self._backdrop_base is not None and key == self._backdrop_key:
                return self._backdrop_base
            image = frosted_picture(self._canvas, self._wallpaper, self._scrim)
            if image is None:
                image = Image.new("RGB", (width, height), panel_color(self._wallpaper, self._scrim))
            self._backdrop_base = image
            self._backdrop_key = key
            self._last_backdrop = image
            return image
        return Image.new("RGB", (width, height), panel_color(None, self._scrim))

    # ================================================================ 重绘
    def _redraw(self, quick: bool = False) -> None:
        started = time.perf_counter()
        try:
            width = int(self._canvas.winfo_width())
            height = int(self._canvas.winfo_height())
        except tk.TclError:
            return
        if width < 2 or height < 2:
            return
        self._ensure_layout(width)
        body_height = max(0, height - self._header_h)
        first, last = self._visible_range(body_height)
        self._visible_first, self._visible_last = first, last
        try:
            image = self._get_backdrop(width, height, quick).copy()
            self._paint_header(image, width)
            self._paint_rows(image, width, height, first, last)
            self._paint_scrollbar(image, width, height, body_height)
        except Exception:
            _log.exception("表格底图合成失败")
            return
        self._present(image, width, height)
        try:
            self._build_items(width, height, body_height, first, last)
        except Exception:
            _log.exception("表格文字绘制失败")
        self.last_redraw_ms = (time.perf_counter() - started) * 1000.0
        if self.last_redraw_ms > 120:
            _log.debug("表格重绘偏慢：%.1fms（可见 %d 行）", self.last_redraw_ms, max(0, last - first))

    def _visible_range(self, body_height: int) -> tuple[int, int]:
        rows = self._rows
        if not rows or body_height <= 0:
            return (0, 0)
        first = max(0, int(self._scroll) // self._row_h)
        last = min(len(rows), (int(self._scroll) + body_height) // self._row_h + 2)
        return (first, max(first, last))

    def _row_y(self, index: int) -> int:
        return int(round(self._header_h + index * self._row_h - self._scroll))

    def _overlay(self, width: int, height: int, color: str, alpha: int) -> Image.Image:
        key = (width, height, color, int(alpha))
        image = self._overlay_cache.get(key)
        if image is None:
            image = Image.new("RGBA", (max(1, width), max(1, height)), rgba(color, alpha))
            self._overlay_cache[key] = image
            while len(self._overlay_cache) > 40:
                self._overlay_cache.pop(next(iter(self._overlay_cache)))
        return image

    def _paint_header(self, image: Image.Image, width: int) -> None:
        header_height = self._header_h
        overlay = Image.new("RGBA", (width, header_height), rgba(theme.HEADER_BG, theme.HEADER_ALPHA))
        draw = ImageDraw.Draw(overlay)
        for column in self._cols[1:]:
            x = column["x"] - 1
            if 0 < x < width:
                draw.line([(x, 0), (x, header_height - 1)], fill=rgba(theme.ROW_LINE, 80), width=1)
        image.paste(overlay, (0, 0), overlay)
        if header_height >= 2:
            line = self._overlay(width, 1, theme.ROW_LINE, 150)
            image.paste(line, (0, header_height - 1), line)

    def _row_overlay(self, width: int, index: int, row: dict) -> tuple[str, int] | None:
        key = row["key"]
        hovered = index == self._hover_index
        selected = key in self._selected
        if selected:
            color = theme.ACCENT
            alpha = theme.ROW_SELECT_ALPHA + (10 if hovered else 0)
        elif hovered:
            color = row.get("hover_bg") or "#ffffff"
            alpha = 46 if row.get("hover_bg") else theme.ROW_HOVER_ALPHA
        elif row.get("row_bg"):
            color = row["row_bg"]
            alpha = 72
        elif index % 2 == 1:
            color = "#ffffff"
            alpha = theme.ROW_ALT_ALPHA
        else:
            return None
        return (color, alpha)

    def _paint_rows(self, image: Image.Image, width: int, height: int, first: int, last: int) -> None:
        self._pill_boxes.clear()
        header_height = self._header_h
        row_height = self._row_h
        for index in range(first, last):
            row = self._rows[index]
            y = self._row_y(index)
            if y >= height or y + row_height <= header_height:
                continue
            paint_top = max(header_height, y)
            paint_bottom = min(height, y + row_height)
            if paint_bottom - paint_top <= 0:
                continue
            state = self._row_overlay(width, index, row)
            if state is not None:
                color, alpha = state
                overlay = self._overlay(width, row_height, color, alpha)
                if paint_top != y or paint_bottom != y + row_height:
                    overlay = overlay.crop((0, paint_top - y, width, paint_bottom - y))
                image.paste(overlay, (0, paint_top), overlay)
            # 行间细分隔线
            if paint_bottom < height and paint_bottom > header_height:
                line = self._overlay(width, 1, theme.ROW_LINE, 70)
                image.paste(line, (0, paint_bottom - 1), line)
            if paint_top != y or paint_bottom != y + row_height:
                continue  # 被表头/底边裁掉的行不画操作按钮，避免画到表头上
            self._paint_pill(image, width, row, index, y)

    def _paint_pill(self, image: Image.Image, width: int, row: dict, index: int, row_y: int) -> None:
        action = row.get("action")
        if not action or self._action_key is None:
            return
        column = None
        for candidate in self._cols:
            if candidate["key"] == self._action_key:
                column = candidate
                break
        if column is None:
            return
        hovered = index == self._hover_index and self._hover_pill_key == row["key"]
        style = self._pill_style(row.get("action_kind"), hovered, row["disabled"])
        fill, fill_alpha, border, border_alpha, text_color, icon_name = style
        text = str(action)
        gutter = self._icon_gutter if column is self._cols[0] else 0
        # 操作列左右只留很窄的边距：列宽通常只有 ~104~136px，要尽量给胶囊腾地方
        available = max(theme.scale(40), column["w"] - theme.scale(8) * 2 - gutter)
        config = self._choose_pill_config(text, icon_name, available)
        pill_width = config["width"]
        pill_height = self._pill_h
        radius = pill_height / 2.0
        cache_key = (pill_width, pill_height, fill, fill_alpha, border, border_alpha)
        pill_image = self._pill_cache.get(cache_key)
        if pill_image is None:
            pill_image = _rounded(
                pill_width,
                pill_height,
                radius,
                fill=rgba(fill, fill_alpha),
                outline=rgba(border, border_alpha),
                outline_width=1,
            )
            self._pill_cache[cache_key] = pill_image
            while len(self._pill_cache) > 60:
                self._pill_cache.pop(next(iter(self._pill_cache)))
        if column["anchor"] == "center":
            pill_x = column["x"] + (column["w"] - pill_width) // 2
        elif column["anchor"] == "e":
            pill_x = column["x"] + column["w"] - theme.scale(8) - pill_width
        else:
            pill_x = column["x"] + theme.scale(8) + gutter
        pill_y = row_y + (self._row_h - pill_height) // 2
        image.paste(pill_image, (pill_x, pill_y), pill_image)
        pad = config["pad"]
        icon_size = self._pill_icon_size if config["icon"] else 0
        icon_gap = self._pill_gap if config["icon"] else 0
        self._pill_boxes[row["key"]] = {
            "box": (pill_x, pill_y, pill_x + pill_width, pill_y + pill_height),
            "text": text,
            "font": config["font"],
            "text_color": text_color,
            "icon": config["icon"],
            "text_x": pill_x + pad + icon_size + icon_gap,
            "text_max_width": pill_width - pad * 2 - icon_size - icon_gap,
            "icon_x": pill_x + pad + icon_size // 2,
            "center_y": pill_y + pill_height // 2,
        }

    def _choose_pill_config(self, text: str, icon_name, available: int) -> dict:
        """在列宽有限时自动降级（去图标 → 缩内边距 → 小一号字体），避免文字被截断。"""
        combos = []
        if icon_name:
            combos.append((self._font_small, icon_name, self._pill_pad))
        combos.append((self._font_small, None, self._pill_pad))
        combos.append((self._font_small, None, theme.scale(6)))
        combos.append((self._font_pill, None, theme.scale(6)))
        combos.append((self._font_pill, None, theme.scale(4)))
        chosen = combos[-1]
        for font, icon, pad in combos:
            width = font.measure(text) + pad * 2
            if icon:
                width += self._pill_icon_size + self._pill_gap
            if width <= available:
                chosen = (font, icon, pad)
                break
        font, icon, pad = chosen
        width = font.measure(text) + pad * 2
        if icon:
            width += self._pill_icon_size + self._pill_gap
        width = max(theme.scale(44), min(available, width))
        return {"font": font, "icon": icon, "pad": pad, "width": width}

    def _pill_style(self, kind, hovered: bool, disabled: bool):
        if disabled:
            return ("#ffffff", 120, theme.ROW_LINE, 70, theme.TEXT_FAINT, None)
        fill, border, text_color, icon_name = _PILL_STYLES.get(kind, _PILL_DEFAULT)
        fill_alpha = 252 if hovered else 238
        border_alpha = 235 if hovered else 170
        return (fill, fill_alpha, border, border_alpha, text_color, icon_name)

    def _paint_scrollbar(self, image: Image.Image, width: int, height: int, body_height: int) -> None:
        self._thumb_box = None
        self._track_box = None
        if body_height <= 0 or self._content_h <= body_height:
            return
        track_top = self._header_h
        track_height = body_height
        thumb_height = max(theme.scale(26), int(track_height * track_height / max(1, self._content_h)))
        thumb_height = min(track_height, thumb_height)
        max_scroll = max(1.0, self._content_h - body_height)
        ratio = min(1.0, max(0.0, self._scroll / max_scroll))
        thumb_y = track_top + int((track_height - thumb_height) * ratio)
        bar_width = max(3, self._sbar_w // 2)
        bar_x = width - self._sbar_w + (self._sbar_w - bar_width) // 2
        thumb = _rounded(bar_width, thumb_height, bar_width / 2.0, fill=rgba(theme.SCROLLBAR, 150))
        image.paste(thumb, (bar_x, thumb_y), thumb)
        self._thumb_box = (bar_x, thumb_y, bar_x + bar_width, thumb_y + thumb_height)
        self._track_box = (bar_x, track_top, bar_x + bar_width, track_top + track_height)

    def _present(self, image: Image.Image, width: int, height: int) -> None:
        if (
            self._bg_photo is None
            or int(self._bg_photo.width()) != width
            or int(self._bg_photo.height()) != height
        ):
            self._bg_photo = ImageTk.PhotoImage(image, master=self._canvas)
            if self._bg_item is None:
                self._bg_item = self._canvas.create_image(0, 0, anchor="nw", image=self._bg_photo)
            else:
                self._canvas.itemconfigure(self._bg_item, image=self._bg_photo)
        else:
            self._bg_photo.paste(image)
        self._canvas.tag_lower(self._bg_item)

    # ================================================================ 文字 / 图标
    def _build_items(self, width: int, height: int, body_height: int, first: int, last: int) -> None:
        canvas = self._canvas
        canvas.delete("dynamic")
        self._icon_refs.clear()
        self._build_header_items()
        for index in range(first, last):
            row = self._rows[index]
            y = self._row_y(index)
            if y < self._header_h or y + self._row_h > height:
                continue
            self._build_row_items(row, index, y)
        if not self._rows:
            center_x = max(1, width // 2)
            center_y = self._header_h + max(1, body_height // 2)
            text = self._empty_text
            text_width = self._font_empty.measure(text)
            capsule_width = text_width + theme.scale(40)
            capsule_height = self._font_empty.metrics("linespace") + theme.scale(16)
            capsule = _rounded(
                capsule_width,
                capsule_height,
                capsule_height / 2.0,
                fill=rgba("#ffffff", 190),
                outline=rgba(theme.ROW_LINE, 120),
                outline_width=1,
            )
            self._empty_capsule_photo = ImageTk.PhotoImage(capsule, master=canvas)
            canvas.create_image(center_x, center_y, image=self._empty_capsule_photo, tags=("dynamic",))
            canvas.create_text(
                center_x,
                center_y,
                text=text,
                font=self._font_empty,
                fill=theme.TEXT_MUTED,
                anchor="center",
                tags=("dynamic",),
            )

    def _build_header_items(self) -> None:
        canvas = self._canvas
        center_y = self._header_h // 2
        for index, column in enumerate(self._cols):
            title = column["title"]
            if not title:
                continue
            color = theme.TEXT_MUTED
            if self._sort_key == column["key"]:
                title = f"{title} {'▼' if self._sort_desc else '▲'}"
                color = theme.ACCENT
            gutter = self._icon_gutter if index == 0 else 0
            if column["anchor"] == "center":
                x = column["x"] + column["w"] // 2
                anchor = "center"
                available = column["w"] - self._cell_pad * 2
            elif column["anchor"] == "e":
                x = column["x"] + column["w"] - self._cell_pad
                anchor = "e"
                available = column["w"] - self._cell_pad * 2
            else:
                x = column["x"] + self._cell_pad + gutter
                anchor = "w"
                available = column["w"] - self._cell_pad * 2 - gutter
            title = self._truncate(title, self._font_header, max(theme.scale(18), available))
            canvas.create_text(
                x,
                center_y,
                text=title,
                font=self._font_header,
                fill=color,
                anchor=anchor,
                tags=("dynamic",),
            )

    def _build_row_items(self, row: dict, index: int, y: int) -> None:
        canvas = self._canvas
        center_y = y + self._row_h // 2
        disabled = row["disabled"]
        text_color = theme.TEXT_FAINT if disabled else theme.TEXT
        icon_size = self._icon_size
        row_icon = row.get("icon")
        if row_icon:
            try:
                photo = icons.get_icon(row_icon, icon_size)
                self._icon_refs.append(photo)
                first_column = self._cols[0] if self._cols else None
                icon_x = (first_column["x"] + self._cell_pad + icon_size // 2) if first_column else self._cell_pad
                canvas.create_image(icon_x, center_y, image=photo, tags=("dynamic",))
            except Exception:
                _log.debug("行图标绘制失败：%s", row_icon, exc_info=True)
        for column_index, column in enumerate(self._cols):
            if column["key"] == self._action_key and row.get("action"):
                continue
            text = row["cells"].get(column["key"], "")
            if not text:
                continue
            gutter = self._icon_gutter if column_index == 0 else 0
            if column["anchor"] == "center":
                x = column["x"] + column["w"] // 2
                anchor = "center"
                available = column["w"] - self._cell_pad * 2
            elif column["anchor"] == "e":
                x = column["x"] + column["w"] - self._cell_pad
                anchor = "e"
                available = column["w"] - self._cell_pad * 2
            else:
                x = column["x"] + self._cell_pad + gutter
                anchor = "w"
                available = column["w"] - self._cell_pad * 2 - gutter
            text = self._truncate(text, self._font, max(theme.scale(16), available))
            canvas.create_text(
                x,
                center_y,
                text=text,
                font=self._font,
                fill=text_color,
                anchor=anchor,
                tags=("dynamic",),
            )
        pill = self._pill_boxes.get(row["key"])
        if pill is not None:
            self._build_pill_items(pill)

    def _build_pill_items(self, pill: dict) -> None:
        canvas = self._canvas
        if pill["icon"]:
            try:
                photo = icons.get_icon(pill["icon"], self._pill_icon_size)
                self._icon_refs.append(photo)
                canvas.create_image(pill["icon_x"], pill["center_y"], image=photo, tags=("dynamic",))
            except Exception:
                _log.debug("胶囊图标绘制失败", exc_info=True)
        font = pill.get("font") or self._font_small
        text = self._truncate(pill["text"], font, max(theme.scale(20), pill["text_max_width"]))
        canvas.create_text(
            pill["text_x"],
            pill["center_y"],
            text=text,
            font=font,
            fill=pill["text_color"],
            anchor="w",
            tags=("dynamic",),
        )

    def _truncate(self, text: str, font, max_width: int) -> str:
        if max_width <= 0:
            return ""
        key = (text, id(font), max_width)
        cached = self._text_cache.get(key)
        if cached is not None:
            return cached
        result = text
        if font.measure(text) > max_width:
            ellipsis = "…"
            low, high = 0, len(text)
            while low < high:
                middle = (low + high + 1) // 2
                if font.measure(text[:middle] + ellipsis) <= max_width:
                    low = middle
                else:
                    high = middle - 1
            result = text[:low] + ellipsis if low > 0 else ellipsis
        self._text_cache[key] = result
        while len(self._text_cache) > 600:
            self._text_cache.pop(next(iter(self._text_cache)))
        return result

    # ================================================================ 鼠标
    def _row_at(self, y: int):
        if y < self._header_h or not self._rows:
            return None
        relative = int(y - self._header_h + self._scroll)
        if relative < 0:
            return None
        index = relative // self._row_h
        if 0 <= index < len(self._rows):
            return index
        return None

    def _scrollbar_rects(self):
        return self._thumb_box, self._track_box

    def _hit_scrollbar(self, x: int, y: int) -> bool:
        if self._track_box is None:
            return False
        x0, y0, x1, y1 = self._track_box
        return x0 - theme.scale(4) <= x <= x1 + theme.scale(4) and y0 <= y <= y1

    def _on_press(self, event):
        self._canvas.focus_set()
        x, y = int(event.x), int(event.y)
        if self._hit_scrollbar(x, y):
            self._begin_scrollbar_drag(y)
            return "break"
        if y < self._header_h:
            column = self._column_at(x)
            if column is not None and column["sortable"]:
                self._toggle_sort(column["key"])
            return "break"
        index = self._row_at(y)
        if index is None:
            if self._selected:
                self._selected.clear()
                self._notify_select()
                self._redraw()
            return "break"
        row = self._rows[index]
        self._pressed_pill = None
        pill = self._pill_boxes.get(row["key"])
        if pill is not None and not row["disabled"]:
            x0, y0, x1, y1 = pill["box"]
            if x0 <= x <= x1 and y0 <= y <= y1:
                self._pressed_pill = row["key"]
        self._apply_click_selection(index, int(event.state))
        return "break"

    def _on_release(self, event):
        if self._dragging_sbar:
            self._dragging_sbar = False
            self._canvas.configure(cursor="")
            self._redraw()
            return "break"
        key = self._pressed_pill
        self._pressed_pill = None
        if key is not None:
            pill = self._pill_boxes.get(key)
            if pill is not None:
                x0, y0, x1, y1 = pill["box"]
                if x0 <= int(event.x) <= x1 and y0 <= int(event.y) <= y1:
                    self._emit_action(key)
        return "break"

    def _on_double_click(self, event):
        if int(event.y) < self._header_h:
            return "break"
        index = self._row_at(int(event.y))
        if index is None:
            return "break"
        row = self._rows[index]
        if row["disabled"]:
            return "break"
        self._emit_activate(row["key"])
        return "break"

    def _on_motion(self, event):
        x, y = int(event.x), int(event.y)
        if self._dragging_sbar:
            self._update_scrollbar_drag(y)
            return
        index = self._row_at(y)
        new_hover_pill = None
        if index is not None:
            row = self._rows[index]
            pill = self._pill_boxes.get(row["key"])
            if pill is not None and not row["disabled"]:
                x0, y0, x1, y1 = pill["box"]
                if x0 <= x <= x1 and y0 <= y <= y1:
                    new_hover_pill = row["key"]
        changed = index != self._hover_index or new_hover_pill != self._hover_pill_key
        self._hover_index = -1 if index is None else index
        self._hover_pill_key = new_hover_pill
        try:
            self._canvas.configure(cursor="hand2" if new_hover_pill else "")
        except Exception:
            pass
        if changed:
            self._redraw()
        self._update_tooltip(index, event)

    def _on_leave(self, _event):
        self._cancel_tooltip()
        self._tooltip.hide()
        if self._hover_index != -1 or self._hover_pill_key is not None:
            self._hover_index = -1
            self._hover_pill_key = None
            try:
                self._canvas.configure(cursor="")
            except Exception:
                pass
            self._redraw()

    def _on_wheel(self, event):
        if self._rows and self._max_scroll() > 0:
            delta = int(event.delta)
            steps = delta / 120.0 if delta else 0
            self._target_scroll = self._clamp_scroll(self._target_scroll - steps * self._row_h * 3)
            self._start_scroll_animation()
        return "break"

    # ================================================================ 滚动
    def _body_height(self) -> int:
        try:
            return max(0, int(self._canvas.winfo_height()) - self._header_h)
        except tk.TclError:
            return 0

    def _max_scroll(self) -> float:
        return max(0.0, self._content_h - self._body_height())

    def _clamp_scroll(self, value) -> float:
        return max(0.0, min(float(value), self._max_scroll()))

    def _start_scroll_animation(self) -> None:
        if self._anim_job is None:
            self._anim_job = self.after(16, self._animate_scroll)

    def _animate_scroll(self) -> None:
        self._anim_job = None
        try:
            remaining = self._target_scroll - self._scroll
            if abs(remaining) <= 1.0:
                self._scroll = self._target_scroll
                self._redraw()
                return
            self._scroll += remaining * 0.45
            self._redraw()
            self._anim_job = self.after(16, self._animate_scroll)
        except tk.TclError:
            self._anim_job = None

    def _begin_scrollbar_drag(self, y: int) -> None:
        thumb = self._thumb_box
        if thumb is None:
            return
        x0, y0, x1, y1 = thumb
        if y0 <= y <= y1:
            self._dragging_sbar = True
            self._drag_offset = y - y0
            self._drag_scroll = self._scroll
            self._canvas.configure(cursor="sb_v_double_arrow")
        else:
            # 点空白轨道：翻页
            direction = -1 if y < y0 else 1
            self._target_scroll = self._clamp_scroll(self._target_scroll + direction * self._body_height() * 0.9)
            self._start_scroll_animation()

    def _update_scrollbar_drag(self, y: int) -> None:
        if self._track_box is None or self._thumb_box is None:
            return
        track_top = self._track_box[1]
        track_height = self._track_box[3] - self._track_box[1]
        thumb_height = self._thumb_box[3] - self._thumb_box[1]
        travel = max(1, track_height - thumb_height)
        max_scroll = self._max_scroll()
        target_y = y - self._drag_offset - track_top
        ratio = min(1.0, max(0.0, target_y / travel))
        self._scroll = ratio * max_scroll
        self._target_scroll = self._scroll
        self._redraw()

    # ================================================================ 选择
    def _apply_click_selection(self, index: int, state: int) -> None:
        row = self._rows[index]
        key = row["key"]
        control = bool(state & _STATE_CONTROL)
        shift = bool(state & _STATE_SHIFT)
        if shift and self._anchor_key in self._row_index:
            self._select_range(self._anchor_key, key)
        elif control:
            if key in self._selected:
                self._selected.discard(key)
            else:
                self._selected.add(key)
            self._anchor_key = key
        else:
            self._selected = {key}
            self._anchor_key = key
        self._focus_key = key
        self._notify_select()
        self._redraw()

    def _select_range(self, anchor_key: str, key: str) -> None:
        anchor_index = self._row_index.get(anchor_key)
        target_index = self._row_index.get(key)
        if anchor_index is None or target_index is None:
            self._selected = {key}
            return
        low, high = sorted((anchor_index, target_index))
        self._selected = {self._rows[index]["key"] for index in range(low, high + 1)}

    def _notify_select(self) -> None:
        if self._on_select is None:
            return
        try:
            self._on_select(self.selected_keys())
        except Exception:
            _log.exception("CanvasTable.on_select 回调异常")

    def _notify_action(self, key: str) -> None:
        if self._on_action is None:
            return
        try:
            self._on_action(key)
        except Exception:
            _log.exception("CanvasTable.on_action 回调异常")

    def _notify_activate(self, key: str) -> None:
        if self._on_activate is None:
            return
        try:
            self._on_activate(key)
        except Exception:
            _log.exception("CanvasTable.on_activate 回调异常")

    def _emit_action(self, key: str) -> None:
        if self._selected != {key}:
            self._selected = {key}
            self._anchor_key = key
            self._focus_key = key
            self._notify_select()
        self._redraw()
        self._notify_action(key)

    def _emit_activate(self, key: str) -> None:
        self._notify_activate(key)

    # ================================================================ 键盘
    def _focus_index(self) -> int | None:
        if self._focus_key in self._row_index:
            return self._row_index[self._focus_key]
        if self._anchor_key in self._row_index:
            return self._row_index[self._anchor_key]
        return None

    def _set_focus_index(self, index: int, extend: bool = False) -> None:
        if not self._rows:
            return
        index = max(0, min(len(self._rows) - 1, index))
        row = self._rows[index]
        key = row["key"]
        if extend and self._anchor_key in self._row_index:
            self._select_range(self._anchor_key, key)
        else:
            self._selected = {key}
            self._anchor_key = key
        self._focus_key = key
        self._ensure_visible(index)
        self._notify_select()
        self._redraw()

    def _ensure_visible(self, index: int) -> None:
        body_height = self._body_height()
        if body_height <= 0:
            return
        row_top = index * self._row_h
        row_bottom = row_top + self._row_h
        if row_top < self._scroll:
            self._scroll = row_top
        elif row_bottom > self._scroll + body_height:
            self._scroll = row_bottom - body_height
        self._scroll = self._clamp_scroll(self._scroll)
        self._target_scroll = self._scroll

    def _key_move(self, delta: int, event=None) -> None:
        if not self._rows:
            return
        current = self._focus_index()
        if current is None:
            self._set_focus_index(0)
            return
        extend = bool(event is not None and int(event.state) & _STATE_SHIFT)
        self._set_focus_index(current + delta, extend=extend)

    def _key_page(self, direction: int) -> None:
        if not self._rows:
            return
        current = self._focus_index()
        if current is None:
            self._set_focus_index(0)
            return
        page = max(1, self._body_height() // self._row_h - 1)
        self._set_focus_index(current + direction * page)

    def _key_edge(self, which: int) -> None:
        if not self._rows:
            return
        self._set_focus_index(0 if which == 0 else len(self._rows) - 1)

    def _key_activate(self) -> None:
        index = self._focus_index()
        if index is None or index >= len(self._rows):
            return
        row = self._rows[index]
        if not row["disabled"]:
            self._emit_activate(row["key"])

    def _key_select_all(self) -> None:
        if not self._rows:
            return
        self._selected = {row["key"] for row in self._rows}
        self._notify_select()
        self._redraw()

    def _toggle_sort(self, key: str) -> None:
        if key == self._sort_key:
            self._sort_desc = not self._sort_desc
        else:
            self._sort_key = key
            self._sort_desc = False
        self._redraw()
        if self._on_sort is not None:
            try:
                self._on_sort(key, self._sort_desc)
            except Exception:
                _log.exception("CanvasTable.on_sort 回调异常")

    # ================================================================ 提示气泡
    def _update_tooltip(self, index, event) -> None:
        row = self._rows[index] if index is not None else None
        text = row.get("tooltip") if row else None
        if not text:
            self._cancel_tooltip()
            self._tooltip.hide()
            return
        if self._tooltip_row_key == row["key"] and self._tooltip_job is not None:
            return
        self._cancel_tooltip()
        self._tooltip_row_key = row["key"]
        x_root, y_root = int(event.x_root), int(event.y_root)

        def show():
            self._tooltip_job = None
            self._tooltip.show(str(text), x_root + theme.scale(12), y_root + theme.scale(16), delay=0)

        try:
            self._tooltip_job = self.after(600, show)
        except Exception:
            self._tooltip_job = None

    def _cancel_tooltip(self) -> None:
        if self._tooltip_job is not None:
            try:
                self.after_cancel(self._tooltip_job)
            except Exception:
                pass
            self._tooltip_job = None
        self._tooltip_row_key = None
