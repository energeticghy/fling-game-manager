"""扫描层：Steam / Epic / GOG 已安装游戏 + 自定义目录 + GOG Galaxy 库内游戏。

每个平台模块都提供 ``scan(config, progress=None) -> (list[Game], list[str])``；
``all.scan_installed`` 负责聚合、去重、排序。GOG Galaxy 库内的未安装游戏在
``flingmgr.library`` 里处理。
"""

from __future__ import annotations

__all__ = ["all", "base", "epic", "gog", "manual", "steam"]
