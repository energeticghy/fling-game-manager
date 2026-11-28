"""小幸修改器来源（xiaoxingjie.com）。

对外只暴露 4 个函数，与风灵月影来源保持同一套契约：

    from flingmgr.xiaoxing import catalog, detail, download, site_available

    entries = catalog()                  # list[TrainerEntry]，source == "xiaoxing"
    info = detail(entries[0])            # {"versions", "page_url", "features", "notes"}
    result = download(entries[0], dest)  # {"kind": "file"|"manual", ...}
"""

from __future__ import annotations

from .source import catalog, detail, download, site_available

__all__ = ["catalog", "detail", "download", "site_available"]
