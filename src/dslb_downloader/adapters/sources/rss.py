"""通用 RSS 2.0 / Atom 解析与 RssSource；供番剧专用适配器复用。

只提取结构化字段；不保存原始 HTML/JS。请求走 core.http.HttpClient。
"""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import urljoin

from ...core.http import HttpClient
from ...core.models import Candidate, SourceError, Subscription

_SIZE_RE = re.compile(r"^\s*([\d.]+)\s*(?:([KMGTPE])i?B|B)\s*$", re.IGNORECASE)
_SIZE_MULT = {"": 1, "B": 1, "K": 1024, "M": 1024**2, "G": 1024**3, "T": 1024**4, "P": 1024**5, "E": 1024**6}


def parse_size_text(text: str | None) -> int | None:
    """把 '70.2 GiB' / '52.02 GB' / '12345' 解析为字节数（二进制 1024 进制）；失败返回 None。"""
    raw = str(text or "").strip()
    if not raw:
        return None
    if raw.isdigit():
        return int(raw)
    match = _SIZE_RE.match(raw)
    if not match:
        return None
    try:
        number = float(match.group(1))
    except ValueError:
        return None
    unit = (match.group(2) or "").upper()
    return int(number * _SIZE_MULT[unit])


def parse_date_ms(text: str | None) -> int | None:
    """RFC 2822（RSS pubDate）或 ISO 8601 → 毫秒时间戳；失败返回 None。"""
    raw = str(text or "").strip()
    if not raw:
        return None
    try:
        moment = parsedate_to_datetime(raw)
    except (TypeError, ValueError, IndexError):
        moment = None
    if moment is None:
        try:
            moment = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    try:
        return int(moment.timestamp() * 1000)
    except (OverflowError, OSError, ValueError):
        return None


def _local(tag: str) -> str:
    return str(tag).rsplit("}", 1)[-1]


@dataclass
class FeedItem:
    title: str = ""
    link: str = ""
    guid: str = ""
    published_at_ms: int | None = None
    description: str = ""
    enclosure_url: str = ""
    enclosure_type: str = ""
    enclosure_length: int | None = None
    author: str = ""
    category: str = ""
    # 所有直接子元素的文本（local name 小写 → 文本）；用于 nyaa:infoHash 等扩展字段。
    extras: dict[str, str] = field(default_factory=dict)


def _child_text(element: ET.Element, name: str) -> str:
    for child in list(element):
        if _local(child.tag).lower() == name:
            return (child.text or "").strip()
    return ""


def _parse_rss_item(raw: ET.Element) -> FeedItem:
    enclosure_url = ""
    enclosure_type = ""
    enclosure_length: int | None = None
    extras: dict[str, str] = {}
    for child in list(raw):
        name = _local(child.tag).lower()
        text = (child.text or "").strip()
        if name == "enclosure":
            enclosure_url = (child.attrib.get("url") or "").strip() or enclosure_url
            enclosure_type = (child.attrib.get("type") or "").strip() or enclosure_type
            length_raw = (child.attrib.get("length") or "").strip()
            if length_raw.isdigit():
                enclosure_length = int(length_raw)
        elif name == "torrent" and len(child):
            # Mikan 的 <torrent xmlns="https://mikanani.me/0.1/"> 子元素
            for sub in list(child):
                sub_text = (sub.text or "").strip()
                if sub_text:
                    extras[f"torrent_{_local(sub.tag).lower()}"] = sub_text
        if text and name not in extras:
            extras[name] = text
    link = _child_text(raw, "link")
    guid = _child_text(raw, "guid") or _child_text(raw, "id") or link
    published_text = (
        _child_text(raw, "pubdate")
        or _child_text(raw, "published")
        or _child_text(raw, "updated")
        or _child_text(raw, "date")
    )
    return FeedItem(
        title=_child_text(raw, "title"),
        link=link,
        guid=guid,
        published_at_ms=parse_date_ms(published_text),
        description=_child_text(raw, "description") or _child_text(raw, "summary"),
        enclosure_url=enclosure_url,
        enclosure_type=enclosure_type,
        enclosure_length=enclosure_length,
        author=_child_text(raw, "author") or _child_text(raw, "creator"),
        category=_child_text(raw, "category"),
        extras=extras,
    )


def _parse_atom_entry(raw: ET.Element) -> FeedItem:
    enclosure_url = ""
    enclosure_type = ""
    enclosure_length: int | None = None
    link = ""
    extras: dict[str, str] = {}
    for child in list(raw):
        name = _local(child.tag).lower()
        if name == "link":
            href = (child.attrib.get("href") or "").strip()
            rel = (child.attrib.get("rel") or "alternate").strip().lower()
            if rel == "enclosure":
                enclosure_url = href or enclosure_url
                enclosure_type = (child.attrib.get("type") or "").strip() or enclosure_type
                length_raw = (child.attrib.get("length") or "").strip()
                if length_raw.isdigit():
                    enclosure_length = int(length_raw)
            elif rel in ("alternate", "") and not link:
                link = href
            continue
        if name == "author":
            author = _child_text(child, "name") or (child.text or "").strip()
            if author:
                extras.setdefault("author", author)
            continue
        text = (child.text or "").strip()
        if text and name not in extras:
            extras[name] = text
    published_text = _child_text(raw, "published") or _child_text(raw, "updated") or _child_text(raw, "date")
    author = extras.pop("author", "") or _child_text(raw, "author")
    guid = _child_text(raw, "id") or _child_text(raw, "guid") or link
    summary = (
        _child_text(raw, "summary")
        or _child_text(raw, "content")
        or _child_text(raw, "description")
    )
    return FeedItem(
        title=_child_text(raw, "title"),
        link=link,
        guid=guid,
        published_at_ms=parse_date_ms(published_text),
        description=summary,
        enclosure_url=enclosure_url,
        enclosure_type=enclosure_type,
        enclosure_length=enclosure_length,
        author=author,
        category="",
        extras=extras,
    )


def parse_feed(data: bytes | str) -> list[FeedItem]:
    """解析 RSS 2.0 / Atom；失败抛 SourceError。"""
    try:
        root = ET.fromstring(data)
    except ET.ParseError as exc:
        raise SourceError(f"XML 解析失败: {exc}") from exc
    root_name = _local(root.tag).lower()
    if root_name == "rss":
        channel = next(
            (child for child in list(root) if _local(child.tag).lower() == "channel"),
            root,
        )
        raw_items = [
            child for child in list(channel) if _local(child.tag).lower() == "item"
        ]
        return [_parse_rss_item(item) for item in raw_items]
    if root_name == "feed":
        raw_entries = [
            child for child in list(root) if _local(child.tag).lower() == "entry"
        ]
        return [_parse_atom_entry(entry) for entry in raw_entries]
    # 兜底：有些 feed 把条目包在自定义根里
    raw_items = [
        element
        for element in root.iter()
        if _local(element.tag).lower() in ("item", "entry")
    ]
    return [
        _parse_rss_item(element)
        if _local(element.tag).lower() == "item"
        else _parse_atom_entry(element)
        for element in raw_items
    ]


class RssSource:
    """通用 RSS/Atom 订阅：优先 enclosure 链接，退回 link；guid 缺省用 link。"""

    source_type = "rss"

    def __init__(self, http: HttpClient):
        self.http = http

    def fetch(self, subscription: Subscription) -> list[Candidate]:
        url = str(subscription.source_url or "").strip()
        if not url:
            raise SourceError("RSS 订阅地址为空")
        response = self.http.get(url)
        items = parse_feed(response.body)
        candidates: list[Candidate] = []
        for item in items:
            target = (item.enclosure_url or item.link or "").strip()
            if not target:
                continue
            target = urljoin(url, target)
            title = (item.title or item.link or target).strip()
            guid = (item.guid or item.link or target).strip()
            published = item.published_at_ms
            if published is None:
                published = parse_date_ms(
                    item.extras.get("torrent_pubdate") or item.extras.get("pubdate")
                )
            size = (
                item.enclosure_length
                if item.enclosure_length and item.enclosure_length > 1
                else None
            )
            suggested_meta = {}
            if item.link:
                suggested_meta["detail_url"] = urljoin(url, item.link)
            candidates.append(
                Candidate(
                    guid=guid,
                    title=title,
                    url=target,
                    published_at_ms=published,
                    source_type=self.source_type,
                    size_bytes=size,
                    suggested_meta=suggested_meta,
                    raw={
                        "title": item.title,
                        "link": item.link,
                        "guid": item.guid,
                        "enclosure": item.enclosure_url,
                        "enclosure_type": item.enclosure_type,
                        "published": item.published_at_ms,
                        "description": item.description[:2000],
                        "categories": [
                            text
                            for key, text in item.extras.items()
                            if key == "category"
                        ],
                    },
                )
            )
        return candidates


__all__ = [
    "FeedItem",
    "RssSource",
    "parse_feed",
    "parse_size_text",
    "parse_date_ms",
]
