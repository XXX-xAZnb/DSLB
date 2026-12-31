"""公开电子书来源：Project Gutenberg / Standard Ebooks / 中文 Wikisource。

只使用各站官方目录/搜索接口与导出服务，返回可直接下载的 EPUB 链接，
不抓取第三方镜像、不处理付费/DRM 平台。三者都只支持“搜索 + 单本下载”，
不注册为订阅来源。
"""
from __future__ import annotations

import html
import re
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from html.parser import HTMLParser
from typing import Any
from urllib.parse import quote, urlencode, urljoin

from ...core.models import SearchHit, SourceError

_ATOM_NS = {"a": "http://www.w3.org/2005/Atom"}
_USER_AGENT = "DSLB-Downloader/0.12.0 (Windows desktop ebook downloader)"


def _clean_text(value: Any) -> str:
    return " ".join(html.unescape(str(value or "")).split())


def _safe_error(value: Any) -> str:
    return _clean_text(value)[:240]


def _body_text(resp: Any) -> str:
    text = getattr(resp, "text", None)
    if isinstance(text, str):
        return text
    body = bytes(getattr(resp, "body", b"") or b"")
    return body.decode("utf-8", errors="replace")


def _parse_xml(body: bytes, label: str) -> ET.Element:
    try:
        return ET.fromstring(body)
    except ET.ParseError as exc:
        raise SourceError(f"{label} 返回数据格式异常") from exc


def _int_or_none(value: Any) -> int | None:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if number >= 0 else None


class GutenbergSource:
    """Project Gutenberg 官方 OPDS 目录。"""

    source_type = "gutenberg"
    BASE = "https://www.gutenberg.org"

    def __init__(self, http: Any):
        self.http = http

    def fetch(self, subscription: Any) -> list[Any]:
        raise SourceError("Project Gutenberg 仅支持搜索和直接下载，不支持订阅")

    @staticmethod
    def _epub_score(href: str) -> int:
        low = str(href or "").lower()
        if low.endswith(".epub3.images"):
            return 50
        if low.endswith(".epub.images"):
            return 40
        if low.endswith(".epub.noimages"):
            return 30
        if low.endswith(".epub3") or low.endswith(".epub"):
            return 20
        return 0

    @staticmethod
    def _format_label(href: str, mime: str) -> str:
        low = str(href or "").lower()
        mime = str(mime or "").lower()
        if mime == "application/epub+zip" or "epub" in low:
            return "EPUB"
        if mime == "application/pdf" or low.endswith(".pdf"):
            return "PDF"
        if mime == "text/plain" or low.endswith((".txt", ".txt.utf-8")):
            return "TXT"
        if "kindle" in low or "mobi" in low or mime == "application/x-mobipocket-ebook":
            return "MOBI"
        return mime.split("/")[-1] if mime else "FILE"

    def _detail_url(self, book_id: str, href: str = "") -> str:
        base = urljoin(self.BASE, href or f"/ebooks/{book_id}.opds")
        separator = "&" if "?" in base else "?"
        return f"{base}{separator}download=1"

    def _parse_detail(self, entry: dict[str, str], body: bytes) -> SearchHit | None:
        root = _parse_xml(body, "Project Gutenberg")
        formats: list[dict[str, Any]] = []
        cover = ""
        fallback_cover = ""
        description = ""
        for detail_entry in root.findall("a:entry", _ATOM_NS):
            content = detail_entry.find("a:content", _ATOM_NS)
            if content is not None and not description:
                text = " ".join("".join(content.itertext()).split())
                match = re.search(
                    r"Summary:\s*(.*?)(?=\s+(?:Note|Credits|Language|Subject|Contents|LoC Class|Wikipedia):|$)",
                    text,
                    re.S,
                )
                if match:
                    description = _clean_text(match.group(1))[:600]
            for link in detail_entry.findall("a:link", _ATOM_NS):
                rel = str(link.get("rel") or "")
                mime = str(link.get("type") or "")
                href = str(link.get("href") or "").strip()
                if not href:
                    continue
                if "acquisition" in rel:
                    formats.append(
                        {
                            "mime": mime,
                            "format": self._format_label(href, mime),
                            "url": href,
                            "size": _int_or_none(link.get("length")),
                        }
                    )
                elif mime.startswith("image/") and href.startswith(("http://", "https://")):
                    if rel == "http://opds-spec.org/image" and not cover:
                        cover = href
                    elif not fallback_cover:
                        fallback_cover = href
        if not cover:
            cover = fallback_cover
        title = _clean_text(entry.get("title"))
        if not title:
            return None

        preferred: dict[str, Any] | None = None
        best_score = -1
        for item in formats:
            mime = str(item.get("mime") or "").lower()
            href = str(item.get("url") or "")
            label = str(item.get("format") or "")
            if mime == "application/epub+zip" or label == "EPUB":
                score = max(1, self._epub_score(href))
            elif mime == "application/pdf" or label == "PDF":
                score = -2
            elif mime == "text/plain" or label == "TXT":
                score = -3
            else:
                continue
            if score > best_score:
                best_score = score
                preferred = item
        if preferred is None:
            return None
        # 只保留可用格式，去除重复 URL 与 mobi/kindle 项；主力按钮固定用 preferred
        unique_formats: list[dict[str, Any]] = []
        seen_urls: set[str] = set()
        for item in formats:
            href = str(item.get("url") or "")
            if not href or href in seen_urls:
                continue
            if item.get("format") not in ("EPUB", "PDF", "TXT"):
                continue
            seen_urls.add(href)
            unique_formats.append(item)
        extra: dict[str, Any] = {
            "guid": f"gutenberg:{entry.get('id')}",
            "media_type": "book",
            "language": "en",
            "source_url": f"{self.BASE}/ebooks/{entry.get('id')}",
            "cover_url": cover,
            "description": description,
            "formats": unique_formats,
            "suggested_meta": {"description": description},
        }
        return SearchHit(
            source=self.source_type,
            kind="release",
            title=title,
            url=str(preferred.get("url") or ""),
            subscription_source_type="",
            subscription_url="",
            size_bytes=preferred.get("size"),
            author=_clean_text(entry.get("author")),
            quality=str(preferred.get("format") or "EPUB"),
            extra=extra,
        )

    def search(self, keyword: str, *, limit: int = 12) -> list[SearchHit]:
        term = str(keyword or "").strip()
        if not term:
            raise SourceError("搜索关键词不能为空")
        limit = max(1, int(limit))
        url = f"{self.BASE}/ebooks/search.opds/?" + urlencode({"query": term})
        try:
            resp = self.http.get(url)
        except Exception as exc:  # noqa: BLE001
            raise SourceError(f"Project Gutenberg 搜索失败：{_safe_error(exc)}") from exc
        root = _parse_xml(bytes(getattr(resp, "body", b"") or b""), "Project Gutenberg")
        entries: list[dict[str, str]] = []
        for entry in root.findall("a:entry", _ATOM_NS):
            book_id = ""
            href = ""
            for link in entry.findall("a:link", _ATOM_NS):
                candidate = str(link.get("href") or "")
                match = re.search(r"/ebooks/(\d+)\.opds(?:$|\?)", candidate)
                if match:
                    book_id = match.group(1)
                    href = candidate
                    break
            if not book_id:
                continue
            entries.append(
                {
                    "id": book_id,
                    "title": _clean_text(entry.findtext("a:title", default="", namespaces=_ATOM_NS)),
                    "author": _clean_text(entry.findtext("a:content", default="", namespaces=_ATOM_NS)),
                    "href": href,
                }
            )
            if len(entries) >= limit:
                break
        if not entries:
            return []

        def fetch_detail(entry: dict[str, str]) -> tuple[dict[str, str], bytes | None]:
            detail_url = self._detail_url(entry["id"], entry.get("href", ""))
            try:
                detail_resp = self.http.get(detail_url)
            except Exception:  # noqa: BLE001
                return entry, None
            return entry, bytes(getattr(detail_resp, "body", b"") or b"")

        # 单书 OPDS 详情需要逐本请求；并发控制在 6，12 本约 4–5 秒。
        workers = min(6, len(entries))
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="gutenberg-opds") as pool:
            details = list(pool.map(fetch_detail, entries))
        hits: list[SearchHit] = []
        for entry, body in details:
            if body is None:
                continue
            try:
                hit = self._parse_detail(entry, body)
            except SourceError:
                continue
            if hit is not None:
                hits.append(hit)
        if not hits:
            raise SourceError("Project Gutenberg 书目详情加载失败")
        return hits[:limit]


class _StandardEbooksParser(HTMLParser):
    """解析 standardebooks.org/ebooks 搜索结果卡片（schema:Book）。"""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.items: list[dict[str, str]] = []
        self._current: dict[str, str] | None = None
        self._capture: str = ""
        self._buffer: list[str] = []

    def _finish(self) -> None:
        if self._current is not None and self._current.get("path") and self._current.get("title"):
            self.items.append(self._current)
        self._current = None
        self._capture = ""
        self._buffer = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = {str(k): str(v or "") for k, v in attrs}
        if tag == "li" and attributes.get("typeof") == "schema:Book":
            self._finish()
            self._current = {
                "path": attributes.get("about", ""),
                "title": "",
                "author": "",
                "cover": "",
            }
            return
        if self._current is None:
            return
        if tag == "img" and not self._current["cover"]:
            src = attributes.get("src", "")
            if src:
                self._current["cover"] = src
        elif tag == "span" and attributes.get("property") == "schema:name":
            self._capture = "title" if not self._current["title"] else "author"
            self._buffer = []

    def handle_data(self, data: str) -> None:
        if self._current is not None and self._capture:
            self._buffer.append(data)

    def handle_endtag(self, tag: str) -> None:
        if self._current is None:
            return
        if tag == "span" and self._capture:
            text = _clean_text("".join(self._buffer))
            if self._capture == "title" and not self._current["title"]:
                self._current["title"] = text
            elif self._capture == "author" and not self._current["author"]:
                self._current["author"] = text
            self._capture = ""
            self._buffer = []
        elif tag == "li":
            self._finish()


class StandardEbooksSource:
    """Standard Ebooks 官方搜索页（公版重制 EPUB）。"""

    source_type = "standardebooks"
    BASE = "https://standardebooks.org"

    def __init__(self, http: Any):
        self.http = http

    def fetch(self, subscription: Any) -> list[Any]:
        raise SourceError("Standard Ebooks 仅支持搜索和直接下载，不支持订阅")

    @staticmethod
    def _epub_url(path: str) -> str:
        parts = [part for part in str(path or "").strip("/").split("/") if part]
        if len(parts) < 3 or parts[0] != "ebooks":
            return ""
        return f"https://standardebooks.org/ebooks/{parts[1]}/{parts[2]}/downloads/{parts[1]}_{parts[2]}.epub"

    def search(self, keyword: str, *, limit: int = 12) -> list[SearchHit]:
        term = str(keyword or "").strip()
        if not term:
            raise SourceError("搜索关键词不能为空")
        limit = max(1, int(limit))
        url = f"{self.BASE}/ebooks?" + urlencode(
            {"query": term, "per-page": min(48, limit), "page": 1}
        )
        try:
            resp = self.http.get(url)
        except Exception as exc:  # noqa: BLE001
            raise SourceError(f"Standard Ebooks 搜索失败：{_safe_error(exc)}") from exc
        parser = _StandardEbooksParser()
        try:
            parser.feed(_body_text(resp))
            parser.close()
        except Exception as exc:  # noqa: BLE001
            raise SourceError("Standard Ebooks 搜索结果解析失败") from exc
        hits: list[SearchHit] = []
        for item in parser.items:
            path = str(item.get("path") or "").strip()
            epub_url = self._epub_url(path)
            if not epub_url:
                continue
            cover = str(item.get("cover") or "").strip()
            if cover:
                cover = urljoin(self.BASE + "/", cover)
            parts = [part for part in path.strip("/").split("/") if part]
            extra: dict[str, Any] = {
                "guid": f"standardebooks:{parts[1]}/{parts[2]}",
                "media_type": "book",
                "language": "en",
                "source_url": f"{self.BASE}{path}",
                "cover_url": cover,
                "description": "",
                "formats": [{"format": "EPUB", "url": epub_url, "size": None}],
            }
            hits.append(
                SearchHit(
                    source=self.source_type,
                    kind="release",
                    title=str(item.get("title") or "").strip(),
                    url=epub_url,
                    subscription_source_type="",
                    subscription_url="",
                    author=str(item.get("author") or "").strip(),
                    quality="EPUB",
                    extra=extra,
                )
            )
            if len(hits) >= limit:
                break
        return hits

    def resolve_download_url(self, hit_or_url: Any) -> str:
        """跟随下载页的 meta-refresh download-token，返回真实 EPUB 文件 URL。"""
        url = str(getattr(hit_or_url, "url", hit_or_url) or "").strip()
        if not url:
            raise SourceError("Standard Ebooks 缺少下载链接")
        try:
            resp = self.http.get(
                url,
                headers={"Accept": "text/html,application/xhtml+xml,*/*;q=0.8", "User-Agent": _USER_AGENT},
                max_bytes=512 * 1024,
            )
        except Exception as exc:  # noqa: BLE001
            # 若站点未来直接返回大文件，HttpClient 的大小上限异常按直链处理
            if "大小上限" in str(exc):
                return url
            raise SourceError(f"Standard Ebooks 下载页获取失败：{_safe_error(exc)}") from exc
        body = bytes(getattr(resp, "body", b"") or b"")
        final_url = str(getattr(resp, "url", url) or url)
        if body.startswith(b"PK"):
            return final_url
        headers = getattr(resp, "headers", {}) if isinstance(getattr(resp, "headers", {}), dict) else {}
        if "epub" in str(headers.get("content-type") or "").lower():
            return final_url
        text = _body_text(resp)[:262144]
        tag_match = re.search(
            r"<meta[^>]+http-equiv=[\"']refresh[\"'][^>]*>",
            text,
            re.I | re.S,
        )
        if tag_match is None:
            tag_match = re.search(
                r"<meta[^>]+content=[\"'][^\"']*url=[^\"']+[\"'][^>]*>",
                text,
                re.I | re.S,
            )
        if tag_match is not None:
            content_match = re.search(
                r"content=[\"']([^\"']+)[\"']", tag_match.group(0), re.I
            )
            if content_match is not None:
                target = html.unescape(content_match.group(1))
                url_match = re.search(r"url\s*=\s*([^;]+)", target, re.I)
                if url_match is not None:
                    target_url = url_match.group(1).strip().strip("\"'")
                    if target_url:
                        return urljoin(url, target_url)
        raise SourceError("Standard Ebooks 下载页未找到有效的 EPUB 下载跳转")


class WikisourceSource:
    """中文维基文库（MediaWiki API 搜索 + WSexport EPUB 导出）。"""

    source_type = "wikisource"
    API = "https://zh.wikisource.org/w/api.php"
    EXPORT = "https://ws-export.wmcloud.org/"

    def __init__(self, http: Any):
        self.http = http

    def fetch(self, subscription: Any) -> list[Any]:
        raise SourceError("维基文库仅支持搜索和直接下载，不支持订阅")

    @staticmethod
    def _is_disambiguation(title: str) -> bool:
        compact = str(title or "").replace(" ", "")
        return "消歧義" in compact or "消歧义" in compact

    def search(self, keyword: str, *, limit: int = 12) -> list[SearchHit]:
        term = str(keyword or "").strip()
        if not term:
            raise SourceError("搜索关键词不能为空")
        limit = max(1, min(50, int(limit)))
        params = {
            "action": "query",
            "generator": "search",
            "gsrsearch": term,
            "gsrnamespace": "0",
            "gsrlimit": str(limit),
            "prop": "pageimages|extracts|info",
            "exintro": "1",
            "explaintext": "1",
            "exlimit": "max",
            "piprop": "thumbnail",
            "pithumbsize": "300",
            "inprop": "url",
            "format": "json",
            "formatversion": "2",
            "utf8": "1",
        }
        url = f"{self.API}?" + urlencode(params)
        try:
            resp = self.http.get(
                url,
                headers={"User-Agent": _USER_AGENT, "Accept": "application/json"},
            )
        except Exception as exc:  # noqa: BLE001
            raise SourceError(f"维基文库搜索失败：{_safe_error(exc)}") from exc
        try:
            data = resp.json()
        except Exception as exc:  # noqa: BLE001
            raise SourceError("维基文库返回数据格式异常") from exc
        if not isinstance(data, dict):
            raise SourceError("维基文库返回数据格式异常")
        pages = (data.get("query") or {}).get("pages") or []
        if isinstance(pages, dict):
            pages = list(pages.values())
        if not isinstance(pages, list):
            pages = []
        pages = [page for page in pages if isinstance(page, dict)]
        pages.sort(key=lambda page: int(page.get("index") or 10**6))
        hits: list[SearchHit] = []
        for page in pages:
            title = _clean_text(page.get("title"))
            if not title or not page.get("pageid") or self._is_disambiguation(title):
                continue
            extract = _clean_text(page.get("extract"))
            if len(extract) > 300:
                extract = extract[:300].rstrip() + "…"
            thumbnail = page.get("thumbnail") if isinstance(page.get("thumbnail"), dict) else {}
            cover = str(thumbnail.get("source") or "").strip()
            export_url = self.EXPORT + "?" + urlencode(
                {"lang": "zh", "format": "epub", "page": title}
            )
            extra: dict[str, Any] = {
                "guid": f"wikisource:{page.get('pageid')}",
                "media_type": "book",
                "language": "zh",
                "source_url": str(page.get("fullurl") or f"https://zh.wikisource.org/wiki/{quote(title)}"),
                "cover_url": cover,
                "description": extract,
                "formats": [{"format": "EPUB", "url": export_url, "size": None}],
                # WSexport 前的 Anubis 校验会拦截浏览器 UA；下载时使用应用标识 UA。
                "download_headers": {"User-Agent": _USER_AGENT, "Accept": "application/epub+zip"},
            }
            hits.append(
                SearchHit(
                    source=self.source_type,
                    kind="release",
                    title=title,
                    url=export_url,
                    subscription_source_type="",
                    subscription_url="",
                    quality="EPUB",
                    extra=extra,
                )
            )
            if len(hits) >= limit:
                break
        return hits


__all__ = ["GutenbergSource", "StandardEbooksSource", "WikisourceSource"]
