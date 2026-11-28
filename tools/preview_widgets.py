"""视觉层预览 + 自测脚本。

运行::

    python tools/preview_widgets.py

会真实弹出一个 1280x800 的 Tk 窗口（壁纸 data/background.png + 磨砂面板 + 自绘列表），
自动跑一遍排序/多选/键盘/滚轮/胶囊按钮等交互自测，然后截图保存到 shots/：

- ``shots/preview_widgets.png``        40 行样例（1280x800）
- ``shots/preview_widgets_empty.png``  空表
- ``shots/preview_widgets_800.png``    800 行性能截图
- ``shots/preview_widgets_wide.png``   1600x900 宽窗口
- ``shots/preview_icons.png``          图标墙

同时打印性能数据（set_rows 耗时、每帧重绘耗时、行区域亮度范围）。
本脚本是工具，允许 print；库代码里不能 print。
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from flingmgr import theme

theme.init_dpi()  # 必须在创建 Tk 之前：让窗口按物理像素渲染，截图才清晰

import tkinter as tk
from tkinter import ttk

from PIL import Image, ImageGrab, ImageTk

from flingmgr import icons, widgets
from flingmgr.background import Wallpaper
from flingmgr.canvastable import CanvasTable

SHOTS = ROOT / "shots"

# ------------------------------------------------------------------ 样例数据
# (中文名, 原名, 平台)
_POOL = [
    ("赛博朋克2077", "Cyberpunk 2077", "Steam"),
    ("艾尔登法环", "ELDEN RING", "Steam"),
    ("黑神话：悟空", "Black Myth: Wukong", "Steam"),
    ("只狼：影逝二度", "Sekiro: Shadows Die Twice", "Steam"),
    ("博德之门3", "Baldur's Gate 3", "Steam"),
    ("荒野大镖客2", "Red Dead Redemption 2", "Epic"),
    ("巫师3：狂猎 次世代版", "The Witcher 3: Wild Hunt", "GOG"),
    ("最终幻想7 重制版 Intergrade", "FINAL FANTASY VII REMAKE INTERGRADE", "Steam"),
    ("星空", "Starfield", "Steam"),
    ("死亡搁浅 导演剪辑版", "DEATH STRANDING DIRECTOR'S CUT", "Steam"),
    ("地平线：西之绝境", "Horizon Forbidden West", "Steam"),
    ("战神：诸神黄昏", "God of War Ragnarök", "Steam"),
    ("漫威蜘蛛侠2", "Marvel's Spider-Man 2", "Epic"),
    ("星球大战 绝地：幸存者", "STAR WARS Jedi: Survivor", "Epic"),
    ("生化危机4 重制版", "Resident Evil 4", "Steam"),
    ("霍格沃茨之遗", "Hogwarts Legacy", "Steam"),
    ("幻兽帕鲁", "Palworld", "Steam"),
    ("龙之信条2", "Dragon's Dogma 2", "Steam"),
    ("仁王2 完整版", "Nioh 2 - The Complete Edition", "GOG"),
    ("对马岛之魂 导演剪辑版", "Ghost of Tsushima", "Steam"),
    ("极限竞速：地平线5", "Forza Horizon 5", "Steam"),
    ("刺客信条：幻景", "Assassin's Creed Mirage", "Epic"),
    ("吸血鬼幸存者", "Vampire Survivors", "Steam"),
    ("泰拉瑞亚", "Terraria", "Steam"),
    ("文明6", "Sid Meier's Civilization VI", "Epic"),
    ("全面战争：三国", "Total War: THREE KINGDOMS", "Steam"),
    ("地铁：离去", "Metro Exodus", "GOG"),
    ("无主之地3", "Borderlands 3", "Epic"),
    ("原子之心", "Atomic Heart", "Steam"),
    ("匹诺曹的谎言", "Lies of P", "Steam"),
    ("堕落之主", "Lords of the Fallen", "Steam"),
    ("遗迹2", "Remnant II", "Epic"),
    ("死亡空间 重制版", "Dead Space", "Steam"),
    ("潜行者2：切尔诺贝利之心", "S.T.A.L.K.E.R. 2: Heart of Chornobyl", "Steam"),
    ("真·三国无双 起源", "DYNASTY WARRIORS: ORIGINS", "Steam"),
    ("怪物猎人：荒野", "Monster Hunter Wilds", "Steam"),
    ("七日世界", "Once Human", "Steam"),
    ("双影奇境", "Split Fiction", "Steam"),
    ("寂静岭2 重制版", "SILENT HILL 2", "Steam"),
    ("夺宝奇兵：古老之圈", "Indiana Jones and the Great Circle", "Steam"),
]

_STATUS_CYCLE = ("已最新", "可下载", "无修改器")

COLUMNS = [
    {"key": "action", "title": "操作", "width": 132, "min_width": 112, "stretch": False, "anchor": "w", "sortable": False},
    {"key": "status", "title": "状态", "width": 140, "min_width": 108, "stretch": False, "anchor": "w", "sortable": True},
    {
        "key": "game",
        "title": "游戏（中文名 / 原名）",
        "width": 400,
        "min_width": 220,
        "stretch": True,
        "anchor": "w",
        "sortable": True,
        "priority": 9,
    },
    {"key": "source", "title": "来源", "width": 116, "min_width": 96, "stretch": False, "anchor": "center", "sortable": True},
    {"key": "version", "title": "版本", "width": 120, "min_width": 92, "stretch": False, "anchor": "center", "sortable": True},
    {"key": "date", "title": "最后更新", "width": 148, "min_width": 118, "stretch": False, "anchor": "center", "sortable": True},
    {"key": "platform", "title": "平台", "width": 96, "min_width": 78, "stretch": False, "anchor": "center", "sortable": True},
]


def make_rows(count: int = 40) -> list[dict]:
    rows: list[dict] = []
    for index in range(count):
        zh, english, platform = _POOL[index % len(_POOL)]
        status = _STATUS_CYCLE[index % 3]
        source = "小幸" if index % 4 in (1, 3) else "风灵月影"
        if status == "已最新":
            action, action_kind, icon = "一键启动", "launch", "check_green"
            version = "v1.7.0"
            date = f"2026-11-{12 + index % 14:02d}"
            tooltip = f"{zh}（{english}）\n已安装，修改器为最新版本，双击查看详情"
        elif status == "可下载":
            action, action_kind, icon = "下载", "download", "dot_blue"
            version = f"v1.{8 + index % 5}.2"
            date = f"2026-11-{3 + index % 20:02d}"
            tooltip = f"{zh}（{english}）\n站上有可用修改器，点「下载」获取"
        else:
            action = action_kind = None
            icon = "cross_red"
            version = "—"
            date = "—"
            tooltip = f"{zh}（{english}）\n暂无可用修改器，可手动绑定"
        cells = {
            "status": status,
            "game": f"{zh}（{english}）",
            "source": source,
            "version": version,
            "date": date,
            "platform": platform,
        }
        rows.append(
            {
                "key": f"game-{index}",
                "cells": cells,
                "icon": icon,
                "action": action,
                "action_kind": action_kind,
                "disabled": False,
                "tooltip": tooltip,
            }
        )
    return rows


# ------------------------------------------------------------------ 应用
class PreviewApp:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title("风灵月影游戏管理器 2.0 · 视觉层预览")
        self.root.geometry("1280x800+140+90")
        self.root.minsize(1080, 700)
        self.wallpaper = Wallpaper()
        # 页面是磨砂面板，ttk 控件（Checkbutton / Combobox）只能用平均色兜底；
        # 把 root 背景设成面板平均色，ttk 控件就“隐身”在磨砂面板里。
        self.root.configure(bg=self.wallpaper.tint(scrim=35))
        widgets.setup_ttk_styles(self.root, self.wallpaper, 35)

        # 回调记录（交互自测用）
        self.sort_events: list[tuple[str, bool]] = []
        self.action_events: list[str] = []
        self.activate_events: list[str] = []
        self.select_events: list[list[str]] = []
        self._current_rows = make_rows(40)

        # ---- 最底层：壁纸 ----
        self._backdrop_label = tk.Label(self.root, bd=0, highlightthickness=0)
        self._backdrop_label.place(x=0, y=0, relwidth=1, relheight=1)
        self._wallpaper_photo = None
        self._wallpaper_job = None
        self._app_icon_photo = None

        # ---- 页面骨架 ----
        self._build_header()
        self._build_tabs()
        self._build_footer()
        self._build_page()

        self._build_rows_into_table(self._current_rows)
        self.root.bind("<Configure>", self._on_root_configure, add="+")
        self._refresh_wallpaper()

    # -------------------------------------------------------------- 骨架
    def _build_header(self) -> None:
        height = theme.scale(96)
        self.header_height = height
        self.header = widgets.FrostedPanel(self.root, wallpaper=self.wallpaper, scrim=84, height=height)
        self.header.pack(fill="x", side="top")
        icon_path = ROOT / "data" / "app_icon.png"
        text_x = theme.scale(26)
        try:
            icon_image = Image.open(icon_path).convert("RGBA")
            target = theme.scale(48)
            icon_image = icon_image.resize((target, target), Image.LANCZOS)
            self._app_icon_photo = ImageTk.PhotoImage(icon_image, master=self.header)
            self.header.create_image(theme.scale(26), height // 2, anchor="w", image=self._app_icon_photo)
            text_x = theme.scale(26 + 48 + 16)
        except Exception:
            text_x = theme.scale(26)
        self.header.create_text(
            text_x,
            theme.scale(14),
            anchor="nw",
            text="风灵月影游戏管理器",
            font=theme.font(17, "bold"),
            fill=theme.TEXT,
        )
        self.header.create_text(
            text_x,
            theme.scale(60),
            anchor="nw",
            text="自动扫描 Steam / Epic / GOG 游戏 · 一键下载并启动对应修改器 · 壁纸磨砂视觉层 2.0",
            font=theme.font(9),
            fill=theme.TEXT_MUTED,
        )
        self._header_version = self.header.create_text(
            theme.scale(18),
            theme.scale(18),
            anchor="ne",
            text="v2.0 · 视觉层演示",
            font=theme.font(9, "bold"),
            fill=theme.ACCENT,
        )

    def _build_tabs(self) -> None:
        self.tabs = widgets.TabBar(
            self.root,
            ["我的游戏", "所有游戏（含未安装）", "修改器库", "设置"],
            self._on_tab_change,
            wallpaper=self.wallpaper,
            scrim=52,
            font_size=11,
        )
        self.tabs.pack(fill="x", side="top")
        self._tab_index = 0

    def _build_footer(self) -> None:
        height = theme.scale(34)
        self.footer = widgets.FrostedPanel(self.root, wallpaper=self.wallpaper, scrim=55, height=height)
        self.footer.pack(fill="x", side="bottom", padx=theme.scale(14))
        self.status = widgets.StatusText(self.footer, "就绪", font_size=9)
        self._status_window = self.footer.add(self.status, x=theme.scale(16), y=height // 2, anchor="w")
        self._footer_hint = self.footer.create_text(
            theme.scale(16),
            height // 2,
            anchor="e",
            text="双击查看详情 · Ctrl+A 全选 · 滚轮滚动",
            font=theme.font(8),
            fill=theme.TEXT_FAINT,
        )

    def _build_page(self) -> None:
        self.page = widgets.FrostedPanel(self.root, wallpaper=self.wallpaper, scrim=45)
        self.page.pack(fill="both", expand=True, padx=theme.scale(14), pady=(theme.scale(8), theme.scale(6)))
        self.page.bind("<Configure>", self._on_page_configure, add="+")

        # ---- 工具条 ----
        self.search = widgets.SearchBox(self.page, self._on_search, width=300, placeholder="搜索游戏 / 修改器…")
        self._search_window = self.page.add(self.search, x=0, y=0)

        self.platform = ttk.Combobox(
            self.page,
            values=["全部平台", "Steam", "Epic", "GOG"],
            state="readonly",
            width=11,
            font=theme.font(10),
        )
        self.platform.current(0)
        self.platform.bind("<<ComboboxSelected>>", lambda _e: self._set_status(f"平台筛选：{self.platform.get()}"))
        self._platform_window = self.page.add(self.platform, x=0, y=0)

        self._only_var = tk.IntVar(value=1)
        self.only_trainer = ttk.Checkbutton(
            self.page,
            text="只看有修改器的",
            variable=self._only_var,
            command=lambda: self._set_status("只看有修改器的：" + ("开" if self._only_var.get() else "关")),
        )
        self._only_window = self.page.add(self.only_trainer, x=0, y=0)

        self._installed_var = tk.IntVar(value=0)
        self.installed_only = ttk.Checkbutton(
            self.page,
            text="仅显示已安装",
            variable=self._installed_var,
            command=lambda: self._set_status("仅显示已安装：" + ("开" if self._installed_var.get() else "关")),
        )
        self._installed_window = self.page.add(self.installed_only, x=0, y=0)

        self.btn_update = widgets.PillButton(self.page, "检查更新", self._on_check_update, kind="ghost", icon="refresh")
        self._update_window = self.page.add(self.btn_update, x=0, y=0)
        self.btn_scan = widgets.PillButton(self.page, "一键扫描", self._on_rescan, kind="primary", icon="search")
        self._scan_window = self.page.add(self.btn_scan, x=0, y=0)

        # ---- 第二行：来源 chips ----
        self._source_label = self.page.create_text(
            0,
            0,
            anchor="w",
            text="来源",
            font=theme.font(9),
            fill=theme.TEXT_MUTED,
            tags=("page_chrome",),
        )
        chip_specs = [
            ("全部", theme.ACCENT),
            ("风灵月影 · 768", theme.ACCENT),
            ("小幸 · 62", "#e0568f"),
            ("Steam", "#3d6fb4"),
            ("Epic", "#6f7787"),
            ("GOG", "#7a4fa8"),
        ]
        self._chips = []
        self._chip_windows = []
        for text, color in chip_specs:
            chip = widgets.Chip(self.page, text, color=color)
            self._chips.append(chip)
            self._chip_windows.append(self.page.add(chip, x=0, y=0))

        self.btn_batch = widgets.PillButton(self.page, "批量更新", self._on_batch, kind="small", icon="download_blue")
        self._batch_window = self.page.add(self.btn_batch, x=0, y=0)

        # ---- 表格 ----
        self.table = CanvasTable(
            self.page,
            COLUMNS,
            wallpaper=self.wallpaper,
            scrim=35,
            row_height=34,
            header_height=40,
            on_sort=self._on_sort,
            on_activate=self._on_activate,
            on_action=self._on_action,
            on_select=self._on_select,
            empty_text="没有找到匹配的游戏",
        )
        self._table_window = self.page.add(self.table, x=0, y=0)
        self._page_layout = None

    # -------------------------------------------------------------- 数据
    def _build_rows_into_table(self, rows: list[dict]) -> None:
        self.table.set_rows(rows)
        self._set_status("已扫描 4 个已安装游戏 · 匹配 40 个修改器 · 滚动查看")

    @staticmethod
    def _sort_rows(rows: list[dict], key: str, desc: bool) -> list[dict]:
        def value(row: dict):
            cell = row["cells"].get(key, "")
            text = str(cell)
            # 状态按「已最新 < 可下载 < 无修改器」的业务顺序排
            if key == "status":
                order = {"已最新": 0, "可下载": 1, "无修改器": 2}
                return (order.get(text, 9), text)
            return (text,)

        return sorted(rows, key=value, reverse=desc)

    # -------------------------------------------------------------- 回调
    def _on_tab_change(self, index: int) -> None:
        self._tab_index = index
        self._set_status(f"切换到标签页：{self.tabs._tabs[index]}")

    def _on_search(self, text: str) -> None:
        text = text.strip()
        if text:
            self._set_status(f"搜索：{text}（演示：不做真实过滤）")
        else:
            self._set_status("搜索已清空")

    def _on_rescan(self) -> None:
        self._set_status("正在扫描 Steam / Epic / GOG …（演示）")

    def _on_check_update(self) -> None:
        self._set_status("正在检查更新 …（演示）")

    def _on_batch(self) -> None:
        self._set_status("批量更新：演示按钮（small 胶囊样式）")

    def _on_sort(self, key: str, desc: bool) -> None:
        self.sort_events.append((key, desc))
        rows = make_rows(40)
        self._current_rows = self._sort_rows(rows, key, desc)
        self.table.set_rows(self._current_rows)
        self._set_status(f"排序：{key} {'降序 ▼' if desc else '升序 ▲'}")

    def _on_activate(self, key: str) -> None:
        self.activate_events.append(key)
        self._set_status(f"双击打开详情：{self._game_name(key)}")

    def _on_action(self, key: str) -> None:
        self.action_events.append(key)
        self._set_status(f"执行操作：{self._game_name(key)}")

    def _on_select(self, keys: list[str]) -> None:
        self.select_events.append(list(keys))
        if not keys:
            self._set_status("未选中任何行")
        elif len(keys) == 1:
            self._set_status(f"选中：{self._game_name(keys[0])}")
        else:
            self._set_status(f"选中 {len(keys)} 行")

    def _game_name(self, key: str) -> str:
        for row in self._current_rows:
            if row["key"] == key:
                return row["cells"].get("game", key)
        return key

    def _set_status(self, text: str) -> None:
        self.status.set_text(text)

    # -------------------------------------------------------------- 布局
    def _on_root_configure(self, event) -> None:
        if event.widget is not self.root:
            return
        self._schedule_wallpaper()

    def _schedule_wallpaper(self) -> None:
        if self._wallpaper_job is not None:
            try:
                self.root.after_cancel(self._wallpaper_job)
            except Exception:
                pass
        self._wallpaper_job = self.root.after(200, self._refresh_wallpaper)

    def _refresh_wallpaper(self) -> None:
        self._wallpaper_job = None
        width = max(2, self.root.winfo_width())
        height = max(2, self.root.winfo_height())
        image = self.wallpaper.base((width, height))
        self._wallpaper_photo = ImageTk.PhotoImage(image, master=self.root)
        self._backdrop_label.configure(image=self._wallpaper_photo)

    def _on_page_configure(self, _event) -> None:
        self._layout_page()

    def _layout_page(self) -> None:
        width = self.page.winfo_width()
        height = self.page.winfo_height()
        if width < 100 or height < 100:
            return
        margin = theme.scale(16)
        # 头部版本号靠右
        self.header.coords(self._header_version, self.header.winfo_width() - theme.scale(20), theme.scale(18))
        # ---- 第一行 ----
        row1_y = theme.scale(12)
        search_height = self.search.winfo_reqheight()
        self.page.coords(self._search_window, margin, row1_y)
        search_width = self.search.winfo_reqwidth()
        platform_x = margin + search_width + theme.scale(10)
        platform_height = max(theme.scale(30), self.platform.winfo_reqheight())
        self.page.coords(self._platform_window, platform_x, row1_y + (search_height - platform_height) // 2)
        checkbox_x = platform_x + theme.scale(150)
        self.page.coords(
            self._only_window,
            checkbox_x,
            row1_y + (search_height - self.only_trainer.winfo_reqheight()) // 2,
        )
        self.page.coords(
            self._installed_window,
            checkbox_x + self.only_trainer.winfo_reqwidth() + theme.scale(16),
            row1_y + (search_height - self.installed_only.winfo_reqheight()) // 2,
        )
        # 右侧主操作按钮
        scan_width = self.btn_scan.winfo_reqwidth()
        update_width = self.btn_update.winfo_reqwidth()
        scan_x = width - margin - scan_width
        update_x = scan_x - theme.scale(10) - update_width
        self.page.coords(self._scan_window, scan_x, row1_y + (search_height - self.btn_scan.winfo_reqheight()) // 2)
        self.page.coords(self._update_window, update_x, row1_y + (search_height - self.btn_update.winfo_reqheight()) // 2)

        # ---- 第二行：来源 chips ----
        chip_height = max(chip.winfo_reqheight() for chip in self._chips) if self._chips else theme.scale(22)
        row2_y = row1_y + max(search_height, theme.scale(34)) + theme.scale(10)
        chip_center_y = row2_y + chip_height // 2
        self.page.coords(self._source_label, margin, chip_center_y)
        cursor = margin + theme.scale(40)
        for chip, window in zip(self._chips, self._chip_windows):
            self.page.coords(window, cursor, row2_y)
            cursor += chip.winfo_reqwidth() + theme.scale(8)
        batch_width = self.btn_batch.winfo_reqwidth()
        self.page.coords(
            self._batch_window,
            width - margin - batch_width,
            row2_y + (chip_height - self.btn_batch.winfo_reqheight()) // 2,
        )

        # ---- 表格 ----
        table_y = row2_y + chip_height + theme.scale(12)
        table_width = width - margin * 2
        table_height = max(theme.scale(120), height - table_y - margin)
        self.page.coords(self._table_window, margin, table_y)
        self.page.itemconfigure(self._table_window, width=table_width, height=table_height)

        # ---- 页脚提示 ----
        self.footer.coords(self._footer_hint, self.footer.winfo_width() - theme.scale(16), self.footer_height // 2)
        self.footer.coords(self._status_window, theme.scale(16), self.footer_height // 2)
        try:
            # StatusText 是普通 Label（不能真透明），用页脚磨砂底的平均色让它融进去
            self.status.configure(bg=self.footer.average_hex())
        except Exception:
            pass

    @property
    def footer_height(self) -> int:
        return max(1, self.footer.winfo_height())

    # -------------------------------------------------------------- 截图
    def settle(self, milliseconds: int = 450) -> None:
        deadline = time.time() + milliseconds / 1000.0
        while time.time() < deadline:
            self.root.update_idletasks()
            self.root.update()
            time.sleep(0.02)

    def capture(self, path: Path) -> Image.Image:
        self.root.attributes("-topmost", True)
        self.root.lift()
        self.root.update()
        self.settle(500)
        origin_x = self._backdrop_label.winfo_rootx()
        origin_y = self._backdrop_label.winfo_rooty()
        width = self.root.winfo_width()
        height = self.root.winfo_height()
        image = ImageGrab.grab(bbox=(origin_x, origin_y, origin_x + width, origin_y + height))
        path.parent.mkdir(parents=True, exist_ok=True)
        image.save(path)
        print(f"[shot] {path.relative_to(ROOT)}  {image.size[0]}x{image.size[1]}")
        return image

    # -------------------------------------------------------------- 自测
    def run_interaction_tests(self) -> list[tuple[str, bool, str]]:
        results: list[tuple[str, bool, str]] = []
        canvas = self.table.canvas()
        header = self.table._header_h
        row_h = self.table._row_h

        def row_y(index: int) -> int:
            return int(header + index * row_h + row_h // 2 - self.table._scroll)

        def game_x() -> int:
            columns = self.table._cols
            column = columns[2]
            return column["x"] + theme.scale(30)

        def check(name: str, condition: bool, detail: str = "") -> None:
            results.append((name, bool(condition), detail))

        # event_generate 默认时间戳相同，Tk 会把相邻两次点击当成双击；显式给 time 才可靠
        clock = [5000]

        def click(x: int, y: int, ctrl: bool = False, shift: bool = False) -> None:
            clock[0] += 1000
            sequence = "<Button-1>"
            if ctrl:
                sequence = "<Control-Button-1>"
            elif shift:
                sequence = "<Shift-Button-1>"
            release = sequence.replace("Button-1", "ButtonRelease-1")
            canvas.event_generate(sequence, x=x, y=y, time=clock[0])
            canvas.event_generate(release, x=x, y=y, time=clock[0] + 40)
            self.root.update()

        self.root.focus_force()
        canvas.focus_force()
        self.root.update()

        # 1) 单选
        click(game_x(), row_y(2))
        check("单选", self.table.selected_keys() == [self._current_rows[2]["key"]], str(self.table.selected_keys()))

        # 2) Ctrl 多选
        click(game_x(), row_y(5), ctrl=True)
        check("Ctrl 多选", len(self.table.selected_keys()) == 2, str(len(self.table.selected_keys())))

        # 3) Shift 连选（锚点是第 5 行）
        click(game_x(), row_y(8), shift=True)
        check("Shift 连选", len(self.table.selected_keys()) == 4, str(len(self.table.selected_keys())))

        # 4) Ctrl+A
        canvas.event_generate("<Control-a>")
        self.root.update()
        check("Ctrl+A 全选", len(self.table.selected_keys()) == 40, str(len(self.table.selected_keys())))

        # 5) 方向键 / Home / End
        canvas.event_generate("<Down>")
        self.root.update()
        down_keys = self.table.selected_keys()
        check("方向键 Down", len(down_keys) == 1, str(down_keys))
        canvas.event_generate("<End>")
        self.root.update()
        check("End 到末行", self.table.selected_keys() == [self._current_rows[-1]["key"]], str(self.table.selected_keys()))
        canvas.event_generate("<Home>")
        self.root.update()
        check("Home 到首行", self.table.selected_keys() == [self._current_rows[0]["key"]], str(self.table.selected_keys()))

        # 6) 表头排序（点两次切升降序）
        column = self.table._cols[2]
        header_x = column["x"] + column["w"] // 2
        click(header_x, header // 2)
        first_sort = self.table.sort_indicator()
        click(header_x, header // 2)
        second_sort = self.table.sort_indicator()
        check("表头排序", first_sort == ("game", False) and second_sort == ("game", True), f"{first_sort} -> {second_sort}")

        # 7) 操作胶囊按钮
        pill = self.table._pill_boxes.get(self._current_rows[0]["key"])
        if pill is None:
            for key in self.table._pill_boxes:
                pill = self.table._pill_boxes[key]
                break
        if pill is not None:
            x0, y0, x1, y1 = pill["box"]
            before = len(self.action_events)
            click((x0 + x1) // 2, (y0 + y1) // 2)
            check("点操作胶囊", len(self.action_events) > before, str(self.action_events[-1:]))
        else:
            check("点操作胶囊", False, "没有可见的胶囊按钮")

        # 8) 双击 → on_activate（Tk 不允许 event_generate 合成 Double-Button，改为
        #    确认绑定存在后直接调用绑定处理器，等价于真实双击到达的回调路径）
        before = len(self.activate_events)
        binding = canvas.bind("<Double-Button-1>")
        fake_event = type("FakeEvent", (), {"x": game_x(), "y": row_y(3), "state": 0})()
        if binding:
            self.table._on_double_click(fake_event)
        self.root.update()
        check("双击行", bool(binding) and len(self.activate_events) > before, str(self.activate_events[-1:]))

        # 9) 滚轮（平滑滚动）
        canvas.event_generate("<MouseWheel>", x=game_x(), y=row_y(5), delta=-240)
        self.settle(450)
        check("滚轮滚动", self.table._scroll > 0, f"scroll={self.table._scroll:.0f}")
        # 复位
        self.table._target_scroll = 0
        self.table._scroll = 0
        self.table._redraw()

        # 10) clear_selection
        self.table.clear_selection()
        self.root.update()
        check("clear_selection", self.table.selected_keys() == [], str(self.table.selected_keys()))

        passed = sum(1 for _, ok, _ in results if ok)
        print(f"[interaction] {passed}/{len(results)} 项通过")
        for name, ok, detail in results:
            print(f"    {'PASS' if ok else 'FAIL'}  {name}  {detail}")
        return results

    # -------------------------------------------------------------- 截图流程
    def run(self) -> None:
        print("[check] 导入 flingmgr.background/icons/widgets/canvastable 未创建 Tk 窗口")
        self.root.update()
        self.settle(700)

        # 交互自测
        try:
            self.run_interaction_tests()
        except Exception as exc:
            print(f"[interaction] 自测异常（截图流程继续）：{exc!r}")

        # 复位到正常状态：按原始顺序、选中一行、悬浮一行
        self.table._sort_key = None
        self.table._sort_desc = False
        self._current_rows = make_rows(40)
        self.table.set_rows(self._current_rows)
        canvas = self.table.canvas()
        row_h = self.table._row_h
        header = self.table._header_h
        game_x = self.table._cols[2]["x"] + theme.scale(30)
        select_y = int(header + 2 * row_h + row_h // 2)
        canvas.event_generate("<Button-1>", x=game_x, y=select_y)
        canvas.event_generate("<ButtonRelease-1>", x=game_x, y=select_y)
        self.root.update()
        # 让第 6 行悬浮高亮（截图前把 tooltip 收起来，别挡住列表）
        hover_y = int(header + 5 * row_h + row_h // 2)
        canvas.event_generate("<Motion>", x=game_x, y=hover_y)
        self.settle(600)
        self.table._cancel_tooltip()
        self.table._tooltip.hide()
        self.settle(120)

        main_shot = self.capture(SHOTS / "preview_widgets.png")
        self._report_row_transparency(main_shot)

        # 空表截图
        self.table.set_rows([])
        self._set_status("空列表：没有找到匹配的游戏")
        self.settle(400)
        self.capture(SHOTS / "preview_widgets_empty.png")

        # 800 行性能
        rows_800 = self._make_many_rows(800)
        self.table.set_rows(rows_800)
        set_rows_ms = self.table.last_set_rows_ms
        self.root.update()
        redraw_times = []
        max_scroll = max(1.0, self.table._content_h - self.table._body_height())
        for step in range(20):
            self.table._scroll = max_scroll * step / 19.0
            self.table._target_scroll = self.table._scroll
            self.table._redraw()
            redraw_times.append(self.table.last_redraw_ms)
        self.table._scroll = max_scroll * 0.35
        self.table._target_scroll = self.table._scroll
        self.table._redraw()
        self.root.update()
        visible_rows = max(0, self.table._visible_last - self.table._visible_first)
        print(
            f"[perf] set_rows(800): {set_rows_ms:.1f}ms | 重绘 20 帧: "
            f"avg {sum(redraw_times) / len(redraw_times):.1f}ms, "
            f"max {max(redraw_times):.1f}ms, min {min(redraw_times):.1f}ms | 可见 {visible_rows} 行"
        )
        self._set_status(f"800 行性能：set_rows {set_rows_ms:.0f}ms · 每帧重绘 avg {sum(redraw_times)/len(redraw_times):.0f}ms")
        self.settle(400)
        self.capture(SHOTS / "preview_widgets_800.png")

        # 恢复 40 行并切换到 1600x900
        self.table.set_rows(make_rows(40))
        self._current_rows = make_rows(40)
        self._set_status("已扫描 4 个已安装游戏 · 匹配 40 个修改器")
        self.root.geometry("1600x900+90+60")
        self.settle(900)
        self._layout_page()
        self.settle(500)
        self.capture(SHOTS / "preview_widgets_wide.png")

        # 图标墙
        sheet = icons.render_sheet(cell=theme.scale(76), columns=6)
        icon_sheet_path = SHOTS / "preview_icons.png"
        sheet.save(icon_sheet_path)
        print(f"[shot] {icon_sheet_path.relative_to(ROOT)}  {sheet.size[0]}x{sheet.size[1]}")

        print("[done] 预览图全部生成")
        self.root.after(200, self.root.destroy)

    def _make_many_rows(self, count: int) -> list[dict]:
        return make_rows(count)

    def _report_row_transparency(self, image: Image.Image) -> None:
        """统计列表区域亮度起伏：证明行是半透明、壁纸透出来了（纯色 Treeview 会接近 0）。"""
        try:
            origin_x = self._backdrop_label.winfo_rootx()
            origin_y = self._backdrop_label.winfo_rooty()
            canvas = self.table.canvas()
            left = canvas.winfo_rootx() - origin_x + self.table._cols[2]["x"] + theme.scale(20)
            top = canvas.winfo_rooty() - origin_y + self.table._header_h + theme.scale(20)
            width = max(8, self.table._cols[2]["w"] - theme.scale(40))
            height = max(8, min(
                canvas.winfo_height() - self.table._header_h - theme.scale(30),
                self.table._row_h * 10,
            ))
            region = image.crop((left, top, left + width, top + height))
            small = region.resize((24, 24), Image.BOX)
            try:  # Pillow 13+ 推荐 get_flattened_data
                pixels = list(small.get_flattened_data())
            except AttributeError:
                pixels = list(small.getdata())
            if pixels and isinstance(pixels[0], (int, float)):  # 灰度图兜底
                pixels = [(value, value, value) for value in pixels]
            luminance = [0.299 * r + 0.587 * g + 0.114 * b for r, g, b in pixels]
            print(
                f"[contrast] 列表行区域亮度（24x24 块均值）："
                f"min {min(luminance):.0f} / max {max(luminance):.0f} / 起伏 {max(luminance) - min(luminance):.0f}"
            )
        except Exception as exc:  # pragma: no cover
            print(f"[contrast] 统计失败：{exc}")


def main() -> int:
    tkinter_module = __import__("tkinter")
    if tkinter_module._default_root is not None:  # noqa: SLF001
        print("[warn] 导入后已存在 Tk 根窗口，不符合「导入不建窗」要求")
    else:
        print("[check] 导入库模块后没有创建 Tk 根窗口（符合要求）")

    root = tk.Tk()
    app = PreviewApp(root)
    app.run()
    root.mainloop()
    print("[ok] 全部完成")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
