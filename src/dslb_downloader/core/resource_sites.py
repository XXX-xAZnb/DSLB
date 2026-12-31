"""资源站入口与浏览器下载的通用辅助（URL 校验/分类推断）。"""
from __future__ import annotations

from pathlib import Path
from urllib.parse import urlsplit

RESOURCE_SITES_SETTING = "resource_sites"
MAX_SITE_URL_LENGTH = 2048
MAX_SITE_NOTE_LENGTH = 300

_EBOOK_SUFFIXES = {
    ".epub", ".mobi", ".azw", ".azw3", ".pdf", ".txt", ".djvu", ".fb2",
    ".doc", ".docx", ".rtf", ".chm",
}
_MANGA_SUFFIXES = {".cbz", ".cbr", ".cb7"}
_VIDEO_SUFFIXES = {
    ".mp4", ".mkv", ".avi", ".mov", ".webm", ".wmv", ".flv", ".ts", ".m4v", ".mpg", ".mpeg",
}
_AUDIO_SUFFIXES = {".mp3", ".flac", ".m4a", ".wav", ".ogg", ".aac", ".opus", ".ape"}


def normalize_site_name(name: object) -> str:
    text = " ".join(str(name or "").split())
    if not text:
        raise ValueError("资源站名称不能为空")
    if len(text) > 80:
        raise ValueError("资源站名称不能超过 80 个字符")
    return text


def normalize_site_url(url: object) -> str:
    text = str(url or "").strip()
    if not text:
        raise ValueError("资源站网址不能为空")
    if len(text) > MAX_SITE_URL_LENGTH:
        raise ValueError("资源站网址过长")
    try:
        parts = urlsplit(text)
    except ValueError as exc:
        raise ValueError("资源站网址格式不正确") from exc
    if parts.scheme.lower() not in ("http", "https") or not parts.hostname:
        raise ValueError("资源站网址需为 http:// 或 https:// 开头的有效地址")
    return text


def normalize_site_note(note: object) -> str:
    return " ".join(str(note or "").split())[:MAX_SITE_NOTE_LENGTH]


def classify_browser_download(filename: str, mime_type: str = "") -> tuple[str, str]:
    """返回 (media_type, target_kind)；通用资料用 target_kind=docs。"""
    suffix = Path(str(filename or "")).suffix.lower()
    mime = str(mime_type or "").split(";")[0].strip().lower()
    if suffix in _MANGA_SUFFIXES or mime in (
        "application/vnd.comicbook+zip",
        "application/vnd.comicbook-rar",
    ):
        return "manga", ""
    if suffix in _EBOOK_SUFFIXES or mime in ("application/epub+zip", "application/pdf"):
        return "book", ""
    if suffix in _VIDEO_SUFFIXES or mime.startswith("video/"):
        return "movie", ""
    if suffix in _AUDIO_SUFFIXES or mime.startswith("audio/"):
        return "music", ""
    return "book", "docs"


__all__ = [
    "RESOURCE_SITES_SETTING",
    "MAX_SITE_URL_LENGTH",
    "normalize_site_name",
    "normalize_site_url",
    "normalize_site_note",
    "classify_browser_download",
]
