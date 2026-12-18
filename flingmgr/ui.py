"""主窗口：我的游戏 / 所有游戏（含未安装） / 修改器库 / 设置。

界面观感：壁纸 + 磨砂半透明面板 + 自绘半透明列表（见 flingmgr/background.py、canvastable.py）。
所有耗时操作都在后台线程跑，结果通过队列回到 Tk 主线程，窗口不会卡死。
"""

from __future__ import annotations

import logging
import os
import queue
import sys
import threading
import time
import traceback
import webbrowser
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

import tkinter as tk

from . import __version__, paths, theme
from .app import ACTION_META, STATE_META, App
from .background import Wallpaper
from .canvastable import CanvasTable
from .icons import get_icon
from .localization import Localizer
from .models import (
    PLATFORM_LABELS,
    PLATFORM_ORDER,
    SOURCE_LABELS,
    SOURCE_ORDER,
    Game,
    TrainerEntry,
    TrainerStatus,
    parse_version,
    platform_label,
    source_label,
)
from .widgets import Card, Chip, PillButton, SearchBox, StatusText, TabBar, Tooltip, setup_ttk_styles

log = logging.getLogger(__name__)

PAGE_GAMES = "games"
PAGE_LIBRARY = "library"
PAGE_CATALOG = "catalog"
PAGE_SETTINGS = "settings"

TAB_LABELS = ["我的游戏", "所有游戏（含未安装）", "修改器库", "设置"]


def _fmt_size(num: int) -> str:
    try:
        value = float(num or 0)
    except (TypeError, ValueError):
        return ""
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return ""


def _fmt_time(stamp: str) -> str:
    text = str(stamp or "").strip()
    if len(text) >= 16:
        return text[:16]
    return text


class MainWindow:
    def __init__(self, app: App, argv: list[str] | None = None):
        self.app = app
        self.argv = argv or []
        cfg = app.config
        self._closing = False
        self._sync_running = False
        self._pad = theme.scale(22)
        self._queue: queue.Queue = queue.Queue()
        self._busy = 0
        self._last_progress = 0.0
        self._bg_debounce = None
        self._bg_image = None
        self._wallpaper_thumb = None
        self._page = PAGE_GAMES
        self._sort: dict[str, tuple[str | None, bool]] = {
            PAGE_GAMES: ("game", False),
            PAGE_LIBRARY: ("game", False),
            PAGE_CATALOG: ("title", False),
        }
        self._row_index: dict[str, TrainerStatus] = {}
        self._catalog_index: dict[str, TrainerEntry] = {}
        self._settings_widgets: dict[str, tk.Widget] = {}
        self._platform_var = None
        self._source_var = None
        self._search_vars: dict[str, tk.StringVar] = {}
        self._checkbox_vars: dict[str, tk.BooleanVar] = {}

        self.wallpaper = Wallpaper(self._wallpaper_path())
        # 统一的不透明面板色。Card 的最终观感 = 磨砂底(混白42%) 再叠一层白(alpha132)，
        # 平底色必须取同一个「合成后颜色」，否则卡片里会出现灰色色块。
        frosted = theme.mix(self.wallpaper.tint(scrim=self._scrim()), "#ffffff", 0.42)
        self.panel_bg = theme.mix(frosted, "#ffffff", 132 / 255)
        # 页面底色比卡片略深一点，卡片才有“浮起来”的层次感
        self.page_bg = theme.mix(self.panel_bg, theme.ROW_LINE, 0.20)

        self.root = tk.Tk()
        self.root.title(f"风灵月影游戏管理器 v{__version__}")
        self._init_dpi_scale()
        self.root.minsize(theme.scale(980), theme.scale(620))
        self._restore_geometry()
        self.root.configure(bg=self.panel_bg)
        self._apply_icon()
        setup_ttk_styles(self.root, self.wallpaper, int(cfg.get("background_scrim") or 35))

        self.bg_label = tk.Label(self.root, bd=0, highlightthickness=0)
        self.bg_label.place(x=0, y=0, relwidth=1, relheight=1)
        self.bg_label.lower()

        self._build_menu()
        self._build_root_layout()
        self.root.bind("<F5>", lambda e: self.on_scan())
        self.root.bind("<Configure>", self._on_root_configure)
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)
        self.root.after(30, self._render_background)
        self.root.after(80, self._poll_queue)
        self.root.after(250, self._initial_load)

    # =================================================================
    # 基础布局
    # =================================================================
    def _init_dpi_scale(self) -> None:
        """高 DPI 自适应。

        Tk 的字体是按 point 计的，会随系统 DPI 自动放大；但控件的像素尺寸不会。
        所以这里把 Tk scaling 固定成 96 DPI（1 point = 96/72 像素），再用 DPI 系数
        统一放大 theme.scale()（宽度/间距/字号都走它），文字与布局才不会错位。
        """
        try:
            dpi = float(self.root.winfo_fpixels("1i")) / 96.0
        except Exception:
            dpi = 1.0
        try:
            self.root.tk.call("tk", "scaling", 96.0 / 72.0)
        except Exception:
            pass
        base = float(self.app.config.get("font_scale") or 1.0)
        self.ui_scale = max(1.0, round(dpi * 4) / 4.0) * max(0.8, base)
        theme.set_scale(self.ui_scale)
        self._init_fonts()
        log.info("显示缩放：DPI 系数 %.2f，界面缩放 %.2f", dpi, self.ui_scale)

    def _init_fonts(self) -> None:
        """让 Tk 的“默认字体”（下拉框、菜单、ttk 控件）也跟上界面缩放。

        不这么做的话：自定义控件用了缩放后的字号，而 ttk.Combobox / 菜单栏用的是
        系统默认的 9pt，看起来会明显偏小（用户反馈过「全部平台」那格字太小）。
        """
        import tkinter.font as tkfont

        size = theme.scale(10)
        for name in (
            "TkDefaultFont",
            "TkTextFont",
            "TkMenuFont",
            "TkHeadingFont",
            "TkTooltipFont",
            "TkIconFont",
            "TkCaptionFont",
            "TkSmallCaptionFont",
            "TkFixedFont",
        ):
            try:
                tkfont.nametofont(name).configure(family=theme.FONT_FAMILY, size=size)
            except Exception:
                pass
        for pattern, value in (
            ("*TCombobox*Listbox.font", theme.font(10)),
            ("*TCombobox*Listbox.background", "#ffffff"),
            ("*TCombobox*Listbox.foreground", theme.TEXT),
            ("*Menu.font", theme.font(10)),
        ):
            try:
                self.root.option_add(pattern, value)
            except Exception:
                pass

    def _restore_geometry(self) -> None:
        geometry = str(self.app.config.get("window_geometry") or "").strip()
        screen_w = max(800, int(self.root.winfo_screenwidth()))
        screen_h = max(600, int(self.root.winfo_screenheight()))
        if geometry:
            try:
                self.root.geometry(geometry)
                return
            except tk.TclError:
                pass
        width = min(theme.scale(1180), int(screen_w * 0.94))
        height = min(theme.scale(740), int(screen_h * 0.92))
        x = max(0, (screen_w - width) // 2)
        y = max(0, (screen_h - height) // 2 - theme.scale(20))
        self.root.geometry(f"{width}x{height}+{x}+{y}")

    def _apply_icon(self) -> None:
        for path in paths.icon_paths():
            try:
                if path.suffix.lower() == ".ico":
                    self.root.iconbitmap(default=str(path))
                else:
                    self._icon_photo = tk.PhotoImage(file=str(path))
                    self.root.iconphoto(True, self._icon_photo)
            except Exception:
                continue

    def _load_logo(self):
        """顶部标题左侧的 App 图标（PNG 缩放到界面缩放后的尺寸）。"""
        try:
            from PIL import Image, ImageTk

            for path in paths.icon_paths():
                if path.suffix.lower() == ".png" and path.exists():
                    size = theme.scale(46)
                    image = Image.open(path).convert("RGBA")
                    image.thumbnail((size, size), Image.LANCZOS)
                    return ImageTk.PhotoImage(image)
        except Exception:
            log.debug("加载 logo 失败", exc_info=True)
        return None

    def _wallpaper_path(self) -> Path:
        custom = str(self.app.config.get("background_image") or "").strip()
        if custom:
            path = Path(custom)
            if path.exists():
                return path
        return paths.background_image_path()

    def _scrim(self) -> int:
        try:
            return max(0, min(95, int(self.app.config.get("background_scrim") or 35)))
        except (TypeError, ValueError):
            return 35

    def _on_root_configure(self, event=None) -> None:
        if event is not None and event.widget is not self.root:
            return
        if self._bg_debounce is not None:
            try:
                self.root.after_cancel(self._bg_debounce)
            except tk.TclError:
                pass
        self._bg_debounce = self.root.after(220, self._render_background)

    def _render_background(self) -> None:
        self._bg_debounce = None
        if self._closing:
            return
        width = max(200, self.root.winfo_width())
        height = max(200, self.root.winfo_height())
        try:
            image = self.wallpaper.panel((width, height), scrim=min(70, self._scrim() + 10))
            from PIL import ImageTk

            self._bg_image = ImageTk.PhotoImage(image)
            self.bg_label.configure(image=self._bg_image)
            self.bg_label.lower()
        except Exception as exc:
            log.warning("壁纸渲染失败：%s", exc)
            self.bg_label.configure(bg=self.panel_bg)

    def _build_menu(self) -> None:
        menubar = tk.Menu(self.root)

        file_menu = tk.Menu(menubar, tearoff=0)
        file_menu.add_command(label="重新扫描本机游戏\tF5", command=self.on_scan)
        file_menu.add_command(label="扫描库内全部游戏", command=self.on_scan_library)
        file_menu.add_separator()
        file_menu.add_command(label="打开数据目录", command=self.app.open_data_dir)
        file_menu.add_command(label="退出", command=self.on_close)
        menubar.add_cascade(label="文件", menu=file_menu)

        tool_menu = tk.Menu(menubar, tearoff=0)
        tool_menu.add_command(label="立即同步（新游戏 + 站点目录 + 已装修改器更新）", command=self.on_sync_now)
        tool_menu.add_separator()
        tool_menu.add_command(label="检查更新（已下载的修改器）", command=self.on_check_updates)
        tool_menu.add_command(label="下载/更新所有可匹配的修改器", command=self.on_update_all)
        tool_menu.add_separator()
        tool_menu.add_command(label="重新载入修改器目录", command=lambda: self.on_load_catalog(refresh=True))
        tool_menu.add_command(label="清理页面缓存", command=self.on_clear_cache)
        tool_menu.add_command(label="打开日志", command=self.app.open_log)
        menubar.add_cascade(label="工具", menu=tool_menu)

        look_menu = tk.Menu(menubar, tearoff=0)
        look_menu.add_command(label="更换壁纸…", command=self.on_change_wallpaper)
        look_menu.add_command(label="恢复默认壁纸", command=self.on_reset_wallpaper)
        look_menu.add_separator()
        scrim_menu = tk.Menu(look_menu, tearoff=0)
        for value in (20, 35, 50, 65, 80):
            scrim_menu.add_radiobutton(
                label=f"{value}%",
                value=value,
                variable=tk.IntVar(value=self._scrim()),
                command=lambda v=value: self.on_scrim(v),
            )
        look_menu.add_cascade(label="磨砂不透明度", menu=scrim_menu)
        menubar.add_cascade(label="外观", menu=look_menu)

        help_menu = tk.Menu(menubar, tearoff=0)
        help_menu.add_command(label="检查软件更新…", command=self.on_check_app_update)
        help_menu.add_command(label="打开 GitHub 项目主页", command=self.on_open_repo)
        help_menu.add_separator()
        help_menu.add_command(label="使用说明", command=self.on_open_help)
        help_menu.add_command(label="关于", command=self.on_about)
        menubar.add_cascade(label="帮助", menu=help_menu)
        self.root.configure(menu=menubar)

    def _build_root_layout(self) -> None:
        # v2.1：整体左右留白加大（22），并且每个面板内部再留一圈内边距，
        # 让右侧的胶囊/按钮、左侧的 logo/图标都不再贴着面板边缘。
        pad = theme.scale(22)
        self._pad = pad
        inner = theme.scale(10)

        self.header = tk.Frame(self.root, bg=self.panel_bg)
        self.header.pack(fill="x", padx=pad, pady=(theme.scale(12), theme.scale(6)))
        self._header_inner = tk.Frame(self.header, bg=self.panel_bg)
        self._header_inner.pack(fill="x", padx=inner, pady=theme.scale(8))

        self._logo_photo = self._load_logo()
        if self._logo_photo is not None:
            tk.Label(self._header_inner, image=self._logo_photo, bg=self.panel_bg, bd=0).pack(
                side="left", padx=(theme.scale(4), theme.scale(12))
            )
        title_box = tk.Frame(self._header_inner, bg=self.panel_bg)
        title_box.pack(side="left", fill="x", expand=True)
        self.title_label = tk.Label(
            title_box,
            text="风灵月影游戏管理器",
            font=theme.font(19, "bold"),
            fg=theme.TEXT,
            bg=self.panel_bg,
            anchor="w",
        )
        self.title_label.pack(anchor="w")
        self.subtitle_label = tk.Label(
            title_box,
            text="自动扫描 Steam / Epic / GOG 游戏 · 风灵月影 & 小幸 双修改器来源 · 一键下载并启动",
            font=theme.font(10),
            fg=theme.TEXT_MUTED,
            bg=self.panel_bg,
            anchor="w",
        )
        self.subtitle_label.pack(anchor="w", pady=(theme.scale(3), 0))

        right_box = tk.Frame(self._header_inner, bg=self.panel_bg)
        right_box.pack(side="right", padx=(theme.scale(10), theme.scale(6)))
        self._chip_box = right_box
        self.version_chip = Chip(right_box, f"v{__version__}", color=theme.ACCENT)
        self.version_chip.pack(side="right", padx=(theme.scale(10), 0))
        self.source_chip = Chip(right_box, self._source_summary(), color=theme.OK)
        self.source_chip.pack(side="right")

        self.tabbar = TabBar(
            self.root,
            TAB_LABELS,
            self.on_tab_change,
            wallpaper=self.wallpaper,
            scrim=self._scrim(),
            font_size=11,
        )
        self.tabbar.pack(fill="x", padx=pad, pady=(0, theme.scale(8)))

        self.body = tk.Frame(self.root, bg=self.panel_bg)
        self.body.pack(fill="both", expand=True, padx=pad, pady=0)

        self.pages: dict[str, tk.Frame] = {}
        self.pages[PAGE_GAMES] = self._build_games_page()
        self.pages[PAGE_LIBRARY] = self._build_library_page()
        self.pages[PAGE_CATALOG] = self._build_catalog_page()
        self.pages[PAGE_SETTINGS] = self._build_settings_page()

        self.bottom = tk.Frame(self.root, bg=self.panel_bg)
        self.bottom.pack(fill="x", padx=pad, pady=(theme.scale(6), theme.scale(14)))
        self._build_bottom_bar()

        self.show_page(PAGE_GAMES)

    def _source_summary(self) -> str:
        labels = [source_label(s) for s in self.app.enabled_sources()]
        return " + ".join(labels) if labels else "无来源"

    # =================================================================
    # 页面 1/2：我的游戏、所有游戏
    # =================================================================
    def _status_columns(self, with_installed: bool) -> list[dict]:
        # 注意：CanvasTable 把行图标画在**第一列**的 gutter 里，
        # 所以第一列放「状态」（图标 + 文字），「操作」胶囊放第二列才有足够宽度。
        columns = [
            {"key": "status", "title": "状态", "width": 136, "min_width": 128, "priority": 9, "sortable": True, "anchor": "w"},
            {"key": "action", "title": "操作", "width": 112, "min_width": 104, "priority": 9, "sortable": False, "anchor": "center"},
            {"key": "game", "title": "游戏（中文名 / 原名）", "width": 330, "min_width": 230, "stretch": True, "priority": 0, "sortable": True, "anchor": "w"},
            {"key": "platform", "title": "平台", "width": 84, "min_width": 62, "sortable": True, "anchor": "center"},
        ]
        if with_installed:
            columns.append({"key": "installed", "title": "安装", "width": 84, "min_width": 72, "sortable": True, "anchor": "center"})
        columns.extend(
            [
                {"key": "source", "title": "来源", "width": 96, "min_width": 78, "sortable": True, "anchor": "center"},
                {"key": "trainer", "title": "修改器", "width": 250, "min_width": 150, "stretch": True, "priority": 0, "sortable": True, "anchor": "w"},
                {"key": "version", "title": "版本", "width": 116, "min_width": 96, "sortable": True, "anchor": "center"},
            ]
        )
        return columns

    def _build_status_page(self, page_key: str, with_installed: bool) -> tk.Frame:
        page = tk.Frame(self.body, bg=self.page_bg)
        toolbar = tk.Frame(page, bg=self.panel_bg)
        toolbar.pack(fill="x", pady=(0, theme.scale(6)))
        toolbar_inner = tk.Frame(toolbar, bg=self.panel_bg)
        toolbar_inner.pack(fill="x", padx=theme.scale(12), pady=theme.scale(6))

        self._search_vars[page_key] = tk.StringVar()
        search = SearchBox(toolbar_inner, self._on_filter_changed, width=300, placeholder="搜索游戏 / 修改器…")
        search.pack(side="left")
        self._settings_widgets[f"search_{page_key}"] = search

        platform = ttk.Combobox(
            toolbar_inner,
            values=["全部平台", "Steam", "Epic", "GOG", "自定义"],
            state="readonly",
            width=11,
            font=theme.font(10),
        )
        platform.set("全部平台")
        platform.pack(side="left", padx=(theme.scale(10), theme.scale(10)))
        self._settings_widgets[f"platform_{page_key}"] = platform

        scan_btn = PillButton(toolbar_inner, "扫描本机游戏", command=self.on_scan, kind="primary", font_size=10)
        scan_btn.pack(side="right")
        self._settings_widgets[f"scan_{page_key}"] = scan_btn
        if with_installed:
            lib_btn = PillButton(toolbar_inner, "扫描库内游戏", command=self.on_scan_library, font_size=10)
            lib_btn.pack(side="right", padx=(0, theme.scale(8)))
            self._settings_widgets[f"lib_{page_key}"] = lib_btn
        refresh_btn = PillButton(toolbar_inner, "检查更新", command=self.on_check_updates, font_size=10)
        refresh_btn.pack(side="right", padx=(0, theme.scale(8)))
        self._settings_widgets[f"check_{page_key}"] = refresh_btn

        # 第二行：过滤条件（单独一行，窗口窄的时候也不会和按钮打架）
        filters = tk.Frame(page, bg=self.panel_bg)
        filters.pack(fill="x", pady=(0, theme.scale(6)))
        filters_inner = tk.Frame(filters, bg=self.panel_bg)
        filters_inner.pack(fill="x", padx=theme.scale(12), pady=theme.scale(4))
        only_with = tk.BooleanVar(value=bool(self.app.config.get("only_with_trainer")))
        self._checkbox_vars[f"{page_key}_only_with"] = only_with
        self._make_check(filters_inner, "只看有修改器的", only_with).pack(side="left", padx=(0, theme.scale(14)))
        if with_installed:
            hide_installed = tk.BooleanVar(value=False)
            self._checkbox_vars[f"{page_key}_hide_installed"] = hide_installed
            self._make_check(filters_inner, "隐藏已安装", hide_installed).pack(side="left", padx=(0, theme.scale(14)))
        updatable = tk.BooleanVar(value=False)
        self._checkbox_vars[f"{page_key}_updatable"] = updatable
        self._make_check(filters_inner, "仅显示可更新", updatable).pack(side="left", padx=(0, theme.scale(14)))

        table = CanvasTable(
            page,
            self._status_columns(with_installed),
            wallpaper=self.wallpaper,
            scrim=self._scrim(),
            on_sort=lambda key, desc: self.on_sort(page_key, key, desc),
            on_activate=lambda key: self.on_details(),
            on_action=lambda key: self.on_action(page_key, key),
            on_select=lambda keys: self._refresh_bottom_state(),
            empty_text="还没有扫描到游戏，点右上角「扫描本机游戏」试试",
        )
        table.pack(fill="both", expand=True)
        self._settings_widgets[f"table_{page_key}"] = table

        if with_installed:
            self.gog_hint = tk.Label(
                page,
                text="💡 装一个 GOG Galaxy 并登录一次，就能列出你在 Steam / Epic / Xbox 上拥有但没安装的游戏（点击查看步骤）",
                font=theme.font(9),
                fg=theme.INFO,
                bg=self.page_bg,
                anchor="w",
                cursor="hand2",
            )
            self.gog_hint.pack(fill="x", pady=(theme.scale(6), 0))
            self.gog_hint.bind("<Button-1>", lambda e: self.on_gog_help())
        return page

    def _build_games_page(self) -> tk.Frame:
        return self._build_status_page(PAGE_GAMES, with_installed=False)

    def _build_library_page(self) -> tk.Frame:
        return self._build_status_page(PAGE_LIBRARY, with_installed=True)

    # =================================================================
    # 页面 3：修改器库
    # =================================================================
    def _build_catalog_page(self) -> tk.Frame:
        page = tk.Frame(self.body, bg=self.page_bg)
        toolbar = tk.Frame(page, bg=self.panel_bg)
        toolbar.pack(fill="x", pady=(0, theme.scale(8)))
        toolbar_inner = tk.Frame(toolbar, bg=self.panel_bg)
        toolbar_inner.pack(fill="x", padx=theme.scale(12), pady=theme.scale(6))

        self._search_vars[PAGE_CATALOG] = tk.StringVar()
        search = SearchBox(toolbar_inner, self._on_filter_changed, width=320, placeholder="搜索修改器（中英文都行）…")
        search.pack(side="left")
        self._settings_widgets["search_catalog"] = search

        source = ttk.Combobox(toolbar_inner, values=["全部来源", "风灵月影", "小幸"], state="readonly", width=10)
        source.set("全部来源")
        source.pack(side="left", padx=(theme.scale(10), theme.scale(10)))
        self._settings_widgets["source_catalog"] = source

        only_downloaded = tk.BooleanVar(value=False)
        self._checkbox_vars["catalog_downloaded"] = only_downloaded
        self._make_check(toolbar_inner, "只看已下载", only_downloaded).pack(side="left")

        reload_btn = PillButton(toolbar_inner, "重新载入目录", command=lambda: self.on_load_catalog(refresh=True), font_size=10)
        reload_btn.pack(side="right")
        self._settings_widgets["reload_catalog"] = reload_btn

        columns = [
            {"key": "status", "title": "状态", "width": 112, "min_width": 100, "priority": 9, "sortable": True, "anchor": "w"},
            {"key": "action", "title": "操作", "width": 104, "min_width": 96, "priority": 9, "sortable": False, "anchor": "center"},
            {"key": "title", "title": "修改器", "width": 430, "min_width": 230, "stretch": True, "sortable": True, "anchor": "w"},
            {"key": "source", "title": "来源", "width": theme.scale(96), "sortable": True, "anchor": "center"},
            {"key": "version", "title": "版本", "width": theme.scale(92), "sortable": True, "anchor": "center"},
            {"key": "date", "title": "最后更新", "width": 104, "min_width": 84, "sortable": True, "anchor": "center"},
        ]
        table = CanvasTable(
            page,
            columns,
            wallpaper=self.wallpaper,
            scrim=self._scrim(),
            on_sort=lambda key, desc: self.on_sort(PAGE_CATALOG, key, desc),
            on_activate=lambda key: self.on_catalog_details(key),
            on_action=lambda key: self.on_action(PAGE_CATALOG, key),
            on_select=lambda keys: self._refresh_bottom_state(),
            empty_text="正在载入修改器目录…",
        )
        table.pack(fill="both", expand=True)
        self._settings_widgets["table_catalog"] = table
        return page

    # =================================================================
    # 页面 4：设置
    # =================================================================
    def _build_settings_page(self) -> tk.Frame:
        page = tk.Frame(self.body, bg=self.page_bg)
        canvas = tk.Canvas(page, highlightthickness=0, bd=0, bg=self.page_bg)
        scrollbar = ttk.Scrollbar(page, orient="vertical", command=canvas.yview)
        holder = tk.Frame(canvas, bg=self.page_bg)
        holder.bind("<Configure>", lambda e: canvas.configure(scrollregion=canvas.bbox("all")))
        window_id = canvas.create_window((0, 0), window=holder, anchor="nw")
        canvas.bind("<Configure>", lambda e: canvas.itemconfigure(window_id, width=e.width))
        canvas.configure(yscrollcommand=scrollbar.set)
        canvas.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")
        canvas.bind("<Enter>", lambda e: self._bind_wheel(canvas))
        canvas.bind("<Leave>", lambda e: self._unbind_wheel(canvas))

        self._settings_widgets["settings_holder"] = holder
        cfg = self.app.config

        # --- 扫描平台 ---
        card_scan = Card(holder, title="扫描平台", wallpaper=self.wallpaper, scrim=self._scrim())
        card_scan.pack(fill="x", pady=(0, theme.scale(10)))
        self._settings_widgets["card_scan"] = card_scan
        self._settings_widgets["scan_steam"] = tk.BooleanVar(value=bool(cfg.get("scan_steam")))
        self._settings_widgets["scan_epic"] = tk.BooleanVar(value=bool(cfg.get("scan_epic")))
        self._settings_widgets["scan_gog"] = tk.BooleanVar(value=bool(cfg.get("scan_gog")))
        for key, label in (("scan_steam", "Steam"), ("scan_epic", "Epic Games"), ("scan_gog", "GOG")):
            self._make_check(card_scan.body, label, self._settings_widgets[key]).pack(side="left", padx=(0, theme.scale(18)))
        tk.Label(
            card_scan.body,
            text="（2.0 起只支持 Steam / Epic / GOG 三个平台）",
            font=theme.font(9),
            fg=theme.TEXT_FAINT,
            bg=self.panel_bg,
        ).pack(side="left")

        # --- 修改器来源 ---
        card_source = Card(holder, title="修改器来源", wallpaper=self.wallpaper, scrim=self._scrim())
        card_source.pack(fill="x", pady=(0, theme.scale(10)))
        self._settings_widgets["card_source"] = card_source
        self._settings_widgets["src_fling"] = tk.BooleanVar(value=bool(cfg.source_enabled("fling")))
        self._settings_widgets["src_xiaoxing"] = tk.BooleanVar(value=bool(cfg.source_enabled("xiaoxing")))
        self._make_check(card_source.body, "风灵月影 FLiNG（flingtrainer.com）", self._settings_widgets["src_fling"]).pack(
            side="left", padx=(0, theme.scale(18))
        )
        self._make_check(card_source.body, "小幸修改器（xiaoxingjie.com）", self._settings_widgets["src_xiaoxing"]).pack(side="left")

        # --- 修改器目录 ---
        card_dir = Card(holder, title="修改器保存目录", wallpaper=self.wallpaper, scrim=self._scrim())
        card_dir.pack(fill="x", pady=(0, theme.scale(10)))
        self._settings_widgets["card_dir"] = card_dir
        self._settings_widgets["trainer_dir"] = tk.StringVar(value=str(cfg.get("trainer_dir") or ""))
        entry = ttk.Entry(card_dir.body, textvariable=self._settings_widgets["trainer_dir"], font=theme.font(10))
        entry.pack(side="left", fill="x", expand=True)
        PillButton(card_dir.body, "浏览…", command=self.on_pick_trainer_dir, font_size=9).pack(side="left", padx=theme.scale(6))
        PillButton(card_dir.body, "打开", command=self.app.open_data_dir, font_size=9).pack(side="left")
        tk.Label(
            card_dir.body,
            text=f"当前数据目录：{paths.data_dir()}",
            font=theme.font(9),
            fg=theme.TEXT_FAINT,
            bg=self.panel_bg,
        ).pack(side="left", padx=(theme.scale(10), 0))

        # --- 自定义游戏目录 ---
        card_manual = Card(holder, title="自定义游戏目录（绿色版 / 学习版）", wallpaper=self.wallpaper, scrim=self._scrim())
        card_manual.pack(fill="x", pady=(0, theme.scale(10)))
        self._settings_widgets["card_manual"] = card_manual
        self._settings_widgets["manual_dirs"] = tk.Listbox(
            card_manual.body,
            height=3,
            font=theme.font(9),
            activestyle="none",
            bd=0,
            highlightthickness=1,
            highlightbackground=theme.ROW_LINE,
        )
        self._settings_widgets["manual_dirs"].pack(fill="x")
        for item in cfg.get("manual_game_dirs") or []:
            self._settings_widgets["manual_dirs"].insert("end", item)
        row = tk.Frame(card_manual.body, bg=self.panel_bg)
        row.pack(fill="x", pady=(theme.scale(6), 0))
        PillButton(row, "添加目录…", command=self.on_add_manual_dir, font_size=9).pack(side="left")
        PillButton(row, "删除选中", command=self.on_remove_manual_dir, font_size=9).pack(side="left", padx=theme.scale(6))

        # --- 界面外观 ---
        card_look = Card(holder, title="界面外观", wallpaper=self.wallpaper, scrim=self._scrim())
        card_look.pack(fill="x", pady=(0, theme.scale(10)))
        self._settings_widgets["card_look"] = card_look
        self._settings_widgets["scrim"] = tk.IntVar(value=self._scrim())
        tk.Label(card_look.body, text="磨砂不透明度", font=theme.font(10), bg=self.panel_bg, fg=theme.TEXT).pack(side="left")
        ttk.Scale(
            card_look.body, from_=0, to=90, variable=self._settings_widgets["scrim"], command=lambda v: None, length=theme.scale(180)
        ).pack(side="left", padx=theme.scale(8))
        PillButton(card_look.body, "更换壁纸…", command=self.on_change_wallpaper, font_size=9).pack(side="left", padx=(theme.scale(14), 0))
        PillButton(card_look.body, "恢复默认", command=self.on_reset_wallpaper, font_size=9).pack(side="left", padx=theme.scale(6))

        # --- 网络 ---
        card_net = Card(holder, title="网络（下载修改器用）", wallpaper=self.wallpaper, scrim=self._scrim())
        card_net.pack(fill="x", pady=(0, theme.scale(10)))
        self._settings_widgets["card_net"] = card_net
        net_row = tk.Frame(card_net.body, bg=self.panel_bg)
        net_row.pack(fill="x")
        self._settings_widgets["proxy"] = tk.StringVar(value=str(cfg.get("proxy") or ""))
        tk.Label(net_row, text="代理", font=theme.font(10), bg=self.panel_bg, fg=theme.TEXT).pack(side="left")
        ttk.Entry(net_row, textvariable=self._settings_widgets["proxy"], width=30, font=theme.font(10)).pack(side="left", padx=(theme.scale(6), theme.scale(14)))
        tk.Label(net_row, text="例：http://127.0.0.1:7890（留空=直连）", font=theme.font(9), fg=theme.TEXT_FAINT, bg=self.panel_bg).pack(side="left")

        # --- 启动同步 / 软件更新 / 其他 ---
        card_misc = Card(holder, title="启动同步与软件更新", wallpaper=self.wallpaper, scrim=self._scrim())
        card_misc.pack(fill="x", pady=(0, theme.scale(10)))
        self._settings_widgets["card_misc"] = card_misc
        self._settings_widgets["startup_sync"] = tk.BooleanVar(value=bool(cfg.get("startup_sync", True)))
        self._settings_widgets["check_app_update_on_start"] = tk.BooleanVar(
            value=bool(cfg.get("check_app_update_on_start", True))
        )
        misc_row1 = tk.Frame(card_misc.body, bg=self.panel_bg)
        misc_row1.pack(fill="x", pady=(0, theme.scale(6)))
        self._make_check(
            misc_row1,
            "启动时自动同步：扫描新游戏 + 同步风灵月影/小幸目录 + 检查已装修改器更新",
            self._settings_widgets["startup_sync"],
        ).pack(side="left", padx=(0, theme.scale(18)))
        misc_row2 = tk.Frame(card_misc.body, bg=self.panel_bg)
        misc_row2.pack(fill="x")
        self._make_check(
            misc_row2,
            "启动时检查软件更新（GitHub）",
            self._settings_widgets["check_app_update_on_start"],
        ).pack(side="left", padx=(0, theme.scale(18)))
        self._settings_widgets["machine_translate"] = tk.BooleanVar(value=bool(cfg.get("machine_translate")))
        self._make_check(misc_row2, "缺失中文名时在线机器翻译（需要联网）", self._settings_widgets["machine_translate"]).pack(
            side="left", padx=(0, theme.scale(18))
        )
        PillButton(misc_row2, "立即检查软件更新…", command=self.on_check_app_update, font_size=9).pack(side="right")
        PillButton(misc_row2, "打开 GitHub 项目", command=self.on_open_repo, font_size=9).pack(side="right", padx=theme.scale(6))

        # --- 数据 ---
        card_data = Card(holder, title="数据与日志", wallpaper=self.wallpaper, scrim=self._scrim())
        card_data.pack(fill="x", pady=(0, theme.scale(10)))
        self._settings_widgets["card_data"] = card_data
        PillButton(card_data.body, "打开数据目录", command=self.app.open_data_dir, font_size=9).pack(side="left")
        PillButton(card_data.body, "打开日志", command=self.app.open_log, font_size=9).pack(side="left", padx=theme.scale(6))
        PillButton(card_data.body, "清理页面缓存", command=self.on_clear_cache, font_size=9).pack(side="left")

        save_row = tk.Frame(holder, bg=self.panel_bg)
        save_row.pack(fill="x", pady=(theme.scale(4), theme.scale(20)))
        PillButton(save_row, "保存设置", command=self.on_save_settings, kind="primary", font_size=10).pack(side="left")
        PillButton(save_row, "恢复默认", command=self.on_reset_settings, font_size=10).pack(side="left", padx=theme.scale(8))
        self._settings_widgets["save_row"] = save_row
        return page

    def _bind_wheel(self, canvas) -> None:
        def on_wheel(event):
            canvas.yview_scroll(-1 * (event.delta // 120), "units")

        canvas.bind_all("<MouseWheel>", on_wheel)
        self._wheel_handler = on_wheel

    def _unbind_wheel(self, canvas) -> None:
        handler = getattr(self, "_wheel_handler", None)
        if handler:
            try:
                canvas.unbind_all("<MouseWheel>")
            except tk.TclError:
                pass

    def _make_check(self, parent, text: str, var) -> ttk.Checkbutton:
        return ttk.Checkbutton(parent, text=text, variable=var)

    # =================================================================
    # 底部操作栏
    # =================================================================
    def _build_bottom_bar(self) -> None:
        bar = tk.Frame(self.bottom, bg=self.panel_bg)
        bar.pack(fill="x")
        # 内层再留一圈边距：按钮/状态文字不贴面板边缘
        inner = tk.Frame(bar, bg=self.panel_bg)
        inner.pack(fill="x", padx=theme.scale(12), pady=theme.scale(6))
        self._bottom_inner = inner
        # 先把按钮 pack 到右边（pack 是先到先得），保证状态文字再长也不会把按钮挤掉
        self.btn_install = PillButton(inner, "一键下载 / 更新", command=self.on_install_selected, kind="primary", font_size=10)
        self.btn_launch = PillButton(inner, "启动修改器", command=lambda: self.on_launch_selected(False), font_size=10)
        self.btn_admin = PillButton(inner, "以管理员启动", command=lambda: self.on_launch_selected(True), font_size=10)
        self.btn_detail = PillButton(inner, "详情 / 版本", command=self.on_details, font_size=10)
        self.btn_folder = PillButton(inner, "打开目录", command=self.on_open_game_dir, font_size=10)
        self.btn_bind = PillButton(inner, "手动绑定", command=self.on_bind, font_size=10)
        self.btn_unbind = PillButton(inner, "解除绑定", command=self.on_unbind, font_size=10)
        for btn in (
            self.btn_install,
            self.btn_launch,
            self.btn_admin,
            self.btn_detail,
            self.btn_folder,
            self.btn_bind,
            self.btn_unbind,
        ):
            btn.pack(side="right", padx=(theme.scale(6), 0))

        self.progress = ttk.Progressbar(inner, mode="determinate", length=theme.scale(160))
        self.status_text = StatusText(inner, "", bg=self.panel_bg)
        try:
            self.status_text.configure(font=theme.font(9), anchor="w")
        except Exception:
            pass
        self.status_text.pack(side="left", fill="x", expand=True, padx=(theme.scale(4), theme.scale(8)))

    # =================================================================
    # 页面切换 & 表格填充
    # =================================================================
    def on_tab_change(self, index: int) -> None:
        keys = [PAGE_GAMES, PAGE_LIBRARY, PAGE_CATALOG, PAGE_SETTINGS]
        if 0 <= index < len(keys):
            self.show_page(keys[index])

    def show_page(self, key: str) -> None:
        self._page = key
        for page in self.pages.values():
            page.pack_forget()
        self.pages[key].pack(fill="both", expand=True)
        if key == PAGE_SETTINGS:
            self.bottom.pack_forget()
        else:
            self.bottom.pack(fill="x", padx=getattr(self, "_pad", theme.scale(22)), pady=(theme.scale(6), theme.scale(14)))
        try:
            index = list(self.pages.keys()).index(key)
            self.tabbar.set_active(index)
        except ValueError:
            pass
        if key in (PAGE_GAMES, PAGE_LIBRARY):
            self.refresh_status_table(key)
        elif key == PAGE_CATALOG:
            self.refresh_catalog_table()
        self._refresh_bottom_state()

    def _filter_values(self, page_key: str) -> dict:
        search = self._settings_widgets.get(f"search_{page_key}")
        text = search.get() if search is not None and hasattr(search, "get") else ""
        combobox = self._settings_widgets.get(f"platform_{page_key}")
        platform_text = combobox.get() if combobox is not None else "全部平台"
        platform = "all"
        for key, label in PLATFORM_LABELS.items():
            if platform_text == label:
                platform = key
                break
        only_with = self._checkbox_vars.get(f"{page_key}_only_with")
        hide_installed = self._checkbox_vars.get(f"{page_key}_hide_installed")
        updatable = self._checkbox_vars.get(f"{page_key}_updatable")
        return {
            "search": text,
            "platform": platform,
            "only_with_trainer": bool(only_with.get()) if only_with else False,
            "installed_only": bool(hide_installed.get()) if hide_installed else False,
            "updatable_only": bool(updatable.get()) if updatable else False,
        }

    def refresh_status_table(self, page_key: str) -> None:
        rows = self.app.rows_installed if page_key == PAGE_GAMES else self.app.rows_library
        values = self._filter_values(page_key)
        filtered = self.app.filter_statuses(rows, **values)
        key, desc = self._sort.get(page_key, ("game", False))
        filtered = self._sort_statuses(filtered, key, desc)
        table = self._settings_widgets.get(f"table_{page_key}")
        if table is None:
            return
        table_rows = []
        self._row_index = {}
        for status in filtered:
            self._row_index[status.game.key] = status
            table_rows.append(self._status_row(status, page_key == PAGE_LIBRARY))
        table.set_rows(table_rows)
        stats = self.app.summary(filtered)
        self._set_status(
            f"共 {stats['total']} 个游戏 · 已下载 {stats['installed']} · 可下载 {stats['available']} · 可更新 {stats['update']} · 无修改器 {stats['unmatched']}"
        )

    def _status_row(self, status: TrainerStatus, with_installed: bool) -> dict:
        game = status.game
        entry = status.entry
        meta = STATE_META.get(status.state, STATE_META["installed"])
        action = self.app.action_for(status)
        state_label = meta["label"]
        if status.state in ("installed", "latest"):
            info = status.installed or {}
            version = str(info.get("version") or "")
            meta_label = "已是最新" if info.get("latest_date") or info.get("latest_version") else "已安装"
            state_label = meta_label
        version_text = ""
        if status.installed:
            raw_version = str(status.installed.get("version") or "")
            version_text = parse_version(raw_version) or raw_version
        if status.state == "update" and status.installed:
            latest = parse_version(str(status.installed.get("latest_version") or "")) or str(
                status.installed.get("latest_version") or ""
            )
            if latest and latest != version_text:
                version_text = f"{version_text} → {latest}"
            elif latest:
                # 版本号没变、只是重新发布了（比如 12-09 更新）→ 用日期提示
                latest_date = str(status.installed.get("latest_date") or "")
                short = latest_date[5:10] if len(latest_date) >= 10 else "新"
                version_text = f"{version_text} → {short}"
        elif not version_text and entry is not None:
            version_text = entry.version or ""
        cells = {
            "action": action["text"] if action else "",
            "status": state_label,
            "game": game.display_name,
            "platform": platform_label(game.platform),
            "source": source_label(entry.source) if entry else "",
            "trainer": self.app.localizer.trainer_display(entry) if entry else "—",
            "version": version_text,
        }
        if with_installed:
            cells["installed"] = "已安装" if game.installed else "未安装"
        return {
            "key": game.key,
            "cells": cells,
            "icon": meta["icon"],
            "action": action["text"] if action else None,
            "action_kind": action["kind"] if action else None,
            "tooltip": status.note or None,
            "disabled": (not game.installed) if with_installed else False,
        }

    def _sort_statuses(self, rows: list[TrainerStatus], key: str, desc: bool) -> list[TrainerStatus]:
        def sort_key(status: TrainerStatus):
            game = status.game
            entry = status.entry
            if key == "game":
                return (game.sort_name or game.name).lower()
            if key == "platform":
                return PLATFORM_ORDER.index(game.platform) if game.platform in PLATFORM_ORDER else 9
            if key == "status":
                return list(STATE_META.keys()).index(status.state) if status.state in STATE_META else 9
            if key == "installed":
                return 0 if game.installed else 1
            if key == "source":
                return entry.source if entry else "zzz"
            if key == "trainer":
                return (self.app.localizer.trainer_display(entry) if entry else "~").lower()
            if key == "version":
                return (str(status.installed.get("version") if status.installed else "") or (entry.version if entry else ""))
            return game.name.lower()

        try:
            return sorted(rows, key=sort_key, reverse=bool(desc))
        except Exception:
            return rows

    def refresh_catalog_table(self) -> None:
        search_widget = self._settings_widgets.get("search_catalog")
        text = search_widget.get() if search_widget is not None else ""
        combo = self._settings_widgets.get("source_catalog")
        source_text = combo.get() if combo is not None else "全部来源"
        source = "all"
        for key, label in SOURCE_LABELS.items():
            if source_text == label:
                source = key
                break
        only_downloaded = self._checkbox_vars.get("catalog_downloaded")
        rows = self.app.filter_catalog(
            search=text, source=source, installed_only=bool(only_downloaded.get()) if only_downloaded else False
        )
        key, desc = self._sort.get(PAGE_CATALOG, ("title", False))
        rows = self._sort_entries(rows, key, desc)
        self._catalog_index = {}
        table_rows = []
        for entry in rows:
            self._catalog_index[entry.key] = entry
            info = self.app.registry.get(entry.key)
            if info:
                state_label, icon = "已下载", "check_green"
                action_text, action_kind = "一键启动", "launch"
                version = str(info.get("version") or "")
            else:
                state_label, icon = "未下载", "dot_blue"
                action_text, action_kind = "下载", "download"
                version = entry.version or ""
            table_rows.append(
                {
                    "key": entry.key,
                    "cells": {
                        "action": action_text,
                        "status": state_label,
                        "title": self.app.localizer.trainer_display(entry),
                        "source": source_label(entry.source),
                        "version": version,
                        "date": _fmt_time(entry.file_date),
                    },
                    "icon": icon,
                    "action": action_text,
                    "action_kind": action_kind,
                    "tooltip": entry.url,
                }
            )
        table = self._settings_widgets.get("table_catalog")
        if table is not None:
            table.set_rows(table_rows)
        self._set_status(f"修改器库：{len(table_rows)} 条")

    def _sort_entries(self, rows: list[TrainerEntry], key: str, desc: bool) -> list[TrainerEntry]:
        def sort_key(entry: TrainerEntry):
            if key == "title":
                return self.app.localizer.trainer_display(entry).lower()
            if key == "source":
                return SOURCE_ORDER.index(entry.source) if entry.source in SOURCE_ORDER else 9
            if key == "version":
                return entry.version or ""
            if key == "date":
                return entry.file_date or ""
            return entry.slug

        try:
            return sorted(rows, key=sort_key, reverse=bool(desc))
        except Exception:
            return rows

    def on_sort(self, page_key: str, key: str, desc: bool) -> None:
        self._sort[page_key] = (key, desc)
        if page_key == PAGE_CATALOG:
            self.refresh_catalog_table()
        else:
            self.refresh_status_table(page_key)

    def _on_filter_changed(self, _text=None) -> None:
        if self._page in (PAGE_GAMES, PAGE_LIBRARY):
            self.refresh_status_table(self._page)
        elif self._page == PAGE_CATALOG:
            self.refresh_catalog_table()

    # =================================================================
    # 选中项与底部按钮状态
    # =================================================================
    def _selected_status(self) -> TrainerStatus | None:
        if self._page == PAGE_CATALOG:
            return None
        table = self._settings_widgets.get(f"table_{self._page}")
        if table is None:
            return None
        keys = table.selected_keys()
        for key in keys:
            status = self._row_index.get(key)
            if status is not None:
                return status
        return None

    def _selected_statuses(self) -> list[TrainerStatus]:
        table = self._settings_widgets.get(f"table_{self._page}")
        if table is None:
            return []
        return [self._row_index[k] for k in table.selected_keys() if k in self._row_index]

    def _selected_entry(self) -> TrainerEntry | None:
        if self._page == PAGE_CATALOG:
            table = self._settings_widgets.get("table_catalog")
            if table is None:
                return None
            for key in table.selected_keys():
                if key in self._catalog_index:
                    return self._catalog_index[key]
            return None
        status = self._selected_status()
        return status.entry if status else None

    def _refresh_bottom_state(self) -> None:
        status = self._selected_status()
        if status is not None:
            installed = bool(status.installed)
            self.btn_launch.set_enabled(installed)
            self.btn_admin.set_enabled(installed)
            self.btn_install.set_enabled(status.entry is not None)
            self.btn_folder.set_enabled(bool(status.game.install_dir))
            self.btn_bind.set_enabled(True)
            self.btn_unbind.set_enabled(status.bound)
        elif self._page == PAGE_CATALOG:
            entry = self._selected_entry()
            self.btn_install.set_enabled(entry is not None)
            self.btn_launch.set_enabled(False)
            self.btn_admin.set_enabled(False)
            self.btn_folder.set_enabled(False)
            self.btn_bind.set_enabled(False)
            self.btn_unbind.set_enabled(False)
        else:
            for btn in (self.btn_install, self.btn_launch, self.btn_admin, self.btn_bind, self.btn_unbind):
                btn.set_enabled(False)
        if status is not None and status.note:
            self._set_status(status.note)

    # =================================================================
    # 状态栏 / 进度 / 后台任务
    # =================================================================
    def _set_status(self, text: str) -> None:
        value = str(text or "").replace("\n", " ")
        if len(value) > 120:
            value = value[:118] + "…"
        try:
            self.status_text.set_text(value)
        except Exception:
            pass

    def _show_progress(self, value: float | None) -> None:
        if value is None:
            self.progress.pack_forget()
            return
        if not self.progress.winfo_ismapped():
            self.progress.pack(side="right", padx=(0, theme.scale(8)))
        self.progress["value"] = max(0, min(100, value))

    def _set_busy(self, delta: int) -> None:
        self._busy = max(0, self._busy + delta)
        self.root.configure(cursor="watch" if self._busy else "")
        for widget in self._settings_widgets.values():
            if isinstance(widget, PillButton):
                try:
                    widget.set_enabled(not self._busy)
                except Exception:
                    pass

    def post(self, fn) -> None:
        self._queue.put(fn)

    def _poll_queue(self) -> None:
        try:
            while True:
                fn = self._queue.get_nowait()
                try:
                    fn()
                except Exception:
                    log.exception("界面回调异常")
        except queue.Empty:
            pass
        if not self._closing:
            self.root.after(70, self._poll_queue)

    def run_bg(self, job, on_done=None, on_error=None, busy_text: str = "处理中…") -> None:
        """在后台线程跑 job；结果回主线程。"""
        self._set_busy(1)
        if busy_text:
            self._set_status(busy_text)

        def worker():
            try:
                result = job()
            except Exception as exc:
                log.exception("后台任务失败")
                self.post(lambda: self._finish_bg_error(exc, on_error))
            else:
                self.post(lambda: self._finish_bg(result, on_done))

        threading.Thread(target=worker, daemon=True, name="flingmgr-job").start()

    def _finish_bg(self, result, on_done) -> None:
        self._set_busy(-1)
        self._show_progress(None)
        if on_done is not None:
            try:
                on_done(result)
            except Exception:
                log.exception("后台任务回调异常")

    def _finish_bg_error(self, exc: Exception, on_error) -> None:
        self._set_busy(-1)
        self._show_progress(None)
        if on_error is not None:
            try:
                on_error(exc)
                return
            except Exception:
                log.exception("错误回调异常")
        self._set_status(f"出错了：{exc}")

    # =================================================================
    # 启动流程
    # =================================================================
    def _initial_load(self) -> None:
        self.app.rebuild_rows()
        self.refresh_status_table(PAGE_GAMES)
        self.refresh_status_table(PAGE_LIBRARY)
        if not bool(self.app.config.get("startup_sync", True)):
            # 关掉启动同步时，用「缓存目录 + 扫一遍本机」的最快路径
            def job():
                self.app.load_catalog(refresh=False, progress=lambda text: self.post(lambda: self._set_status(text)))
                self.app.scan_installed(progress=lambda text: self.post(lambda: self._set_status(text)))
                return self.app

            def done(_app):
                self._refresh_after_sync()
                self._set_status(self._scan_summary() + " · F5 重新扫描")

            self.run_bg(job, done, busy_text="正在载入修改器目录…")
            return
        # v2.1：启动后在后台自动同步（新游戏 / 两站目录 / 已装修改器更新 / 软件更新）
        self.root.after(120, lambda: self._startup_sync(auto=True))

    def _refresh_after_sync(self) -> None:
        """同步各阶段结束后刷新界面（只读内存数据，很快）。"""
        try:
            self.refresh_status_table(PAGE_GAMES)
            self.refresh_status_table(PAGE_LIBRARY)
            self.refresh_catalog_table()
            self._update_chips()
        except Exception:
            log.debug("同步后刷新界面失败", exc_info=True)

    def on_sync_now(self) -> None:
        if self._sync_running:
            self._set_status("正在后台同步中，请稍候…")
            return
        self._startup_sync(auto=False)

    def _startup_sync(self, auto: bool = False) -> None:
        """启动同步：读缓存 → 同步两站目录 → 扫新游戏 → 同步库 → 检查已装修改器 → 检查软件更新。"""
        if self._sync_running:
            return
        self._sync_running = True
        config = self.app.config
        check_app_update = bool(config.get("check_app_update_on_start", True)) if auto else True

        def job():
            app = self.app
            result: dict = {
                "new_games": [],
                "catalog": {},
                "trainer": {"total": 0, "update": 0, "latest": 0, "error": 0},
                "app_update": None,
                "galaxy": False,
                "errors": [],
            }

            def step(text):
                self.post(lambda: self._set_status(text))

            # 1) 先读本地缓存：作为对比基线，界面也能立刻显示旧数据
            try:
                app.load_catalog(refresh=False)
            except Exception as exc:
                log.warning("读取目录缓存失败：%s", exc)
            self.post(self._refresh_after_sync)

            # 2) 同步风灵月影 / 小幸 目录（抓站点 → 更新本地缓存）
            step("正在检查风灵月影 / 小幸 修改器目录更新…")
            try:
                app.load_catalog(
                    refresh=True,
                    progress=lambda text: self.post(lambda: self._set_status(text)),
                )
                result["catalog"] = dict(app.catalog_sync)
            except Exception as exc:
                log.warning("同步修改器目录失败：%s", exc)
                result["errors"].append(f"目录同步失败：{exc}")
            self.post(self._refresh_after_sync)

            # 3) 扫描本机有没有新安装的游戏
            step("正在扫描是否安装了新游戏…")
            try:
                app.scan_installed(progress=lambda text: self.post(lambda: self._set_status(text)))
                result["new_games"] = [g.display_name for g in app.new_games]
            except Exception as exc:
                log.warning("扫描新游戏失败：%s", exc)
                result["errors"].append(f"扫描游戏失败：{exc}")
            self.post(self._refresh_after_sync)

            # 4) 有 GOG Galaxy 就顺手同步库内游戏
            try:
                from .library import galaxy_available

                if galaxy_available():
                    step("正在同步 GOG Galaxy 库内游戏…")
                    app.scan_library()
                    result["galaxy"] = True
            except Exception as exc:
                log.debug("同步库内游戏失败：%s", exc)
            self.post(self._refresh_after_sync)

            # 5) 已下载的修改器：逐个查站点有没有新版本
            try:
                result["trainer"] = app.check_all_installed_updates(
                    progress=lambda text: self.post(lambda: self._set_status(text))
                )
            except Exception as exc:
                log.warning("检查已装修改器更新失败：%s", exc)
                result["errors"].append(f"检查修改器更新失败：{exc}")
            self.post(self._refresh_after_sync)

            # 6) 软件自身更新（GitHub 仓库）
            if check_app_update:
                step("正在检查软件更新（GitHub）…")
                try:
                    from .selfupdate import check_latest

                    result["app_update"] = check_latest(config=app.config)
                except Exception as exc:
                    log.warning("检查软件更新失败：%s", exc)
                    result["errors"].append(f"检查软件更新失败：{exc}")
            return result

        def done(result):
            self._sync_running = False
            self._refresh_after_sync()
            self._set_status(self._sync_summary(result))
            info = result.get("app_update") or {}
            if info.get("ok") and info.get("has_update"):
                self._prompt_app_update(info)

        def failed(exc):
            self._sync_running = False
            log.exception("启动同步失败")
            self._set_status(f"启动同步失败：{exc}")

        self.run_bg(job, done, failed, busy_text="正在后台同步（新游戏 / 目录 / 更新）…")

    def _sync_summary(self, result: dict) -> str:
        parts: list[str] = []
        new_games = result.get("new_games") or []
        if new_games:
            preview = "、".join(new_games[:2]) + ("…" if len(new_games) > 2 else "")
            parts.append(f"新游戏 {len(new_games)} 个（{preview}）")
        catalog = result.get("catalog") or {}
        if catalog and not catalog.get("first_run"):
            per = catalog.get("per_source") or {}
            text = f"目录 {catalog.get('total', 0)} 条（风 {per.get('fling', 0)} / 幸 {per.get('xiaoxing', 0)}）"
            changes = []
            if catalog.get("added"):
                changes.append(f"新增 {catalog['added']}")
            if catalog.get("updated"):
                changes.append(f"更新 {catalog['updated']}")
            if changes:
                text += " " + "、".join(changes)
            parts.append(text)
        trainer = result.get("trainer") or {}
        if trainer.get("total"):
            if trainer.get("update"):
                parts.append(f"{trainer['update']} 个修改器有新版")
            elif trainer.get("error"):
                parts.append(f"{trainer['error']} 个修改器检查失败")
            else:
                parts.append(f"{trainer.get('total', 0)} 个修改器已是最新")
        info = result.get("app_update") or {}
        if info.get("ok"):
            parts.append(f"软件已是最新 v{info.get('current')}" if not info.get("has_update") else f"软件有新版本 v{info.get('latest')}")
        elif info:
            parts.append("软件更新检查失败")
        if result.get("errors"):
            parts.append(f"{len(result['errors'])} 项检查失败")
        if not parts:
            parts.append("完成")
        return "已同步 · " + "；".join(parts)

    def _update_chips(self) -> None:
        """来源开关改了以后重建来源 Chip（Chip 不支持原地改文字）。"""
        try:
            text = self._source_summary()
            if self.source_chip.text() == text:
                return
        except Exception:
            text = self._source_summary()
        try:
            self.source_chip.destroy()
            self.source_chip = Chip(self._chip_box, text, color=theme.OK)
            self.source_chip.pack(side="right")
        except Exception:
            log.debug("更新来源 Chip 失败", exc_info=True)

    def _default_status(self) -> str:
        if self.app.installed_games:
            return self._scan_summary().replace("扫描完成：", "") + " · F5 重新扫描"
        return "就绪 · F5 重新扫描"

    # =================================================================
    # 动作：扫描 / 目录 / 更新
    # =================================================================
    def on_scan(self, show_dialog: bool = True) -> None:
        if self._sync_running:
            self._set_status("正在后台同步中，请稍候…")
            return

        def job():
            return self.app.scan_installed(progress=lambda text: self.post(lambda: self._set_status(text)))

        def done(_games):
            self.refresh_status_table(PAGE_GAMES)
            self.refresh_status_table(PAGE_LIBRARY)
            self._set_status(self._scan_summary())
            if self.app.config.get("update_check_on_start"):
                self.on_check_updates()

        self.run_bg(job, done, busy_text="正在扫描本机游戏…")

    def _scan_summary(self) -> str:
        counts: dict[str, int] = {}
        for game in self.app.installed_games:
            counts[game.platform] = counts.get(game.platform, 0) + 1
        parts = []
        for platform in ("steam", "epic", "gog", "manual"):
            count = counts.get(platform, 0)
            if count:  # 只列有游戏的平台，避免状态栏被挤爆
                parts.append(f"{platform_label(platform)} {count}")
        total = len(self.app.installed_games)
        if not parts:
            return f"扫描完成：共 {total} 个游戏"
        return f"扫描完成：{total} 个游戏 · " + " / ".join(parts)

    def on_scan_library(self) -> None:
        if self._sync_running:
            self._set_status("正在后台同步中，请稍候…")
            return

        def job():
            return self.app.scan_library(progress=lambda text: self.post(lambda: self._set_status(text)))

        def done(_games):
            self.show_page(PAGE_LIBRARY)
            library_count = len(self.app.library_games)
            installed_count = sum(1 for g in self.app.library_games if g.installed)
            matched_count = sum(1 for s in self.app.rows_library if s.entry is not None)
            self._set_status(
                f"库内共 {library_count} 个游戏（已安装 {installed_count}），其中有修改器 {matched_count} 个"
            )
            # 读到库数据后把“去装 Galaxy”的提示换成实际结果
            try:
                if library_count > installed_count:
                    self.gog_hint.configure(
                        text=f"✅ 已读取 GOG Galaxy 库：共 {library_count} 个游戏（含未安装）· 点这里查看说明",
                        fg=theme.OK,
                    )
            except Exception:
                pass

        self.run_bg(job, done, busy_text="正在扫描库内游戏…")

    def on_load_catalog(self, refresh: bool = False) -> None:
        if self._sync_running:
            self._set_status("正在后台同步中，请稍候…")
            return

        def job():
            return self.app.load_catalog(
                refresh=refresh,
                progress=lambda text: self.post(lambda: self._set_status(text)),
            )

        def done(_entries):
            self.refresh_catalog_table()
            self.refresh_status_table(PAGE_GAMES)
            self.refresh_status_table(PAGE_LIBRARY)
            self._update_chips()
            self._set_status(f"修改器目录已载入：{len(self.app.entries())} 个")

        self.run_bg(job, done, busy_text="正在载入修改器目录…")

    def on_check_updates(self) -> None:
        if self._sync_running:
            self._set_status("正在后台同步中，请稍候…")
            return
        entries = [e for e in self.app.entries() if self.app.registry.get(e.key)]
        if not entries:
            self._set_status("还没有已下载的修改器，先下载一个吧")
            return
        total = len(entries)

        def job():
            results = {"update": 0, "latest": 0, "error": 0}
            for index, entry in enumerate(entries, start=1):
                self.post(
                    lambda i=index, t=total, e=entry: (
                        self._set_status(f"检查更新 {i}/{t}：{e.display_title}"),
                        self._show_progress(i / t * 100),
                    )
                )
                try:
                    result = self.app.check_update(entry)
                except Exception as exc:
                    log.warning("检查更新失败 %s: %s", entry.key, exc)
                    results["error"] += 1
                    continue
                state = result.get("state")
                if state == "update":
                    results["update"] += 1
                elif state == "latest":
                    results["latest"] += 1
                else:
                    results["error"] += 1
            return results

        def done(results):
            self.refresh_status_table(PAGE_GAMES)
            self.refresh_status_table(PAGE_LIBRARY)
            self.refresh_catalog_table()
            self._set_status(
                f"检查完成：{results['update']} 个有新版本，{results['latest']} 个已是最新，{results['error']} 个失败"
            )
            if results["update"]:
                self._set_status(f"有 {results['update']} 个修改器可以更新（橙色圆点）")

        self.run_bg(job, done, busy_text="正在检查更新…")

    def on_update_all(self) -> None:
        rows = [s for s in self.app.rows_installed + self.app.rows_library if s.state == "update" and s.entry]
        if not rows:
            self._set_status("没有可更新的修改器，先点「检查更新」")
            return
        entries: list[TrainerEntry] = []
        seen: set[str] = set()
        for status in rows:
            assert status.entry is not None
            if status.entry.key not in seen:
                seen.add(status.entry.key)
                entries.append(status.entry)
        if not messagebox.askyesno("批量更新", f"确定要下载/更新 {len(entries)} 个修改器吗？"):
            return
        self._install_entries(entries)

    def on_clear_cache(self) -> None:
        from .cache import clear_cache

        count = clear_cache("pages")
        self._set_status(f"已清理 {count} 个页面缓存文件")

    # =================================================================
    # 动作：安装 / 启动 / 详情 / 绑定
    # =================================================================
    def on_action(self, page_key: str, key: str) -> None:
        if page_key == PAGE_CATALOG:
            entry = self._catalog_index.get(key)
            if entry is None:
                return
            if self.app.registry.get(entry.key):
                self._run_launch(entry, False)
            else:
                self._install_entries([entry])
            return
        status = self._row_index.get(key)
        if status is None or status.entry is None:
            return
        if status.state == "update":
            self._install_entries([status.entry])
        elif status.state in ("installed", "latest"):
            self._run_launch(status.entry, False)
        elif status.state == "available":
            self._install_entries([status.entry])

    def on_install_selected(self) -> None:
        status = self._selected_status()
        if status is not None and status.entry is not None:
            self._install_entries([status.entry])
            return
        entry = self._selected_entry()
        if entry is not None:
            self._install_entries([entry])

    def _install_entries(self, entries: list[TrainerEntry]) -> None:
        total = len(entries)

        def job():
            produced = []
            for index, entry in enumerate(entries, start=1):
                label = entry.display_title

                def status_cb(text, i=index, t=total):
                    self.post(lambda: self._set_status(f"({i}/{t}) {text}"))

                def progress_cb(done, total_bytes, i=index, t=total, e=entry):
                    now = time.time()
                    if now - self._last_progress < 0.12:
                        return
                    self._last_progress = now
                    percent = (done / total_bytes * 100) if total_bytes else None

                    def update():
                        if percent is None:
                            self._set_status(
                                f"({i}/{t}) 正在下载 {e.display_title} {done / 1048576:.1f} MB"
                            )
                            self._show_progress(None)
                        else:
                            self._set_status(f"({i}/{t}) 正在下载 {e.display_title} {percent:.0f}%")
                            self._show_progress(percent)

                    self.post(update)

                try:
                    result = self.app.install(entry, progress=progress_cb, status=status_cb)
                except Exception as exc:
                    log.warning("下载失败 %s: %s", entry.key, exc)
                    produced.append({"ok": False, "entry": entry, "message": str(exc)})
                    continue
                if result.get("kind") == "manual":
                    produced.append({"ok": False, "manual": True, "entry": entry, "result": result})
                else:
                    produced.append({"ok": True, "entry": entry, "result": result})
            return produced

        def done(produced):
            self.refresh_status_table(PAGE_GAMES)
            self.refresh_status_table(PAGE_LIBRARY)
            self.refresh_catalog_table()
            self._update_chips()
            manual = [p for p in produced if p.get("manual")]
            failed = [p for p in produced if not p["ok"] and not p.get("manual")]
            ok = [p for p in produced if p["ok"]]
            if ok:
                self._set_status(f"完成：成功 {len(ok)} 个")
            if manual:
                self._offer_manual_download(manual)
            if failed:
                messagebox.showerror(
                    "下载失败",
                    "\n".join(f"· {p['entry'].display_title}：{p['message']}" for p in failed[:6]),
                )

        self.run_bg(job, done, busy_text="正在下载修改器…")

    def _offer_manual_download(self, items: list[dict]) -> None:
        names = "\n".join(f"· {p['entry'].display_title}" for p in items[:6])
        if messagebox.askyesno(
            "需要手动下载",
            f"以下 {len(items)} 个修改器只能从网盘下载：\n{names}\n\n要现在打开下载页面吗？（下载后放进修改器目录即可）",
        ):
            for item in items[:3]:
                url = (item.get("result") or {}).get("open_url") or (item["entry"].url)
                try:
                    webbrowser.open(url)
                except Exception:
                    pass

    def on_launch_selected(self, as_admin: bool) -> None:
        entry = self._selected_entry()
        if entry is None:
            return
        self._run_launch(entry, as_admin)

    def _run_launch(self, entry: TrainerEntry, as_admin: bool) -> None:
        result = self.app.launch(entry, as_admin=as_admin)
        if result.get("ok"):
            admin_text = "（管理员）" if result.get("admin") else ""
            self._set_status(f"已启动{admin_text}：{entry.display_title}")
        else:
            self._set_status(result.get("message") or "启动失败")

    def on_details(self) -> None:
        status = self._selected_status()
        if status is not None and status.entry is not None:
            self._open_detail_dialog(status.entry)
        elif self._page == PAGE_CATALOG:
            entry = self._selected_entry()
            if entry is not None:
                self._open_detail_dialog(entry)

    def on_catalog_details(self, key: str) -> None:
        entry = self._catalog_index.get(key)
        if entry is not None:
            self._open_detail_dialog(entry)

    def on_open_game_dir(self) -> None:
        status = self._selected_status()
        if status is None:
            return
        folder = status.game.install_dir
        if not folder:
            self._set_status("这个游戏没有安装目录信息")
            return
        path = Path(folder)
        if not path.exists():
            self._set_status(f"目录不存在：{folder}")
            return
        try:
            os.startfile(str(path))  # noqa: S606
        except Exception as exc:
            self._set_status(f"打开目录失败：{exc}")

    def on_bind(self) -> None:
        status = self._selected_status()
        if status is None:
            return
        BindDialog(self, status.game)

    def on_unbind(self) -> None:
        status = self._selected_status()
        if status is None:
            return
        self.app.unbind(status.game)
        self.refresh_status_table(self._page)
        self._set_status(f"已解除绑定：{status.game.display_name}")

    def on_gog_help(self) -> None:
        messagebox.showinfo(
            "绑定 GOG Galaxy 可以列出未安装的游戏",
            "本工具读取 GOG Galaxy 的本地数据库，能一次列出你在 Steam / Epic / GOG 上\n"
            "拥有但尚未安装的游戏。\n\n"
            "步骤：\n"
            "1. 安装并启动 GOG Galaxy（官网 gog.com/galaxy）\n"
            "2. 登录账号，在「已连接平台」里连接 Steam / Epic\n"
            "3. 等它同步完成（几分钟）\n"
            "4. 回到本程序，点「扫描库内全部游戏」\n\n"
            "没有 Galaxy 时，程序只能列出本机已安装的游戏。",
        )

    # =================================================================
    # 设置页动作
    # =================================================================
    def on_pick_trainer_dir(self) -> None:
        folder = filedialog.askdirectory(title="选择修改器保存目录")
        if folder:
            self._settings_widgets["trainer_dir"].set(folder)

    def on_add_manual_dir(self) -> None:
        folder = filedialog.askdirectory(title="选择游戏目录")
        if folder:
            self._settings_widgets["manual_dirs"].insert("end", folder)

    def on_remove_manual_dir(self) -> None:
        listbox = self._settings_widgets["manual_dirs"]
        selection = list(listbox.curselection())
        for index in reversed(selection):
            listbox.delete(index)

    def on_save_settings(self) -> None:
        cfg = self.app.config
        cfg.scan_steam = bool(self._settings_widgets["scan_steam"].get())
        cfg.scan_epic = bool(self._settings_widgets["scan_epic"].get())
        cfg.scan_gog = bool(self._settings_widgets["scan_gog"].get())
        cfg.sources = {
            "fling": bool(self._settings_widgets["src_fling"].get()),
            "xiaoxing": bool(self._settings_widgets["src_xiaoxing"].get()),
        }
        cfg.trainer_dir = self._settings_widgets["trainer_dir"].get().strip()
        dirs = list(self._settings_widgets["manual_dirs"].get(0, "end"))
        cfg.manual_game_dirs = [str(d) for d in dirs]
        cfg.background_scrim = int(self._settings_widgets["scrim"].get())
        cfg.proxy = self._settings_widgets["proxy"].get().strip()
        cfg.startup_sync = bool(self._settings_widgets["startup_sync"].get())
        cfg.check_app_update_on_start = bool(self._settings_widgets["check_app_update_on_start"].get())
        cfg.machine_translate = bool(self._settings_widgets["machine_translate"].get())
        self.app.save_config()
        self.app.localizer.machine_translate = bool(cfg.machine_translate)
        self._update_chips()
        self._set_status("设置已保存")
        messagebox.showinfo("设置", "设置已保存，重新扫描后生效。")

    def on_reset_settings(self) -> None:
        if not messagebox.askyesno("恢复默认", "把所有设置恢复成默认值？（已下载的修改器不会被删除）"):
            return
        from .config import Config

        self.app.config.update_from(Config())
        self.app.save_config()
        self._settings_widgets["scan_steam"].set(True)
        self._settings_widgets["scan_epic"].set(True)
        self._settings_widgets["scan_gog"].set(True)
        self._settings_widgets["src_fling"].set(True)
        self._settings_widgets["src_xiaoxing"].set(True)
        self._settings_widgets["trainer_dir"].set("")
        self._settings_widgets["proxy"].set("")
        self._settings_widgets["scrim"].set(35)
        self._settings_widgets["startup_sync"].set(True)
        self._settings_widgets["check_app_update_on_start"].set(True)
        self._settings_widgets["machine_translate"].set(False)
        self._set_status("已恢复默认设置")

    def on_change_wallpaper(self) -> None:
        path = filedialog.askopenfilename(
            title="选择壁纸",
            filetypes=[("图片", "*.png *.jpg *.jpeg *.bmp *.gif *.webp"), ("所有文件", "*.*")],
        )
        if not path:
            return
        self.app.config.background_image = path
        self.app.save_config()
        self.wallpaper.load(path)
        self._render_background()
        self._refresh_tables_after_style_change()
        self._set_status("壁纸已更换")

    def on_reset_wallpaper(self) -> None:
        self.app.config.background_image = ""
        self.app.save_config()
        self.wallpaper.load(paths.background_image_path())
        self._render_background()
        self._refresh_tables_after_style_change()
        self._set_status("已恢复默认壁纸")

    def on_scrim(self, value: int) -> None:
        self.app.config.background_scrim = int(value)
        self.app.save_config()
        self._render_background()
        self._refresh_tables_after_style_change()

    def _refresh_tables_after_style_change(self) -> None:
        self.refresh_status_table(PAGE_GAMES)
        self.refresh_status_table(PAGE_LIBRARY)
        self.refresh_catalog_table()

    # =================================================================
    # 软件自身更新（GitHub 仓库 energeticghy/fling-game-manager）
    # =================================================================
    RELEASES_PAGE = "https://github.com/energeticghy/fling-game-manager/releases"

    def on_open_repo(self) -> None:
        webbrowser.open(self.RELEASES_PAGE)

    def on_check_app_update(self) -> None:
        if self._sync_running:
            self._set_status("正在后台同步中，请稍候…")
            return

        def job():
            from .selfupdate import check_latest

            return check_latest(config=self.app.config, force=True)

        def done(info):
            if not info.get("ok"):
                self._set_status("检查软件更新失败")
                messagebox.showwarning(
                    "检查软件更新",
                    f"检查失败：{info.get('error') or '未知错误'}\n\n可稍后再试，或前往 GitHub 查看：\n{self.RELEASES_PAGE}",
                )
                return
            if info.get("has_update"):
                self._prompt_app_update(info)
            else:
                self._set_status(f"软件已是最新版本：v{info.get('current')}")
                messagebox.showinfo(
                    "检查软件更新",
                    f"当前版本 v{info.get('current')} 已是最新。\n（GitHub 最新版本：v{info.get('latest')}）",
                )

        self.run_bg(job, done, busy_text="正在检查软件更新…")

    def _prompt_app_update(self, info: dict) -> None:
        notes = info.get("notes") or []
        note_text = "\n".join(f"· {n}" for n in notes[:8]) if notes else "（这次发布没有写更新说明）"
        release = info.get("release_date") or ""
        msg = (
            f"发现新版本 v{info.get('latest')}（当前 v{info.get('current')}）{(' · ' + release) if release else ''}\n\n"
            f"{note_text}\n\n是否现在下载并安装？\n选「否」会打开 GitHub Release 页面，可手动下载。"
        )
        if messagebox.askyesno("发现新版本", msg):
            self._download_and_install_update(info)
        else:
            webbrowser.open(info.get("page_url") or self.RELEASES_PAGE)

    def _download_and_install_update(self, info: dict) -> None:
        def job():
            from .selfupdate import download_installer

            def progress(done_bytes, total):
                now = time.time()
                if now - self._last_progress < 0.15:
                    return
                self._last_progress = now
                percent = (done_bytes / total * 100) if total else None

                def update():
                    if percent is None:
                        self._set_status(f"正在下载新版本… {done_bytes / 1048576:.1f} MB")
                        self._show_progress(None)
                    else:
                        self._set_status(f"正在下载新版本… {percent:.0f}%")
                        self._show_progress(percent)

                self.post(update)

            return download_installer(info, config=self.app.config, progress=progress)

        def done(path):
            self._set_status("新版本安装包已下载完成")
            if not messagebox.askyesno(
                "下载完成",
                f"新版本安装包已下载到：\n{path}\n\n现在开始安装吗？\n（程序会自动退出并启动安装程序，配置和已下载的修改器都会保留）",
            ):
                return
            try:
                import subprocess

                subprocess.Popen(
                    [
                        str(path),
                        "/SILENT",
                        "/SUPPRESSMSGBOXES",
                        "/NORESTART",
                        "/CLOSEAPPLICATIONS",
                        "/DIR=" + str(paths.app_root()),
                    ]
                )
            except Exception as exc:
                messagebox.showerror("启动安装程序失败", f"{exc}\n\n请手动运行：{path}")
                return
            self.root.after(900, self.on_close)

        def failed(exc):
            messagebox.showerror(
                "下载新版本失败",
                f"{exc}\n\n也可以到 GitHub 手动下载：\n{info.get('page_url') or self.RELEASES_PAGE}",
            )

        self.run_bg(job, done, failed, busy_text="正在下载新版本…")

    # =================================================================
    # 帮助 / 退出
    # =================================================================
    def on_open_help(self) -> None:
        for candidate in (
            paths.app_root() / "使用说明.txt",
            paths.data_dir() / "使用说明.txt",
            paths.resource("使用说明.txt"),
        ):
            if candidate.exists():
                try:
                    os.startfile(str(candidate))  # noqa: S606
                    return
                except Exception:
                    pass
        messagebox.showinfo(
            "使用说明",
            "扫描：点「扫描本机游戏」或按 F5。\n"
            "下载：选中游戏后点「一键下载 / 更新」，或直接点行里的「下载」。\n"
            "启动：点行里的「一键启动」，默认不弹 UAC、不闪黑框。\n"
            "双修改器来源：风灵月影（flingtrainer.com）与小幸（xiaoxingjie.com），可在设置里开关。",
        )

    def on_about(self) -> None:
        messagebox.showinfo(
            f"关于 风灵月影游戏管理器 v{__version__}",
            f"风灵月影游戏管理器 v{__version__}\n\n"
            "自动扫描 Steam / Epic / GOG 游戏，匹配风灵月影与小幸修改器，一键下载、启动、检查更新。\n\n"
            "本工具只读取本地游戏清单并从公开网站下载修改器，不修改游戏文件。\n"
            "修改器版权归原作者（FLiNG / 小幸）所有，仅供个人学习研究使用。\n\n"
            "项目主页：https://github.com/energeticghy/fling-game-manager\n\n"
            f"数据目录：{paths.data_dir()}",
        )

    def on_close(self) -> None:
        try:
            self.app.config.window_geometry = self.root.geometry()
            self.app.save_config()
        except Exception:
            pass
        self._closing = True
        try:
            self.root.destroy()
        except tk.TclError:
            pass

    # =================================================================
    def _open_detail_dialog(self, entry: TrainerEntry) -> None:
        DetailDialog(self, entry)

    def _style_tree(self, tree: ttk.Treeview) -> None:
        """把对话框里的 ttk.Treeview 压成扁平浅色风格（主列表是自绘的，不受影响）。"""
        try:
            style = ttk.Style(tree)
            style.configure(
                "Treeview",
                background="#ffffff",
                fieldbackground="#ffffff",
                foreground=theme.TEXT,
                rowheight=theme.scale(26),
                font=theme.font(9),
                borderwidth=0,
            )
            style.configure(
                "Treeview.Heading",
                background=theme.HEADER_BG,
                foreground=theme.TEXT_MUTED,
                relief="flat",
                font=theme.font(9, "bold"),
            )
            style.map(
                "Treeview",
                background=[("selected", theme.ACCENT_SOFT)],
                foreground=[("selected", theme.TEXT)],
            )
        except Exception:
            log.debug("Treeview 样式设置失败", exc_info=True)

    def run(self) -> int:
        self.root.mainloop()
        return 0


class BindDialog:
    """手动绑定修改器：搜索全库 → 选择 → 绑定。"""

    @property
    def panel_bg(self) -> str:
        return self.window.panel_bg

    def __init__(self, window: MainWindow, game: Game):
        self.window = window
        self.app = window.app
        self.game = game
        self.top = tk.Toplevel(window.root)
        self.top.title(f"手动绑定修改器 - {game.display_name}")
        self.top.geometry(f"{theme.scale(760)}x{theme.scale(560)}")
        self.top.configure(bg=self.panel_bg)
        self.top.transient(window.root)
        self._entries: list[TrainerEntry] = []

        tk.Label(
            self.top,
            text=f"为「{game.display_name}」选择要绑定的修改器",
            font=theme.font(12, "bold"),
            bg=self.panel_bg,
            fg=theme.TEXT,
        ).pack(anchor="w", padx=theme.scale(14), pady=(theme.scale(12), theme.scale(6)))

        search_row = tk.Frame(self.top, bg=self.panel_bg)
        search_row.pack(fill="x", padx=theme.scale(14))
        self.search = SearchBox(search_row, self._refresh, width=420, placeholder="搜索修改器…")
        self.search.pack(side="left")
        self.source_var = tk.StringVar(value="全部来源")
        combo = ttk.Combobox(
            search_row,
            values=["全部来源", "风灵月影", "小幸"],
            textvariable=self.source_var,
            state="readonly",
            width=10,
            font=theme.font(10),
        )
        combo.pack(side="left", padx=theme.scale(8))
        combo.bind("<<ComboboxSelected>>", lambda e: self._refresh())

        columns = ("title", "source", "version", "date")
        self.tree = ttk.Treeview(self.top, columns=columns, show="headings", height=14)
        for col, label, width in (
            ("title", "修改器", 420),
            ("source", "来源", 90),
            ("version", "版本", 90),
            ("date", "最后更新", 110),
        ):
            self.tree.heading(col, text=label)
            self.tree.column(col, width=theme.scale(width), anchor="w")
        self.window._style_tree(self.tree)
        self.tree.pack(fill="both", expand=True, padx=theme.scale(14), pady=theme.scale(8))
        self.tree.bind("<Double-1>", lambda e: self._do_bind())

        btn_row = tk.Frame(self.top, bg=self.panel_bg)
        btn_row.pack(fill="x", padx=theme.scale(14), pady=(0, theme.scale(12)))
        PillButton(btn_row, "绑定选中", command=self._do_bind, kind="primary", font_size=10).pack(side="right")
        PillButton(btn_row, "取消", command=self.top.destroy, font_size=10).pack(side="right", padx=theme.scale(8))
        PillButton(btn_row, "自动匹配", command=self._auto_match, font_size=10).pack(side="left")

        self._refresh()

    def _refresh(self) -> None:
        self._entries = self.app.filter_catalog(search=self.search.get())
        source_text = self.source_var.get()
        if source_text != "全部来源":
            for key, label in SOURCE_LABELS.items():
                if label == source_text:
                    self._entries = [e for e in self._entries if e.source == key]
        for item in self.tree.get_children():
            self.tree.delete(item)
        self._index: dict[str, TrainerEntry] = {}
        for entry in self._entries[:200]:
            iid = entry.key
            self._index[iid] = entry
            self.tree.insert(
                "",
                "end",
                iid=iid,
                values=(
                    self.app.localizer.trainer_display(entry),
                    source_label(entry.source),
                    entry.version or "-",
                    _fmt_time(entry.file_date) or "-",
                ),
            )

    def _auto_match(self) -> None:
        result = self.app.match(self.game)
        if result.entry is not None and result.entry.key in self.tree.get_children():
            self.tree.selection_set(result.entry.key)
            self.tree.see(result.entry.key)

    def _do_bind(self) -> None:
        selection = self.tree.selection()
        if not selection:
            return
        entry = self._index.get(selection[0])
        if entry is None:
            return
        self.app.bind(self.game, entry)
        self.window.refresh_status_table(self.window._page)
        self.window._set_status(f"已绑定「{entry.display_title}」到 {self.game.display_name}")
        self.top.destroy()


class DetailDialog:
    """修改器详情：站点全部历史版本 + 下载 + 功能说明。"""

    @property
    def panel_bg(self) -> str:
        return self.window.panel_bg

    def __init__(self, window: MainWindow, entry: TrainerEntry):
        self.window = window
        self.app = window.app
        self.entry = entry
        self.detail: dict = {}
        self.top = tk.Toplevel(window.root)
        display = window.app.localizer.trainer_display(entry)
        self.top.title(f"修改器详情 - {display}")
        self.top.geometry(f"{theme.scale(820)}x{theme.scale(600)}")
        self.top.configure(bg=self.panel_bg)
        self.top.transient(window.root)

        head = tk.Frame(self.top, bg=self.panel_bg)
        head.pack(fill="x", padx=theme.scale(14), pady=(theme.scale(12), theme.scale(4)))
        tk.Label(
            head,
            text=display,
            font=theme.font(14, "bold"),
            bg=self.panel_bg,
            fg=theme.TEXT,
            anchor="w",
            justify="left",
            wraplength=theme.scale(700),
        ).pack(anchor="w")
        info = self.app.registry.get(entry.key)
        extra = []
        extra.append(f"来源：{source_label(entry.source)}")
        if entry.file_date:
            extra.append(f"最后更新：{entry.file_date}")
        if info:
            extra.append(f"已下载版本：{info.get('version') or '-'}")
        tk.Label(
            head,
            text=" · ".join(extra),
            font=theme.font(9),
            bg=self.panel_bg,
            fg=theme.TEXT_MUTED,
        ).pack(anchor="w", pady=(theme.scale(3), 0))

        body = tk.Frame(self.top, bg=self.panel_bg)
        body.pack(fill="both", expand=True, padx=theme.scale(14), pady=theme.scale(6))

        left = tk.Frame(body, bg=self.panel_bg)
        left.pack(side="left", fill="both", expand=True)
        tk.Label(left, text="站点版本列表", font=theme.font(10, "bold"), bg=self.panel_bg, fg=theme.TEXT, anchor="w").pack(
            fill="x"
        )
        self.tree = ttk.Treeview(left, columns=("version", "file", "date", "size"), show="headings", height=12)
        for col, label, width in (
            ("version", "版本", 80),
            ("file", "文件名", 320),
            ("date", "日期", 130),
            ("size", "大小", 90),
        ):
            self.tree.heading(col, text=label)
            self.tree.column(col, width=theme.scale(width), anchor="w")
        self.window._style_tree(self.tree)
        self.tree.pack(fill="both", expand=True)
        self.tree.bind("<Double-1>", lambda e: self._download_selected())

        right = tk.Frame(body, bg=self.panel_bg)
        right.pack(side="left", fill="both", expand=False, padx=(theme.scale(10), 0))
        tk.Label(right, text="功能说明", font=theme.font(10, "bold"), bg=self.panel_bg, fg=theme.TEXT, anchor="w").pack(
            fill="x"
        )
        self.notes = tk.Text(right, width=38, height=16, wrap="word", font=theme.font(9), bd=0, highlightthickness=1, highlightbackground=theme.ROW_LINE)
        self.notes.pack(fill="both", expand=True)
        self.notes.configure(state="disabled")

        btn_row = tk.Frame(self.top, bg=self.panel_bg)
        btn_row.pack(fill="x", padx=theme.scale(14), pady=(0, theme.scale(12)))
        PillButton(btn_row, "下载选中版本", command=self._download_selected, kind="primary", font_size=10).pack(side="right")
        PillButton(btn_row, "打开网页", command=self._open_page, font_size=10).pack(side="right", padx=theme.scale(8))
        PillButton(btn_row, "打开修改器目录", command=self._open_folder, font_size=10).pack(side="left")
        self.status = tk.Label(btn_row, text="正在载入版本列表…", font=theme.font(9), bg=self.panel_bg, fg=theme.TEXT_MUTED)
        self.status.pack(side="left", padx=theme.scale(10))

        self._load()

    def _load(self) -> None:
        def job():
            return self.app.trainers.detail(self.entry)

        def done(detail):
            self.detail = detail or {}
            versions = detail.get("versions") or []
            for index, version in enumerate(versions):
                self.tree.insert(
                    "",
                    "end",
                    iid=str(index),
                    values=(
                        version.get("version") or "-",
                        version.get("file_title") or "-",
                        version.get("file_date") or "-",
                        version.get("size") or "-",
                    ),
                )
            if versions:
                self.tree.selection_set("0")
            text_parts = []
            for feature in detail.get("features") or []:
                text_parts.append(f"· {feature}")
            if detail.get("notes"):
                text_parts.append("")
                text_parts.append(detail["notes"])
            self.notes.configure(state="normal")
            self.notes.delete("1.0", "end")
            self.notes.insert("1.0", "\n".join(text_parts) or "（站点没有提供功能说明）")
            self.notes.configure(state="disabled")
            self.status.configure(text=f"共 {len(versions)} 个版本")

        def failed(exc):
            self.status.configure(text=f"载入失败：{exc}")

        self.window.run_bg(job, done, failed, busy_text="正在读取修改器信息…")

    def _download_selected(self) -> None:
        selection = self.tree.selection()
        if not selection:
            return
        versions = self.detail.get("versions") or []
        try:
            version = versions[int(selection[0])]
        except (IndexError, ValueError):
            return
        version_text = str(version.get("version") or "")

        def job():
            return self.app.install(self.entry, version=version_text, status=lambda text: self.window.post(lambda: self.status.configure(text=text)))

        def done(result):
            if isinstance(result, dict) and result.get("kind") == "manual":
                if messagebox.askyesno("需要手动下载", f"{result.get('message') or ''}\n\n要打开下载页面吗？"):
                    webbrowser.open(result.get("open_url") or result.get("url") or self.entry.url)
                return
            self.status.configure(text="下载完成")
            self.window.refresh_status_table(PAGE_GAMES)
            self.window.refresh_catalog_table()
            messagebox.showinfo("下载完成", f"已下载：{self.entry.display_title}")

        self.window.run_bg(job, done, busy_text="正在下载…")

    def _open_page(self) -> None:
        webbrowser.open(self.entry.url)

    def _open_folder(self) -> None:
        self.app.trainers.open_folder(self.entry)


def run_app(argv: list[str] | None = None) -> int:
    app = App()
    window = MainWindow(app, argv)
    return window.run()
