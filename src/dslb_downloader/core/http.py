"""轻量 HTTP 客户端（纯标准库）：供来源适配器/后端取种使用。

支持显式代理、超时、gzip/deflate、响应体上限；不落盘原始网页。
proxy 语义：字符串 → http/https 都用该代理；"" → 不走代理（含环境变量）；None → 用系统/环境默认。
"""
from __future__ import annotations

import gzip
import json
import re
import time
import urllib.error
import urllib.request
import zlib
from dataclasses import dataclass
from typing import Any, Mapping
from urllib.parse import urlsplit, urlunsplit

from .redact import redact_url

DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"
)
DEFAULT_MAX_BYTES = 64 * 1024 * 1024
_CHARSET_RE = re.compile(r"(?i)charset\s*=\s*[\"']?([A-Za-z0-9._-]+)")


class HttpError(RuntimeError):
    def __init__(self, message: str, *, status: int | None = None, url: str = ""):
        self.status = status
        self.url = url
        super().__init__(message)


@dataclass
class HttpResponse:
    status: int
    url: str
    headers: dict[str, str]
    body: bytes

    @property
    def encoding(self) -> str:
        content_type = self.headers.get("content-type", "")
        match = _CHARSET_RE.search(content_type)
        if match:
            return match.group(1)
        if self.body.startswith(b"\xef\xbb\xbf"):
            return "utf-8-sig"
        return "utf-8"

    @property
    def text(self) -> str:
        return self.body.decode(self.encoding, errors="replace")

    def json(self) -> Any:
        text = self.text.lstrip("\ufeff")
        return json.loads(text)


def _safe_url(url: str) -> str:
    try:
        return redact_url(url)
    except Exception:
        return "<url>"


def _decompress_limited(data: bytes, encoding: str, limit: int) -> bytes:
    """有输出上限的 gzip/deflate 解压；超过 limit 立即报错，防压缩炸弹撑爆内存。"""
    enc = (encoding or "").lower().strip()
    if enc == "gzip":
        attempts = [16 + zlib.MAX_WBITS]
    elif enc == "deflate":
        attempts = [zlib.MAX_WBITS, -zlib.MAX_WBITS]
    else:
        return data
    last_error: Exception | None = None
    for wbits in attempts:
        dec = zlib.decompressobj(wbits)
        try:
            out = dec.decompress(data, limit + 1)
            if len(out) > limit or dec.unconsumed_tail:
                raise HttpError(f"解压后响应超过大小上限 {limit} 字节")
            tail = dec.flush(limit + 1 - len(out))
            if len(out) + len(tail) > limit:
                raise HttpError(f"解压后响应超过大小上限 {limit} 字节")
            return out + tail
        except zlib.error as exc:
            last_error = exc
            continue
    raise HttpError(f"响应解压失败: {last_error}")


class HttpClient:
    def __init__(
        self,
        *,
        proxy: str | None = None,
        timeout: float = 30.0,
        user_agent: str = DEFAULT_USER_AGENT,
        max_bytes: int = DEFAULT_MAX_BYTES,
    ):
        self.proxy = proxy
        self.timeout = float(timeout)
        self.user_agent = user_agent
        self.max_bytes = int(max_bytes)
        self._opener: urllib.request.OpenerDirector | None = None

    def _get_opener(self) -> urllib.request.OpenerDirector:
        if self._opener is None:
            handlers: list[Any] = []
            if self.proxy == "":
                handlers.append(urllib.request.ProxyHandler({}))
            elif self.proxy:
                handlers.append(
                    urllib.request.ProxyHandler({"http": self.proxy, "https": self.proxy})
                )
            # proxy is None → 默认使用环境/系统代理
            handlers.append(urllib.request.HTTPCookieProcessor())
            self._opener = urllib.request.build_opener(*handlers)
        return self._opener

    def get(
        self,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        timeout: float | None = None,
        max_bytes: int | None = None,
    ) -> HttpResponse:
        target = str(url or "").strip()
        scheme = urlsplit(target).scheme.lower()
        if scheme not in ("http", "https"):
            raise HttpError(f"不支持的 URL 协议: {scheme or '(空)'}", url=target)
        request_headers = {
            "User-Agent": self.user_agent,
            "Accept": "*/*",
            "Accept-Encoding": "gzip, deflate",
        }
        if headers:
            request_headers.update({str(k): str(v) for k, v in headers.items()})
        request = urllib.request.Request(target, headers=request_headers, method="GET")
        limit = self.max_bytes if max_bytes is None else int(max_bytes)
        try:
            with self._get_opener().open(
                request, timeout=self.timeout if timeout is None else float(timeout)
            ) as response:
                status = int(getattr(response, "status", 200) or 200)
                body = response.read(limit + 1)
                final_url = response.geturl() or target
                response_headers = {
                    str(k).lower(): str(v) for k, v in response.headers.items()
                }
        except urllib.error.HTTPError as exc:
            raise HttpError(
                f"HTTP {exc.code} {exc.reason}: {_safe_url(target)}", status=int(exc.code), url=target
            ) from exc
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
            raise HttpError(f"请求失败: {exc} ({_safe_url(target)})", url=target) from exc
        if len(body) > limit:
            raise HttpError(
                f"响应超过大小上限 {limit} 字节: {_safe_url(target)}", url=target
            )
        encoding = response_headers.get("content-encoding", "").lower().strip()
        try:
            if encoding in ("gzip", "deflate"):
                body = _decompress_limited(body, encoding, limit)
        except HttpError as exc:
            raise HttpError(f"{exc} ({_safe_url(target)})", url=target) from exc
        return HttpResponse(
            status=status, url=final_url, headers=response_headers, body=body
        )


def _unused(url: str) -> str:  # pragma: no cover - 保留给未来请求构造
    return urlunsplit(urlsplit(url))


__all__ = [
    "DEFAULT_USER_AGENT",
    "DEFAULT_MAX_BYTES",
    "HttpError",
    "HttpResponse",
    "HttpClient",
]
