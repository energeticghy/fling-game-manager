"""风灵月影站点 HTTP 层：浏览器会话、UA、代理、超时、限速、重试、Referer/Cookie。

站点 flingtrainer.com 由 Cloudflare 保护，实测：
- 非浏览器 UA（如 python-requests）直接返回 403「Attention Required」HTML；
- 详情页 -> 同一 Session 拿到的 Cloudflare cookie -> 带 ``Referer`` 请求
  ``/downloads/<token>`` 才能拿到文件；
- 偶发会出现 ``cf-mitigated`` / 挑战页，这里会重建会话、补一次首页 cookie 后重试。

对外只暴露 :class:`HttpClient` 与 :class:`HttpError`；业务层（source.py）不直接
接触 requests。
"""

from __future__ import annotations

import hashlib
import random
import re
import time
from pathlib import Path
from typing import Any, Callable

import requests

from ..logging_setup import get_logger

BASE_URL = "https://flingtrainer.com"

# 真实 Chrome（Windows 11）UA：站点按 UA 做 WAF 拦截，必须是浏览器 UA。
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

# 注意：不要声明 br，标准 requests 没装 brotli 时不会解压，会把压缩字节当文件写盘。
BROWSER_HEADERS = {
    "User-Agent": USER_AGENT,
    "Accept": (
        "text/html,application/xhtml+xml,application/xml;q=0.9,"
        "image/avif,image/webp,*/*;q=0.8"
    ),
    "Accept-Language": "en-US,en;q=0.9,zh-CN;q=0.8,zh;q=0.7",
    "Accept-Encoding": "gzip, deflate",
    "Cache-Control": "no-cache",
    "Pragma": "no-cache",
    "Upgrade-Insecure-Requests": "1",
    "Sec-Fetch-Dest": "document",
    "Sec-Fetch-Mode": "navigate",
    "Sec-Fetch-Site": "same-origin",
    "Sec-Fetch-User": "?1",
}

# Cloudflare 挑战页 / WAF 页的特征（用于把「看起来 200 的 HTML」识别成拦截）。
# 注意：正常页面里也可能出现 "challenge-platform"（Turnstile 脚本），不能单凭它判定。
CHALLENGE_MARKERS = (
    "__cf_chl",
    "Just a moment",
    "Attention Required",
    "cf-error-details",
    "Enable JavaScript and cookies to continue",
)

MAX_ATTEMPTS = 3
CHUNK_SIZE = 64 * 1024


class HttpError(RuntimeError):
    """一次 HTTP 操作最终失败；``str(exc)`` 是可直接展示给用户的中文说明。"""

    def __init__(
        self,
        message: str,
        *,
        url: str = "",
        status: int = 0,
        kind: str = "http",
        snippet: str = "",
        headers: dict[str, str] | None = None,
    ):
        super().__init__(message)
        self.url = url
        self.status = int(status or 0)
        self.kind = kind  # network / http / challenge / download
        self.snippet = (snippet or "")[:400]
        self.headers = dict(headers or {})

    def summary(self) -> str:
        """给日志用的单行摘要（状态码 + 响应头子集 + body 片段）。"""
        interesting = {
            k: v
            for k, v in self.headers.items()
            if k.lower()
            in (
                "server",
                "cf-ray",
                "cf-mitigated",
                "content-type",
                "content-length",
                "content-encoding",
                "location",
            )
        }
        parts = [f"kind={self.kind}", f"status={self.status}", f"url={self.url}"]
        if interesting:
            parts.append(f"headers={interesting}")
        if self.snippet:
            parts.append(f"body={self.snippet[:200]!r}")
        return " | ".join(parts)


def looks_like_challenge(html_text: str) -> bool:
    """HTML 文本是否是 Cloudflare 挑战 / WAF 拦截页。"""
    low = (html_text or "")[:6000]
    return any(marker in low for marker in CHALLENGE_MARKERS)


def response_snippet(resp: requests.Response, limit: int = 400) -> str:
    """安全地取响应前几百字节做诊断（不破坏普通响应）。"""
    text = ""
    try:
        if getattr(resp, "_content_consumed", False):
            text = resp.text or ""
        else:
            raw = getattr(resp, "raw", None)
            if raw is not None:
                data = raw.read(limit, decode_content=True)
                text = data.decode("utf-8", "replace")
    except Exception:
        try:
            text = resp.text or ""
        except Exception:
            text = ""
    return re.sub(r"\s+", " ", text or "").strip()[:limit]


def _is_challenge_response(resp: requests.Response) -> bool:
    if resp.status_code in (403, 429, 503):
        return True
    if resp.headers.get("cf-mitigated"):
        return True
    return False


class HttpClient:
    """带代理 / 限速 / 重试 / Cloudflare 处理的浏览器会话。"""

    def __init__(self, config: Any = None):
        self.config = config
        self.log = get_logger("fling.http")
        self._last_request = 0.0
        self.delay = self._interval()
        self.session = self._build_session()

    # ---- 会话 -----------------------------------------------------
    def _build_session(self) -> requests.Session:
        session = requests.Session()
        session.headers.update(BROWSER_HEADERS)
        proxies = None
        if self.config is not None:
            try:
                proxies = self.config.proxy_map()
            except Exception:  # 配置异常不能影响下载
                proxies = None
        if proxies:
            session.proxies.update(proxies)
        return session

    def _interval(self) -> float:
        default = 0.12
        if self.config is None:
            return default
        try:
            ms = float(self.config.get("request_delay_ms", default * 1000) or 0)
        except (TypeError, ValueError):
            return default
        return max(0.0, ms / 1000.0)

    def _timeout(self, which: str = "request") -> float:
        default = 30.0 if which == "request" else 300.0
        if self.config is None:
            return default
        key = "request_timeout" if which == "request" else "download_timeout"
        try:
            value = float(self.config.get(key, default) or default)
        except (TypeError, ValueError):
            value = default
        return value if value > 0 else default

    def _throttle(self) -> None:
        if self.delay <= 0:
            return
        elapsed = time.monotonic() - self._last_request
        if elapsed < self.delay:
            time.sleep(self.delay - elapsed)
        self._last_request = time.monotonic()

    def reset(self) -> None:
        """丢弃当前 cookie，换一个新会话。"""
        try:
            self.session.close()
        except Exception:
            pass
        self.session = self._build_session()

    def close(self) -> None:
        try:
            self.session.close()
        except Exception:
            pass

    def __enter__(self) -> "HttpClient":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    def _bootstrap(self) -> None:
        """先访问一次首页拿到 Cloudflare cookie（失败也无所谓，后续还会重试）。"""
        try:
            self._throttle()
            self.session.get(BASE_URL, timeout=self._timeout(), allow_redirects=True)
        except requests.RequestException as exc:
            self.log.debug("预取首页 cookie 失败（忽略）：%s", exc)

    # ---- 请求 -----------------------------------------------------
    def _challenge_error(
        self, url: str, resp: requests.Response | None, snippet: str
    ) -> HttpError:
        status = resp.status_code if resp is not None else 0
        headers = dict(resp.headers) if resp is not None else {}
        hint = ""
        if status == 403:
            hint = "（站点 Cloudflare 拦截，可能触发了频率限制）"
        return HttpError(
            f"被风灵月影站点反爬拦截（HTTP {status}）{hint}，已重试 {MAX_ATTEMPTS} 次仍失败：{url}",
            url=url,
            status=status,
            kind="challenge",
            snippet=snippet,
            headers=headers,
        )

    def request(
        self,
        url: str,
        *,
        method: str = "GET",
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        referer: str | None = None,
        stream: bool = False,
        timeout: float | None = None,
    ) -> requests.Response:
        """发一个请求，内部处理 UA/代理/限速/Cloudflare/瞬时错误重试。

        成功返回 Response（调用方负责 close/流式读取）；最终失败抛 :class:`HttpError`。
        """
        merged = dict(headers or {})
        if referer:
            merged.setdefault("Referer", referer)
        timeout = timeout or self._timeout()
        last_status = 0
        last_headers: dict[str, str] = {}
        last_snippet = ""

        for attempt in range(1, MAX_ATTEMPTS + 1):
            resp: requests.Response | None = None
            try:
                self._throttle()
                resp = self.session.request(
                    method,
                    url,
                    params=params,
                    headers=merged,
                    timeout=timeout,
                    stream=stream,
                    allow_redirects=True,
                )
            except requests.RequestException as exc:
                self.log.warning(
                    "请求失败（%d/%d）%s：%s", attempt, MAX_ATTEMPTS, url, exc
                )
                if attempt < MAX_ATTEMPTS:
                    time.sleep(0.5 * attempt + random.random() * 0.3)
                    self.reset()
                    continue
                raise HttpError(
                    f"网络请求失败（{exc.__class__.__name__}）：{url}",
                    url=url,
                    kind="network",
                ) from exc

            last_status = resp.status_code
            last_headers = dict(resp.headers)

            if _is_challenge_response(resp):
                last_snippet = response_snippet(resp)
                self.log.warning(
                    "被 Cloudflare 拦截（HTTP %s，第 %d/%d 次）%s：%s",
                    resp.status_code,
                    attempt,
                    MAX_ATTEMPTS,
                    url,
                    last_snippet[:160],
                )
                try:
                    resp.close()
                except Exception:
                    pass
                if attempt < MAX_ATTEMPTS:
                    time.sleep(0.8 * attempt + random.random() * 0.4)
                    self.reset()
                    self._bootstrap()
                    continue
                raise self._challenge_error(url, resp, last_snippet)

            if resp.status_code >= 500 and attempt < MAX_ATTEMPTS:
                last_snippet = response_snippet(resp)
                self.log.warning(
                    "服务端错误（HTTP %s，第 %d/%d 次）%s",
                    resp.status_code,
                    attempt,
                    MAX_ATTEMPTS,
                    url,
                )
                try:
                    resp.close()
                except Exception:
                    pass
                time.sleep(0.6 * attempt + random.random() * 0.3)
                self.reset()
                self._bootstrap()
                continue

            return resp

        raise HttpError(
            f"请求失败（HTTP {last_status}）：{url}",
            url=url,
            status=last_status,
            kind="http",
            snippet=last_snippet,
            headers=last_headers,
        )

    def get(self, url: str, **kwargs: Any) -> requests.Response:
        result = self.request(url, method="GET", **kwargs)
        return result

    # ---- 下载 -----------------------------------------------------
    def download_file(
        self,
        url: str,
        target: Path | str,
        *,
        referer: str | None = None,
        timeout: float | None = None,
        progress: Callable[[int, int], None] | None = None,
        chunk_size: int = CHUNK_SIZE,
        attempts: int = 2,
    ) -> dict[str, Any]:
        """流式下载到 ``target``，返回大小 / sha256 / 头部字节等。

        - 带 ``Referer``（详情页）复用同一 Session 的 Cloudflare cookie；
        - 请求 ``Accept-Encoding: identity``，避免 gzip 让 Content-Length 与真实
          文件大小不一致（站点对 exe 返回 gzip，声明长度是压缩后的大小）；
        - ``progress(done, total)`` 的 total 在无法预知时是 0（chunked 响应）；
        - 下载到 HTML（拦截页）会明确抛 :class:`HttpError` 而不是把网页当 exe 存盘。
        """
        target = Path(target)
        timeout = timeout or self._timeout("download")
        last_error: HttpError | None = None

        for attempt in range(1, attempts + 1):
            resp: requests.Response | None = None
            try:
                resp = self.request(
                    url,
                    referer=referer,
                    stream=True,
                    timeout=timeout,
                    headers={"Accept": "*/*", "Accept-Encoding": "identity"},
                )
                if resp.status_code not in (200, 206):
                    snippet = response_snippet(resp)
                    raise HttpError(
                        f"下载失败（HTTP {resp.status_code}）：{url}",
                        url=url,
                        status=resp.status_code,
                        kind="download",
                        snippet=snippet,
                        headers=dict(resp.headers),
                    )

                ctype = (resp.headers.get("Content-Type") or "").lower()
                if "text/html" in ctype or "application/xhtml" in ctype:
                    snippet = response_snippet(resp)
                    kind = "challenge" if looks_like_challenge(snippet) else "download"
                    message = (
                        f"下载被拦截：站点返回了网页而不是文件（HTTP {resp.status_code}）：{url}"
                    )
                    raise HttpError(
                        message,
                        url=url,
                        status=resp.status_code,
                        kind=kind,
                        snippet=snippet,
                        headers=dict(resp.headers),
                    )

                try:
                    total = int(resp.headers.get("Content-Length") or 0)
                except (TypeError, ValueError):
                    total = 0

                hasher = hashlib.sha256()
                done = 0
                head = b""
                target.parent.mkdir(parents=True, exist_ok=True)
                with open(target, "wb") as handle:
                    for chunk in resp.iter_content(chunk_size=chunk_size):
                        if not chunk:
                            continue
                        if not head:
                            head = chunk[:8]
                            probe = chunk[:512].lstrip().lower()
                            if probe.startswith(b"<!doctype") or probe.startswith(b"<html"):
                                snippet = chunk[:400].decode("utf-8", "replace")
                                kind = (
                                    "challenge"
                                    if looks_like_challenge(snippet)
                                    else "download"
                                )
                                raise HttpError(
                                    "下载被拦截：站点返回了 HTML 页面："
                                    + snippet[:120],
                                    url=url,
                                    status=resp.status_code,
                                    kind=kind,
                                    snippet=snippet,
                                    headers=dict(resp.headers),
                                )
                        handle.write(chunk)
                        hasher.update(chunk)
                        done += len(chunk)
                        if progress is not None:
                            try:
                                progress(done, total)
                            except Exception:  # UI 回调异常不能打断下载
                                pass

                if done <= 0:
                    raise HttpError(
                        f"下载到的文件为空：{url}",
                        url=url,
                        status=resp.status_code,
                        kind="download",
                    )

                return {
                    "size_bytes": done,
                    "sha256": hasher.hexdigest(),
                    "content_type": ctype,
                    "head": head,
                    "content_length": total,
                    "url": url,
                }
            except HttpError as exc:
                _unlink(target)
                last_error = exc
                if attempt < attempts and exc.kind in ("challenge", "download"):
                    self.log.warning(
                        "下载失败，准备重试（%d/%d）：%s", attempt, attempts, exc.summary()
                    )
                    time.sleep(0.8 * attempt)
                    self.reset()
                    self._bootstrap()
                    continue
                raise
            except requests.RequestException as exc:
                _unlink(target)
                last_error = HttpError(
                    f"下载中断（{exc.__class__.__name__}）：{url}",
                    url=url,
                    kind="network",
                )
                self.log.warning("下载出错（%d/%d）：%s", attempt, attempts, exc)
                if attempt < attempts:
                    time.sleep(0.8 * attempt)
                    self.reset()
                    continue
                raise last_error from exc
            finally:
                if resp is not None:
                    try:
                        resp.close()
                    except Exception:
                        pass

        if last_error is not None:
            raise last_error
        raise HttpError(f"下载失败：{url}", url=url, kind="download")


def _unlink(path: Path) -> None:
    try:
        if path.exists():
            path.unlink()
    except OSError:
        pass
