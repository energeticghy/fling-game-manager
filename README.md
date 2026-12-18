# 风灵月影、小幸游戏管理器 v2.1.0

自动扫描本机 **Steam / Epic / GOG** 游戏 → 同时匹配 **风灵月影**（flingtrainer.com）与 **小幸修改器**（xiaoxingjie.com）→ 一键下载、启动、检查更新，并把英文游戏名显示成中文。

![主界面](shots/final_main_v210.png)

## 功能

- **启动自动同步（v2.1）**：每次打开程序后台扫描新安装的游戏、重新同步风灵月影 / 小幸 目录、
  检查已装修改器是否有新版、刷新 GOG Galaxy 库；结果汇总在底部状态栏
- **软件更新检测（v2.1）**：到 [GitHub 仓库](https://github.com/energeticghy/fling-game-manager) 的
  `version.json` / Releases 检查新版本，弹窗说明更新内容并支持一键下载安装

- **两个修改器来源**：风灵月影 768 个修改器 + 小幸 57 个中文游戏修改器，界面里用「来源」列区分，可单独开关
- **只扫三个平台**：Steam / Epic / GOG（2.x 起移除微软商店 / EA / Ubisoft / 战网，因为会有BUG，所以暂时下线）
- **库内游戏（含未安装）**：读取 GOG Galaxy 本地数据库，实测本机一次列出 1063 个库内游戏
  （Steam 450 / Epic 579 / GOG 34），其中 122 个能匹配到修改器
- **官方中文名**：内置 716 条译名词典 + 自动读取 Steam 客户端本地 `appcache\appinfo.vdf`
  的官方简中名（离线、瞬间完成），例如 `Phantom Blade Zero → 影之刃零`
- **一键下载 / 更新 / 启动**：风灵月影直链下载（带 Cloudflare cookie/Referer），
  小幸优先 MediaFire，纯网盘条目会提示手动下载；启动默认无窗口、不闪黑框
- **更新检查**：比对站点最新版本，行内直接「一键更新」；支持批量更新
- **界面**：壁纸 + 磨砂半透明面板 + 自绘半透明列表（壁纸能透过行），高 DPI 自适应；
  **启动不创建控制台窗口**（windowed 打包）；v2.1 换新图标并加大四周留白
- **便携模式**：配置 / 已下载修改器 / 缓存 / 日志都在程序目录，不写 AppData

## 截图

| 所有游戏（含未安装） | 小幸修改器详情 |
| --- | --- |
| ![所有游戏](shots/library_real.png) | ![详情](shots/dialog_detail_xiaoxing.png) |

## 快速开始

- **安装版**：运行 `dist/installer/FlingGameManager-Setup-v2.1.0.exe`（默认装到 `C:\FLYYGLQ`，
  老版本会原地升级，配置与已下载修改器保留）
- **便携版**：`dist/FlingGameManager/` 整个文件夹拷走即可用
- **源码方式**：`python main.py`（需要 Python 3.10+ 与 `requests beautifulsoup4 lxml pillow`），
  或双击 `启动.bat`

命令行：

```bat
python main.py                        :: 图形界面
python main.py --console scan         :: 扫描并打印匹配结果
python main.py --console catalog 只狼  :: 搜索修改器库
python main.py --console install "Cyberpunk 2077"
python main.py --console check --update
```

## 打包

```bat
build_exe.bat        :: PyInstaller 单目录 + 无控制台（FlingGameManager.spec）
build_installer.bat  :: Inno Setup 生成安装包（installer/FlingGameManager.iss）
```

## 自检与测试

```bat
python tools/verify.py             :: 目录 / 配置 / 译名 / 目录抓取 / 匹配
python tools/verify.py --scan      :: 额外真实扫描
python tools/test_matcher.py       :: 匹配回归（29 个用例，含防误配）
python tools/test_scanners.py      :: 扫描器自测
python tools/test_fling.py         :: 风灵月影数据源自测（含 sha256 校验）
python tools/test_xiaoxing.py      :: 小幸数据源自测
python tools/gui_smoke.py --real   :: 真实建窗并截四个标签页
```

## 目录结构

```
fling-gm-src/
├─ main.py                 入口（GUI / CLI）
├─ flingmgr/
│  ├─ app.py               控制器：扫描 + 匹配 + 状态
│  ├─ ui.py                主窗口与对话框
│  ├─ matcher.py           匹配（带索引，1064 游戏 0.6s）
│  ├─ steam_appinfo.py     Steam 本地 appinfo.vdf 官方中文名
│  ├─ library.py           GOG Galaxy 库内游戏
│  ├─ scanners/            steam / epic / gog / manual / all
│  ├─ fling/               风灵月影站点（http + source）
│  ├─ xiaoxing/            小幸站点（http + source）
│  ├─ trainers.py          下载 / 安装 / 启动 / 更新检查
│  ├─ background.py        壁纸与磨砂面板
│  ├─ canvastable.py       自绘半透明列表
│  ├─ widgets.py           标签栏 / 胶囊按钮 / 搜索框 / 卡片
│  ├─ icons.py             自绘状态图标
│  └─ models.py / config.py / paths.py / cache.py / localization.py / theme.py
├─ data/                   内置译名词典、壁纸、图标
├─ tools/                  自检与测试脚本
└─ installer/              Inno Setup 安装脚本
```

## 软件更新

- 仓库里的 [`version.json`](version.json) 是更新数据源：`version` / `release_date` / `notes` / `download_url`
- 客户端检查顺序：`raw.githubusercontent.com` → `cdn.jsdelivr.net` → GitHub Releases API
- 发新版流程：改版本号 → 打包 → 建 GitHub Release 并上传 `FlingGameManager-Setup-vX.Y.Z.exe` → 更新 `version.json` 并推送

## 数据来源与免责声明

- 修改器目录：公开站点 [flingtrainer.com](https://flingtrainer.com) 与 [xiaoxingjie.com](https://www.xiaoxingjie.com)；
- 中文名：内置人工词典 + Steam 客户端本地缓存（不联网、不上传任何数据）；
- 本工具只读取本地游戏清单并下载公开的修改器，**不修改游戏文件**；
- 修改器版权归原作者（FLiNG / 小幸）所有，仅供个人学习研究使用，请支持正版游戏。
