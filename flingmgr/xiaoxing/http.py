"""小幸修改器来源的 HTTP 基础设施。

统一提供：真实浏览器 UA、Accept-Language、代理、超时、重试与请求限速。
所有网络访问都经过 ``HttpClient``，便于集中控制，也便于 UI 离线时快速失败。
"""

from __future__ import annotations

import time
from typing import Any

import requests

from ..config import Config
from ..logging_setup import get_logger

LOG = get_logger("flingmgr.xiaoxing.http")

SITE_ROOT = "https://www.xiaoxingjie.com"

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)
ACCEPT_LANGUAGE = "zh-CN,zh;q=0.9,en;q=0.8"
ACCEPT = (
    "text/html,application/xhtml+xml,application/xml;q=0.9,"
    "application/json;q=0.9,image/avif,image/webp,*/*;q=0.8"
)

# 这些状态码值得重试（429 限流、5xx 临时故障、部分 CDN 的 520/521/522/524）
_RETRY_STATUS = {408, 425, 429, 500, 502, 503, 504, 520, 521, 522, 524}


class HttpClient:
    """一个带 UA / 代理 / 超时 / 重试 / 限速的 requests.Session 包装。"""

    def __init__(self, config: Config | None = None):
        self.config = config or Config()
        self.session = requests.Session()
        self.session.headers.update(
            {
                "User-Agent": USER_AGENT,
                "Accept": ACCEPT,
                "Accept-Language": ACCEPT_LANGUAGE,
                "Cache-Control": "no-cache",
            }
        )
        proxies = self.config.proxy_map()
        # 注意：requests 会优先用环境/系统代理覆盖 session.proxies，
        # 所以这里保存下来，请求时按请求级 proxies 传入才能真正生效。
        self.proxies = dict(proxies) if proxies else None
        if self.proxies:
            LOG.info("小幸源启用自定义代理：%s", str(self.config.get("proxy") or "").split("@")[-1])
        try:
            self.timeout = max(5.0, float(self.config.request_timeout or 30))
        except (TypeError, ValueError):
            self.timeout = 30.0
        try:
            self.delay = max(0.0, float(self.config.request_delay_ms or 0) / 1000.0)
        except (TypeError, ValueError):
            self.delay = 0.0
        self._last_ts = 0.0

    # ---- 限速 -----------------------------------------------------
    def _wait_turn(self) -> None:
        if self.delay <= 0:
            return
        wait = self.delay - (time.monotonic() - self._last_ts)
        if wait > 0:
            time.sleep(wait)

    # ---- 请求 -----------------------------------------------------
    def get(
        self,
        url: str,
        *,
        retries: int = 3,
        timeout: float | None = None,
        stream: bool = False,
        headers: dict[str, str] | None = None,
        **kwargs: Any,
    ) -> requests.Response:
        """GET 一个 URL。失败重试，最终仍失败则抛出 requests 异常。"""
        timeout = timeout or self.timeout
        retries = max(1, int(retries))
        if self.proxies and "proxies" not in kwargs:
            # 请求级 proxies 优先级最高，能覆盖系统代理
            kwargs["proxies"] = self.proxies
        last_exc: Exception | None = None
        for attempt in range(1, retries + 1):
            self._wait_turn()
            try:
                self._last_ts = time.monotonic()
                resp = self.session.get(
                    url, timeout=timeout, stream=stream, headers=headers, **kwargs
                )
            except requests.RequestException as exc:
                last_exc = exc
                if attempt < retries:
                    LOG.warning(
                        "小幸源请求失败（%d/%d）%s：%s，稍后重试", attempt, retries, url, exc
                    )
                    time.sleep(0.6 * attempt)
                    continue
                raise
            if resp.status_code in _RETRY_STATUS and attempt < retries:
                LOG.warning(
                    "小幸源请求返回 HTTP %d（%d/%d）%s，稍后重试",
                    resp.status_code,
                    attempt,
                    retries,
                    url,
                )
                resp.close()
                time.sleep(0.6 * attempt)
                continue
            return resp
        if last_exc is not None:  # pragma: no cover - 逻辑兜底
            raise last_exc
        raise RuntimeError(f"请求失败：{url}")  # pragma: no cover

    def get_text(self, url: str, *, encoding: str | None = None, **kwargs: Any) -> str:
        resp = self.get(url, **kwargs)
        if encoding:
            resp.encoding = encoding
        elif not resp.encoding or resp.encoding.lower() in ("iso-8859-1", "ascii"):
            resp.encoding = resp.apparent_encoding or "utf-8"
        text = resp.text
        resp.close()
        return text

    def get_json(self, url: str, **kwargs: Any) -> Any:
        resp = self.get(url, **kwargs)
        try:
            return resp.json()
        finally:
            resp.close()

    def close(self) -> None:
        try:
            self.session.close()
        except Exception:  # pragma: no cover - 关会话失败无所谓
            pass

    def __enter__(self) -> "HttpClient":
        return self

    def __exit__(self, *exc_info: Any) -> None:
        self.close()
