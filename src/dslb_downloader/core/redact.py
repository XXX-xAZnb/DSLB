"""日志/文本脱敏：URL 敏感参数、Authorization/Cookie、显式密钥。"""
from __future__ import annotations

import logging
import re
from typing import Iterable

# 明确按名字匹配的查询参数
SENSITIVE_QUERY_KEYS: frozenset[str] = frozenset(
    {
        "token",
        "access_token",
        "refresh_token",
        "id_token",
        "auth",
        "authorization",
        "key",
        "api_key",
        "apikey",
        "sig",
        "sign",
        "signature",
        "password",
        "passwd",
        "pwd",
        "session",
        "sessionid",
        "session_id",
        "cookie",
        "secret",
        "client_secret",
        "ticket",
        "code",
    }
)

_SUFFIX_RE = re.compile(
    r"(?i)(?:^|[_-])(?:token|secret|password|passwd|pwd|auth|authorization|"
    r"signature|sig|session|cookie|ticket|credential|key)$"
)
_HEADER_LINE_RE = re.compile(
    r"(?im)^(\s*(?:proxy-)?authorization\s*:\s*)(.+)$"
)
_COOKIE_LINE_RE = re.compile(r"(?im)^(\s*(?:set-)?cookie\s*:\s*)(.+)$")
_SCHEME_TOKEN_RE = re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]{6,}")
_KEY_VALUE_RE = re.compile(r"([A-Za-z0-9_.-]+)(\s*[=:]\s*)([^\s&;,]+)")
_URL_RE = re.compile(r"https?://[^\s'\"<>]+", re.IGNORECASE)
_ALWAYS_SAFE_CHARS = "-_.~"
_TRAILING_URL_PUNCT = ".,;:!?，。；：！？、"
_URL_CLOSERS = {")": "(", "]": "[", "}": "{", "）": "（", "】": "【", "》": "《", "」": "「"}


def _is_sensitive_key(name: str) -> bool:
    cleaned = str(name or "").strip().lower()
    if cleaned in SENSITIVE_QUERY_KEYS:
        return True
    return bool(_SUFFIX_RE.search(cleaned))


def redact_url(url: str) -> str:
    """脱敏 URL 里的敏感查询参数与 userinfo；其余部分保留。"""
    from urllib.parse import parse_qsl, quote, urlsplit, urlunsplit

    raw = str(url or "")
    if not raw:
        return raw
    if raw.lower().startswith("magnet:"):
        return raw
    try:
        parts = urlsplit(raw)
    except ValueError:
        return raw
    if not parts.scheme or not parts.netloc:
        return raw
    netloc = parts.netloc
    if parts.username is not None or parts.password is not None:
        host = parts.hostname or ""
        try:
            port = parts.port
        except ValueError:
            port = None
        hostport = host + (f":{port}" if port else "")
        netloc = f"***@{hostport}" if hostport else "***"
    pairs = parse_qsl(parts.query, keep_blank_values=True)
    rendered: list[str] = []
    for key, value in pairs:
        safe_key = quote(key, safe=_ALWAYS_SAFE_CHARS)
        if _is_sensitive_key(key):
            rendered.append(f"{safe_key}=***")
        else:
            rendered.append(f"{safe_key}={quote(value, safe=_ALWAYS_SAFE_CHARS)}")
    query = "&".join(rendered)
    return urlunsplit((parts.scheme, netloc, parts.path, query, ""))


def redact_text(text: object, *, secrets: Iterable[str] = ()) -> str:
    """脱敏任意文本中的密钥/头/查询参数。"""
    out = str(text or "")
    if not out:
        return out
    # 1) 显式密钥（长度 >= 4 才替换，避免误伤普通短词）
    for secret in sorted({str(s) for s in secrets if s and len(str(s)) >= 4}, key=len, reverse=True):
        out = out.replace(secret, "***")
    # 2) HTTP 头行
    out = _HEADER_LINE_RE.sub(r"\1***", out)
    out = _COOKIE_LINE_RE.sub(r"\1***", out)
    # 3) Bearer/Basic token
    out = _SCHEME_TOKEN_RE.sub(lambda m: f"{m.group(1)} ***", out)
    # 4) URL 内的敏感参数；不吞掉包裹 URL 的尾部标点/未配对右括号
    out = _URL_RE.sub(lambda m: _redact_url_token(m.group(0)), out)
    # 5) key=value / key: value（只处理敏感 key 名）
    def repl(match: re.Match[str]) -> str:
        key = match.group(1)
        if _is_sensitive_key(key):
            return f"{key}{match.group(2)}***"
        return match.group(0)

    out = _KEY_VALUE_RE.sub(repl, out)
    return out


def _redact_url_safe(url: str) -> str:
    try:
        return redact_url(url)
    except Exception:
        return "*"


def _split_trailing_url_punctuation(token: str) -> tuple[str, str]:
    """把句子标点/未配对闭合括号留在 URL 外；保留 URL 内成对括号（如 Wiki 标题）。"""
    end = len(token)
    while end > 0:
        char = token[end - 1]
        if char in _TRAILING_URL_PUNCT:
            end -= 1
            continue
        opener = _URL_CLOSERS.get(char)
        if opener is not None:
            prefix = token[:end]
            if prefix.count(char) > prefix.count(opener):
                end -= 1
                continue
        break
    return token[:end], token[end:]


def _redact_url_token(token: str) -> str:
    url, tail = _split_trailing_url_punctuation(token)
    return f"{_redact_url_safe(url)}{tail}"


def redact_mapping(data: dict, *, secret_keys: Iterable[str] | None = None) -> dict:
    """递归脱敏 dict 中命中敏感键名的值（用于日志/摘要）。"""
    if not isinstance(data, dict):
        return data  # type: ignore[return-value]
    out: dict = {}
    for key, value in data.items():
        if _is_sensitive_key(str(key)):
            out[key] = "***"
        elif isinstance(value, dict):
            out[key] = redact_mapping(value)
        elif isinstance(value, list):
            out[key] = [
                redact_mapping(item) if isinstance(item, dict) else redact_text(item)
                for item in value
            ]
        else:
            out[key] = redact_text(value, secrets=secret_keys or ())
    return out


class RedactingFilter(logging.Filter):
    """logging.Filter：对每个 LogRecord 的最终消息做脱敏。"""

    def __init__(self, secrets: Iterable[str] = ()):
        super().__init__()
        self.secrets = [str(s) for s in secrets if s and len(str(s)) >= 4]

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:
            message = str(record.msg)
        record.msg = redact_text(message, secrets=self.secrets)
        record.args = None
        return True


def configure_logging(
    log_dir: str | __import__("pathlib").Path,
    *,
    level: int = logging.INFO,
    max_bytes: int = 1_000_000,
    backup_count: int = 5,
    secrets: Iterable[str] = (),
) -> logging.Logger:
    """配置本项目 logger：按大小轮转 + 脱敏过滤器；重复调用替换处理器。"""
    from pathlib import Path
    from logging.handlers import RotatingFileHandler

    directory = Path(log_dir)
    directory.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger("dslb_downloader")
    logger.setLevel(level)
    logger.propagate = False
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        try:
            handler.close()
        except Exception:
            pass
    file_handler = RotatingFileHandler(
        directory / "downloader.log",
        maxBytes=max_bytes,
        backupCount=backup_count,
        encoding="utf-8",
    )
    file_handler.setFormatter(
        logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    )
    file_handler.addFilter(RedactingFilter(secrets))
    logger.addHandler(file_handler)
    return logger


__all__ = [
    "SENSITIVE_QUERY_KEYS",
    "redact_url",
    "redact_text",
    "redact_mapping",
    "RedactingFilter",
    "configure_logging",
]
