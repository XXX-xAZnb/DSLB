"""番剧 / 动画来源适配器（2026-12-26 验证报告里已实测可用的 5 个源）。

- Mikan 蜜柑计划：RSS（每番剧/全站），enclosure 为 .torrent（注意 Episode hash 非真实 infohash，
  不自行拼磁力，直接用种子 URL）。
- Nyaa：搜索式 RSS（keyword 或 RSS/搜索 URL 归一化为 page=rss），link 为 .torrent。
- 动漫花园 DMHY：RSS（keyword 或 RSS URL），enclosure 为 magnet。
- ACG.RIP：公开 JSON API（term 或 API URL），下载 URL 为 /t/<id>.torrent。
- 萌番组 Bangumi Moe：公开 JSON API（keyword 或 API URL 或 /rss/search/<kw>），字段含 magnet。
"""
from __future__ import annotations

import html
import re
from datetime import datetime
from typing import Any
from urllib.parse import parse_qsl, quote, unquote, urlencode, urljoin, urlsplit, urlunsplit

from ...core.http import HttpClient
from ...core.models import Candidate, SearchHit, SourceError, Subscription
from ...core.rules import parse_episode, parse_season
from .rss import FeedItem, parse_date_ms, parse_feed, parse_size_text

MIKAN_SEARCH_URL = "https://mikanani.me/Home/Search?searchStr="
_MIKAN_BANGUMI_ANCHOR_RE = re.compile(
    r'<a[^>]+href="/Home/Bangumi/(\d+)"[^>]*>(.*?)</a>', re.S | re.I
)
_MIKAN_RESULT_ROW_RE = re.compile(
    r'<tr[^>]*class="[^"]*js-search-results-row[^"]*"[^>]*>(.*?)</tr>', re.S | re.I
)
_MIKAN_TD_RE = re.compile(r"<td[^>]*>(.*?)</td>", re.S | re.I)
_MIKAN_EPISODE_LINK_RE = re.compile(
    r'<a[^>]*href="(/Home/Episode/[^"]+)"[^>]*>(.*?)</a>', re.S | re.I
)
_MIKAN_TORRENT_LINK_RE = re.compile(r'href="(/Download/[^"]+\.torrent)"', re.I)
_MIKAN_MAGNET_ATTR_RE = re.compile(r'data-magnet="([^"]+)"', re.I)
_MIKAN_SUBGROUP_ANCHOR_RE = re.compile(
    r'<a\b[^>]*class="[^"]*\bsubgroup-name\b[^"]*"[^>]*>(.*?)</a>', re.S | re.I
)
_MIKAN_SUBGROUP_TEXT_RE = re.compile(
    r'<div\b[^>]*class="[^"]*\bsubgroup-text\b[^"]*"[^>]*id="(\d+)"[^>]*>', re.I
)
_MIKAN_TABLE_ROW_RE = re.compile(r"<tr[^>]*>(.*?)</tr>", re.S | re.I)
_HTML_TAG_RE = re.compile(r"<[^>]+>")


def _is_http_url(value: str) -> bool:
    return value.lower().startswith(("http://", "https://"))


def _html_text(fragment: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(_HTML_TAG_RE.sub(" ", fragment or ""))).strip()


def _mikan_local_date_ms(text: str) -> int | None:
    match = re.search(r"(\d{4})/(\d{1,2})/(\d{1,2})\s+(\d{1,2}):(\d{2})", text or "")
    if not match:
        return None
    try:
        moment = datetime(*(int(part) for part in match.groups())).astimezone()
        return int(moment.timestamp() * 1000)
    except (ValueError, OverflowError, OSError):
        return None


def parse_mikan_bangumi_page(page: str, bangumi_id: str) -> list[SearchHit]:
    """解析 Mikan 番剧详情页的桌面端全部分组表：作者=字幕组原名，链接=全量发布。"""
    text = str(page or "")
    names: dict[str, str] = {}
    for match in _MIKAN_SUBGROUP_ANCHOR_RE.finditer(text):
        tag = match.group(0)[: match.group(0).find(">") + 1]
        id_match = re.search(r"subgroup-(\d+)", tag) or re.search(r'data-anchor="#(\d+)"', tag)
        if not id_match:
            continue
        name = _html_text(match.group(1))
        if name:
            names[id_match.group(1)] = name

    sections = list(_MIKAN_SUBGROUP_TEXT_RE.finditer(text))
    mobile_at = text.find('<div id="sk-mobile-container"')
    end_at = mobile_at if mobile_at >= 0 else len(text)
    releases: list[SearchHit] = []
    seen_details: set[str] = set()
    for index, section in enumerate(sections):
        start = section.end()
        end = sections[index + 1].start() if index + 1 < len(sections) else end_at
        if end <= start or start >= end_at:
            continue
        subgroup_id = section.group(1)
        chunk = text[start:end]
        subgroup = names.get(subgroup_id, "")
        if not subgroup:
            name_match = re.match(r"\s*([^<]+)", chunk)
            subgroup = _html_text(name_match.group(1)) if name_match else ""
        if not subgroup:
            subgroup = f"Mikan 字幕组 {subgroup_id}"
        for row_match in _MIKAN_TABLE_ROW_RE.finditer(chunk):
            row = row_match.group(1)
            cells = _MIKAN_TD_RE.findall(row)
            if len(cells) < 4:
                continue
            link_match = _MIKAN_EPISODE_LINK_RE.search(cells[1]) or _MIKAN_EPISODE_LINK_RE.search(row)
            if not link_match:
                continue
            title = _html_text(link_match.group(2))
            if not title:
                continue
            detail_url = urljoin("https://mikanani.me/", link_match.group(1))
            if detail_url in seen_details:
                continue
            torrent_match = _MIKAN_TORRENT_LINK_RE.search(row)
            magnet_match = _MIKAN_MAGNET_ATTR_RE.search(row)
            magnet = html.unescape(magnet_match.group(1)) if magnet_match else ""
            target = (
                urljoin("https://mikanani.me/", torrent_match.group(1))
                if torrent_match
                else magnet
            )
            if not target:
                continue
            seen_details.add(detail_url)
            releases.append(
                SearchHit(
                    source="mikan",
                    kind="release",
                    title=title,
                    url=target,
                    subscription_source_type="mikan",
                    subscription_url="",
                    size_bytes=parse_size_text(_html_text(cells[2])),
                    published_at_ms=_mikan_local_date_ms(_html_text(cells[3])),
                    author=subgroup,
                    season=parse_season(title),
                    episode=parse_episode(title),
                    extra={
                        "detail_url": detail_url,
                        "magnet": magnet,
                        "subgroup_id": subgroup_id,
                        "bangumi_id": str(bangumi_id),
                    },
                )
            )
    return releases
    try:
        moment = datetime(*(int(part) for part in match.groups())).astimezone()
        return int(moment.timestamp() * 1000)
    except (ValueError, OverflowError, OSError):
        return None


# --------------------------------------------------------------------------- Mikan


class MikanSource:
    source_type = "mikan"

    def __init__(self, http: HttpClient):
        self.http = http

    def _rss_url(self, subscription: Subscription) -> str:
        raw = str(subscription.source_url or "").strip()
        if not raw:
            raise SourceError("Mikan 订阅地址为空")
        if _is_http_url(raw):
            host = (urlsplit(raw).hostname or "").lower()
            if host not in ("mikanani.me", "www.mikanani.me", "mikan.me", "www.mikan.me"):
                raise SourceError(
                    "Mikan 订阅地址需为 mikanani.me 的 RSS URL 或番剧 id"
                )
            return raw
        if raw.isdigit():
            return f"https://mikanani.me/RSS/Bangumi?bangumiId={raw}"
        raise SourceError(
            "Mikan 订阅地址应为 RSS URL（https://mikanani.me/RSS/Bangumi?bangumiId=...）或番剧 id"
        )

    def fetch(self, subscription: Subscription) -> list[Candidate]:
        url = self._rss_url(subscription)
        response = self.http.get(url)
        items = parse_feed(response.body)
        candidates: list[Candidate] = []
        for item in items:
            torrent = (item.enclosure_url or "").strip()
            if not torrent:
                continue  # 没有种子的条目跳过（Mikan 不应自拼磁力）
            torrent = urljoin(url, torrent)
            published = item.published_at_ms
            if published is None:
                published = parse_date_ms(item.extras.get("torrent_pubdate"))
            size: int | None = None
            if item.enclosure_length and item.enclosure_length > 1:
                size = item.enclosure_length
            elif item.extras.get("torrent_contentlength", "").isdigit():
                size = int(item.extras["torrent_contentlength"])
            title = (item.title or item.guid or torrent).strip()
            guid = (item.guid or item.link or torrent).strip()
            candidates.append(
                Candidate(
                    guid=guid,
                    title=title,
                    url=torrent,
                    published_at_ms=published,
                    source_type=self.source_type,
                    size_bytes=size,
                    suggested_meta={"detail_url": urljoin(url, item.link)} if item.link else {},
                    raw={
                        "source": "mikan",
                        "title": title,
                        "link": item.link,
                        "guid": item.guid,
                        "enclosure": torrent,
                        "description": item.description[:500],
                    },
                )
            )
        return candidates

    def search(self, keyword: str, *, limit: int = 30) -> list[SearchHit]:
        """Mikan 搜索页：返回番剧（bangumi，可订阅 RSS）与具体发布（release）两类结果。

        只解析结构化字段，不保存原始 HTML。番剧结果最多 10 条（或 limit）；发布结果
        用页面给出的 `.torrent` 链接（退回页面 data-magnet），不自行拼 Episode hash。
        """
        term = str(keyword or "").strip()
        if not term:
            raise SourceError("Mikan 搜索关键词为空")
        url = MIKAN_SEARCH_URL + quote(term)
        page = self.http.get(url).text
        cap = max(1, int(limit))
        hits: list[SearchHit] = []

        seen_bangumi: set[str] = set()
        bangumi_order: list[str] = []
        for match in _MIKAN_BANGUMI_ANCHOR_RE.finditer(page):
            bangumi_id = match.group(1)
            if bangumi_id in seen_bangumi:
                continue
            seen_bangumi.add(bangumi_id)
            bangumi_order.append(bangumi_id)
            inner = match.group(2)
            title_match = re.search(r'title="([^"]+)"', inner)
            title = (
                html.unescape(title_match.group(1)).strip()
                if title_match
                else _html_text(inner)
            )
            if not title:
                title = f"Mikan 番剧 {bangumi_id}"
            poster_match = re.search(r'data-src="([^"]+)"', inner, re.I) or re.search(
                r'src="([^"]+)"', inner, re.I
            )
            cover_url = (
                urljoin("https://mikanani.me/", html.unescape(poster_match.group(1)))
                if poster_match
                else ""
            )
            bangumi_extra: dict[str, Any] = {"bangumi_id": bangumi_id}
            if cover_url:
                bangumi_extra["cover_url"] = cover_url
            hits.append(
                SearchHit(
                    source=self.source_type,
                    kind="bangumi",
                    title=title,
                    url=f"https://mikanani.me/Home/Bangumi/{bangumi_id}",
                    subscription_source_type=self.source_type,
                    subscription_url=f"https://mikanani.me/RSS/Bangumi?bangumiId={bangumi_id}",
                    extra=bangumi_extra,
                )
            )
            if len(seen_bangumi) >= min(10, cap):
                break

        # 高 limit 模式（UI 搜索传 500）：搜索页只含命中关键词的近期条目，进入主作品
        # 详情页抓取全部字幕组与全部发布，保证字幕组/链接完整；低 limit 保持轻量只读搜索页。
        work_releases: list[SearchHit] = []
        if cap >= 100 and bangumi_order:
            first_bangumi_id = bangumi_order[0]
            try:
                detail_page = self.http.get(
                    f"https://mikanani.me/Home/Bangumi/{first_bangumi_id}"
                ).text
                work_releases = parse_mikan_bangumi_page(detail_page, first_bangumi_id)
            except Exception:  # noqa: BLE001 - 详情页失败时退回搜索页结果，不中断搜索
                work_releases = []
        if work_releases:
            hits.extend(work_releases)
        else:
            release_count = 0
            for row_match in _MIKAN_RESULT_ROW_RE.finditer(page):
                if release_count >= cap:
                    break
                row = row_match.group(1)
                cells = _MIKAN_TD_RE.findall(row)
                if len(cells) < 4:
                    continue
                link_match = _MIKAN_EPISODE_LINK_RE.search(cells[1]) or _MIKAN_EPISODE_LINK_RE.search(row)
                if not link_match:
                    continue
                title = _html_text(link_match.group(2))
                if not title:
                    continue
                detail_url = urljoin("https://mikanani.me/", link_match.group(1))
                torrent_match = _MIKAN_TORRENT_LINK_RE.search(row)
                magnet_match = _MIKAN_MAGNET_ATTR_RE.search(row)
                magnet = html.unescape(magnet_match.group(1)) if magnet_match else ""
                target = (
                    urljoin("https://mikanani.me/", torrent_match.group(1))
                    if torrent_match
                    else magnet
                )
                if not target:
                    continue
                hits.append(
                    SearchHit(
                        source=self.source_type,
                        kind="release",
                        title=title,
                        url=target,
                        subscription_source_type=self.source_type,
                        subscription_url="",
                        size_bytes=parse_size_text(_html_text(cells[2])),
                        published_at_ms=_mikan_local_date_ms(_html_text(cells[3])),
                        author="",
                        season=parse_season(title),
                        episode=parse_episode(title),
                        extra={"detail_url": detail_url, "magnet": magnet},
                    )
                )
                release_count += 1
        return hits[:cap]


# --------------------------------------------------------------------------- Nyaa


class NyaaSource:
    source_type = "nyaa"

    def __init__(self, http: HttpClient):
        self.http = http

    def _rss_url(self, subscription: Subscription) -> str:
        raw = str(subscription.source_url or "").strip()
        if not raw:
            raise SourceError("Nyaa 订阅地址为空")
        if not _is_http_url(raw):
            return "https://nyaa.si/?page=rss&q=" + quote(raw)
        parts = urlsplit(raw)
        if "nyaa.si" not in (parts.hostname or "").lower():
            return raw
        query = parse_qsl(parts.query, keep_blank_values=True)
        if not any(key == "page" and value == "rss" for key, value in query):
            query = [(key, value) for key, value in query if key != "page"]
            query.append(("page", "rss"))
        return urlunsplit(
            (parts.scheme or "https", parts.netloc or "nyaa.si", parts.path or "/", urlencode(query), "")
        )

    def fetch(self, subscription: Subscription) -> list[Candidate]:
        url = self._rss_url(subscription)
        response = self.http.get(url)
        items = parse_feed(response.body)
        candidates: list[Candidate] = []
        for item in items:
            download = (item.link or "").strip()
            if not download:
                continue
            download = urljoin(url, download)
            info_hash = (
                item.extras.get("infohash") or item.extras.get("info_hash") or ""
            ).strip()
            size = parse_size_text(item.extras.get("size") or "")
            category = item.extras.get("category", "")
            category_id = item.extras.get("categoryid", "")
            seeders = item.extras.get("seeders", "")
            detail_url = item.guid or download
            guid = (item.guid or download).strip()
            meta: dict[str, Any] = {}
            if info_hash:
                meta["info_hash"] = info_hash
            meta["detail_url"] = detail_url
            if category:
                meta["category"] = category
            if seeders.isdigit():
                meta["seeders"] = int(seeders)
            candidates.append(
                Candidate(
                    guid=guid,
                    title=(item.title or detail_url).strip(),
                    url=download,
                    published_at_ms=item.published_at_ms,
                    source_type=self.source_type,
                    size_bytes=size,
                    suggested_meta=meta,
                    raw={
                        "source": "nyaa",
                        "title": item.title,
                        "guid": item.guid,
                        "download": download,
                        "info_hash": info_hash,
                        "size_text": item.extras.get("size", ""),
                        "seeders": item.extras.get("seeders", ""),
                        "leechers": item.extras.get("leechers", ""),
                        "downloads": item.extras.get("downloads", ""),
                        "category": category,
                        "category_id": category_id,
                    },
                )
            )
        return candidates


# --------------------------------------------------------------------------- DMHY


class DmhySource:
    source_type = "dmhy"

    def __init__(self, http: HttpClient):
        self.http = http

    def _rss_url(self, subscription: Subscription) -> str:
        raw = str(subscription.source_url or "").strip()
        if not raw:
            raise SourceError("DMHY 订阅地址为空")
        if _is_http_url(raw):
            return raw
        return "https://share.dmhy.org/topics/rss/rss.xml?keyword=" + quote(raw)

    def fetch(self, subscription: Subscription) -> list[Candidate]:
        url = self._rss_url(subscription)
        response = self.http.get(url)
        items = parse_feed(response.body)
        candidates: list[Candidate] = []
        for item in items:
            target = (item.enclosure_url or item.link or "").strip()
            if not target:
                continue
            target = urljoin(url, target)
            detail = urljoin(url, item.link) if item.link else ""
            guid = (item.guid or item.link or target).strip()
            suggestions: list[str] = []
            author = (item.author or "").strip()
            if author and len(author) <= 40:
                suggestions.append(author)
            meta: dict[str, Any] = {}
            if detail:
                meta["detail_url"] = detail
            if item.category:
                meta["category"] = item.category
            candidates.append(
                Candidate(
                    guid=guid,
                    title=(item.title or guid).strip(),
                    url=target,
                    published_at_ms=item.published_at_ms,
                    source_type=self.source_type,
                    suggested_tags=suggestions,
                    suggested_meta=meta,
                    raw={
                        "source": "dmhy",
                        "title": item.title,
                        "guid": item.guid,
                        "link": item.link,
                        "enclosure": item.enclosure_url,
                        "enclosure_type": item.enclosure_type,
                        "category": item.category,
                        "author": author,
                    },
                )
            )
        return candidates


# --------------------------------------------------------------------------- ACG.RIP


class AcgRipSource:
    source_type = "acgrip"

    def __init__(self, http: HttpClient):
        self.http = http

    def _api_url(self, subscription: Subscription) -> str:
        raw = str(subscription.source_url or "").strip()
        if not raw:
            raise SourceError("ACG.RIP 订阅地址为空")
        if _is_http_url(raw):
            parts = urlsplit(raw)
            if "/api/public/posts" in parts.path:
                return raw
            raise SourceError(
                "ACG.RIP 订阅地址应为 https://acg.rip/api/public/posts?term=关键词，或直接填关键词"
            )
        return "https://acg.rip/api/public/posts?term=" + quote(raw)

    def fetch(self, subscription: Subscription) -> list[Candidate]:
        url = self._api_url(subscription)
        response = self.http.get(url)
        try:
            payload = response.json()
        except (ValueError, UnicodeDecodeError) as exc:
            raise SourceError(f"ACG.RIP 返回不是合法 JSON: {exc}") from exc
        if not isinstance(payload, dict):
            raise SourceError("ACG.RIP 返回格式异常")
        data = payload.get("data")
        items = data.get("items") if isinstance(data, dict) else None
        if items is None:
            items = payload.get("items")
        if not isinstance(items, list):
            raise SourceError("ACG.RIP 返回缺少 items 列表")
        candidates: list[Candidate] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            item_id = item.get("id")
            if item_id is None:
                continue
            title = str(item.get("title") or "").strip()
            info_hash = str(item.get("info_hash") or "").strip()
            author = item.get("author") if isinstance(item.get("author"), dict) else {}
            team = item.get("team") if isinstance(item.get("team"), dict) else {}
            category = item.get("category") if isinstance(item.get("category"), dict) else {}
            author_name = str(author.get("name") or "").strip()
            team_name = str(team.get("name") or "").strip()
            category_name = str(category.get("name") or "").strip()
            size_raw = item.get("content_size_bytes")
            size = int(size_raw) if isinstance(size_raw, int) else None
            torrent_url = f"https://acg.rip/t/{item_id}.torrent"
            published = parse_date_ms(str(item.get("created_at") or ""))
            suggestions: list[str] = []
            label = team_name or author_name
            if label and len(label) <= 40:
                suggestions.append(label)
            meta: dict[str, Any] = {"detail_url": f"https://acg.rip/t/{item_id}"}
            if info_hash:
                meta["info_hash"] = info_hash
            if category_name:
                meta["category"] = category_name
            candidates.append(
                Candidate(
                    guid=f"acgrip:{item_id}",
                    title=title or torrent_url,
                    url=torrent_url,
                    published_at_ms=published,
                    source_type=self.source_type,
                    suggested_tags=suggestions,
                    suggested_meta=meta,
                    size_bytes=size,
                    raw={
                        "source": "acgrip",
                        "id": item_id,
                        "title": title,
                        "info_hash": info_hash,
                        "size": size,
                        "author": author_name,
                        "team": team_name,
                        "category": category_name,
                        "created_at": str(item.get("created_at") or ""),
                    },
                )
            )
        return candidates


# --------------------------------------------------------------------------- Bangumi Moe


class BangumiMoeSource:
    source_type = "bangumimoe"

    def __init__(self, http: HttpClient):
        self.http = http

    def _api_url(self, subscription: Subscription) -> str:
        raw = str(subscription.source_url or "").strip()
        if not raw:
            raise SourceError("Bangumi Moe 订阅地址为空")
        if not _is_http_url(raw):
            return "https://bangumi.moe/api/v2/torrent/search?query=" + quote(raw)
        parts = urlsplit(raw)
        path = parts.path or ""
        if "/api/v2/torrent/search" in path:
            return raw
        if "/rss/search/" in path:
            term = unquote(path.split("/rss/search/", 1)[1].strip("/"))
            return "https://bangumi.moe/api/v2/torrent/search?query=" + quote(term)
        raise SourceError(
            "Bangumi Moe 订阅地址应为 API URL（https://bangumi.moe/api/v2/torrent/search?query=关键词）、"
            "RSS URL（https://bangumi.moe/rss/search/关键词）或直接填关键词"
        )

    def fetch(self, subscription: Subscription) -> list[Candidate]:
        url = self._api_url(subscription)
        response = self.http.get(url)
        try:
            payload = response.json()
        except (ValueError, UnicodeDecodeError) as exc:
            raise SourceError(f"Bangumi Moe 返回不是合法 JSON: {exc}") from exc
        torrents = payload.get("torrents") if isinstance(payload, dict) else None
        if not isinstance(torrents, list):
            raise SourceError("Bangumi Moe 返回缺少 torrents 列表")
        candidates: list[Candidate] = []
        for item in torrents:
            if not isinstance(item, dict):
                continue
            title = str(item.get("title") or "").strip()
            info_hash = str(item.get("infoHash") or "").strip()
            magnet = str(item.get("magnet") or "").strip()
            if not magnet and info_hash:
                magnet = f"magnet:?xt=urn:btih:{info_hash}"
            if not magnet:
                continue
            torrent_id = str(item.get("_id") or "").strip()
            team = item.get("team") if isinstance(item.get("team"), dict) else {}
            team_name = str(team.get("name") or "").strip()
            size = parse_size_text(str(item.get("size") or ""))
            published = parse_date_ms(str(item.get("publish_time") or ""))
            suggestions: list[str] = []
            if team_name and len(team_name) <= 40:
                suggestions.append(team_name)
            meta: dict[str, Any] = {"torrent_id": torrent_id}
            if info_hash:
                meta["info_hash"] = info_hash
            candidates.append(
                Candidate(
                    guid=f"bangumimoe:{torrent_id or info_hash}",
                    title=title or magnet,
                    url=magnet,
                    published_at_ms=published,
                    source_type=self.source_type,
                    suggested_tags=suggestions,
                    suggested_meta=meta,
                    size_bytes=size,
                    raw={
                        "source": "bangumimoe",
                        "id": torrent_id,
                        "title": title,
                        "info_hash": info_hash,
                        "size_text": str(item.get("size") or ""),
                        "publish_time": str(item.get("publish_time") or ""),
                        "team": team_name,
                        "category_tag_id": str(item.get("category_tag_id") or ""),
                    },
                )
            )
        return candidates


__all__ = ["MikanSource", "NyaaSource", "DmhySource", "AcgRipSource", "BangumiMoeSource"]
