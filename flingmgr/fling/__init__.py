"""风灵月影（flingtrainer.com）数据源。

对外 API（签名不可改，``flingmgr/trainers.py`` 与 ``flingmgr/ui.py`` 依赖）：

    from flingmgr.fling import catalog, detail, download, index_fetched

- :func:`catalog` 目录索引（缓存 ``cache/trainer_index.json``，兼容 v1.6.1 格式）
- :func:`detail` 详情页版本列表（带 ``cache/pages/`` 页缓存）
- :func:`download` 真实下载（Cloudflare 反爬：详情页 cookie + Referer）
- :func:`index_fetched` 缓存抓取日期 ``YYYY-MM-DD``

异常：业务错误 ``FlingSourceError``，HTTP/反爬错误 ``HttpError``（均继承
``RuntimeError``，``str(exc)`` 是中文说明，界面可直接展示）。
"""

from __future__ import annotations

from .http import BASE_URL, USER_AGENT, HttpClient, HttpError
from .source import (
    FlingSourceError,
    beautify_slug,
    catalog,
    clean_site_title,
    detail,
    download,
    index_fetched,
)

__all__ = [
    "BASE_URL",
    "USER_AGENT",
    "HttpClient",
    "HttpError",
    "FlingSourceError",
    "beautify_slug",
    "clean_site_title",
    "catalog",
    "detail",
    "download",
    "index_fetched",
]
