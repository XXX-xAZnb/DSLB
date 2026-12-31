"""B 站搜索与视频元数据（0.7.0，不依赖登录 Cookie）。

- 搜索：B 站公开搜索接口 `x/web-interface/search/type`，同时查投稿视频（video）与番剧/国创（media_bangumi），
  带随机 `buvid3` Cookie 与搜索页 Referer（实测缺 Cookie 会 412）。
- 完整信息：`x/web-interface/view/detail?bvid=` 取 View + Tags；失败时退回 `x/web-interface/view`（无 Tags）。
- 本适配器只提供 `search()`；`fetch()` 明确拒绝（B 站不走订阅，下载走内置 bilibili 原生后端）。
"""
from __future__ import annotations

import html as html_lib
import re
import uuid
from typing import Any
from urllib.parse import urlencode

from ...core.http import HttpClient, HttpError
from ...core.models import Candidate, SearchHit, SourceError, Subscription

SEARCH_URL = "https://api.bilibili.com/x/web-interface/search/type"
VIEW_DETAIL_URL = "https://api.bilibili.com/x/web-interface/view/detail"
VIEW_URL = "https://api.bilibili.com/x/web-interface/view"
TAG_URL = "https://api.bilibili.com/x/tag/archive/tags"

_TAG_RE = re.compile(r"<[^>]+>")
_SEARCH_REFERER = "https://search.bilibili.com/"
_VIDEO_REFERER = "https://www.bilibili.com/"


def strip_html(text: Any, *, collapse: bool = False) -> str:
    raw = html_lib.unescape(_TAG_RE.sub("", str(text or "")))
    if collapse:
        return " ".join(raw.split())
    return raw.strip()


def normalize_cover(url: Any) -> str:
    value = str(url or "").strip()
    if value.startswith("//"):
        value = "https:" + value
    if value.startswith("http://"):
        value = "https://" + value[len("http://") :]
    return value


def parse_duration_text(text: Any) -> int | None:
    """'03:33' / '86:1' / '1:02:03' → 秒；失败返回 None。"""
    raw = str(text or "").strip()
    if not raw:
        return None
    parts = raw.split(":")
    try:
        nums = [int(part) for part in parts]
    except ValueError:
        return None
    if len(nums) == 2:
        return nums[0] * 60 + nums[1]
    if len(nums) == 3:
        return nums[0] * 3600 + nums[1] * 60 + nums[2]
    return None if len(nums) > 3 else None


def _to_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


def _ms_from_seconds(value: Any) -> int | None:
    seconds = _to_int(value)
    if seconds is None or seconds <= 0:
        return None
    return seconds * 1000


def _tags_from_text(value: Any) -> list[str]:
    raw = str(value or "")
    out: list[str] = []
    for piece in re.split(r"[,，/]", raw):
        tag = strip_html(piece, collapse=True)
        if tag and tag not in out:
            out.append(tag)
    return out


def _headers(referer: str, *, cookie: str = "") -> dict[str, str]:
    headers = {
        "Referer": referer,
        "Origin": "https://www.bilibili.com",
        "Accept": "application/json, text/plain, */*",
    }
    if cookie:
        headers["Cookie"] = cookie
    return headers


class BilibiliSource:
    source_type = "bilibili"

    def __init__(self, http: HttpClient):
        self.http = http

    # ------------------------------------------------------------------ 订阅不适用

    def fetch(self, subscription: Subscription) -> list[Candidate]:
        raise SourceError("B站来源仅支持搜索与手动下载（内置 bilibili 后端），不支持订阅")

    # ------------------------------------------------------------------ 搜索

    def search(self, keyword: str, limit: int = 12) -> list[SearchHit]:
        term = str(keyword or "").strip()
        if not term:
            raise ValueError("搜索关键词不能为空")
        limit = max(1, int(limit))
        hits: list[SearchHit] = []
        try:
            bangumi_hits = self._search_bangumi(term, limit)
        except Exception:
            bangumi_hits = []
        # 番剧优先；若番剧查询失败，视频结果仍照常返回（反之亦然由上层隔离）
        hits.extend(bangumi_hits[:limit])
        remaining = limit - len(hits)
        if remaining > 0 and not bangumi_hits:
            # 没有番剧命中时把全部额度给视频；有番剧命中时也用剩余额度补视频
            remaining = limit
        elif remaining <= 0:
            return hits[:limit]
        video_hits = self._search_videos(term, remaining)
        if hits:
            hits.extend(video_hits[: max(0, limit - len(hits))])
        else:
            hits.extend(video_hits[:limit])
        return hits[:limit]

    def _search_raw(self, search_type: str, keyword: str, page: int = 1) -> list[dict[str, Any]]:
        params = {
            "Search_key": keyword,
            "keyword": keyword,
            "page": int(page),
            "context": "",
            "duration": 0,
            "tids_2": "",
            "__refresh__": "true",
            "search_type": search_type,
            "tids": 0,
            "highlight": 1,
        }
        url = f"{SEARCH_URL}?{urlencode(params)}"
        response = self.http.get(
            url,
            headers=_headers(_SEARCH_REFERER, cookie=f"buvid3={uuid.uuid4()}infoc"),
        )
        try:
            payload = response.json()
        except Exception as exc:  # noqa: BLE001
            raise SourceError(f"B站搜索响应不是 JSON: {exc}") from exc
        if not isinstance(payload, dict) or payload.get("code") != 0:
            message = payload.get("message") if isinstance(payload, dict) else ""
            raise SourceError(f"B站搜索失败: {message or '接口返回异常'}")
        data = payload.get("data") or {}
        result = data.get("result") or []
        return [item for item in result if isinstance(item, dict)]

    def _search_bangumi(self, keyword: str, limit: int) -> list[SearchHit]:
        raw = self._search_raw("media_bangumi", keyword)[:limit]
        return [self._bangumi_hit(item) for item in raw]

    def _search_videos(self, keyword: str, limit: int) -> list[SearchHit]:
        raw = self._search_raw("video", keyword)[:limit]
        return [self._video_hit(item) for item in raw]

    # ------------------------------------------------------------------ 结果 → SearchHit

    def _video_hit(self, item: dict[str, Any]) -> SearchHit:
        bvid = str(item.get("bvid") or "").strip()
        aid = _to_int(item.get("aid") or item.get("id"))
        url = f"https://www.bilibili.com/video/{bvid}" if bvid else str(item.get("arcurl") or "")
        title = strip_html(item.get("title"), collapse=True) or bvid or url
        author = strip_html(item.get("author") or item.get("uname"), collapse=True)
        author_mid = _to_int(item.get("mid") or item.get("uid"))
        cover_url = normalize_cover(item.get("pic") or item.get("upic"))
        description = strip_html(item.get("description") or item.get("desc"))
        tags = _tags_from_text(item.get("tag"))
        duration = parse_duration_text(item.get("duration"))
        published_ms = _ms_from_seconds(item.get("pubdate"))
        stats = {
            "view": _to_int(item.get("play")) or 0,
            "danmaku": _to_int(item.get("video_review") or item.get("danmaku")) or 0,
            "reply": _to_int(item.get("review")) or 0,
            "favorite": _to_int(item.get("favorites")) or 0,
            "like": _to_int(item.get("like")) or 0,
        }
        category = strip_html(item.get("typename") or item.get("cate_name"), collapse=True)
        video_info: dict[str, Any] = {
            "provider": "bilibili",
            "bili_type": "video",
            "bvid": bvid,
            "aid": aid,
            "title": title,
            "author": author,
            "author_mid": author_mid,
            "cover_url": cover_url,
            "description": description,
            "tags": tags,
            "category": category,
            "duration_seconds": duration,
            "published_at_ms": published_ms,
            "stats": stats,
            "source_url": url,
        }
        return SearchHit(
            source="bilibili",
            kind="release",
            title=title,
            url=url,
            published_at_ms=published_ms,
            author=author,
            extra={
                "provider": "bilibili",
                "bili_type": "video",
                "target_kind": "home_video",
                "media_type": "movie",
                "video_info": video_info,
            },
        )

    def _bangumi_hit(self, item: dict[str, Any]) -> SearchHit:
        title = strip_html(item.get("title"), collapse=True)
        season_id = _to_int(item.get("season_id") or item.get("pgc_season_id"))
        media_id = _to_int(item.get("media_id"))
        url = str(item.get("goto_url") or item.get("url") or "").strip()
        if not url and season_id is not None:
            url = f"https://www.bilibili.com/bangumi/play/ss{season_id}"
        eps = [ep for ep in (item.get("eps") or []) if isinstance(ep, dict)]
        ep_size = _to_int(item.get("ep_size")) or len(eps)
        episode_count = max(ep_size, len(eps))
        index_show = str(item.get("index_show") or "").strip()
        cover_url = normalize_cover(item.get("cover"))
        description = strip_html(item.get("desc") or item.get("description"))
        styles = str(item.get("styles") or "").strip()
        areas = str(item.get("areas") or "").strip()
        tags = _tags_from_text(styles)
        score_obj = item.get("media_score") if isinstance(item.get("media_score"), dict) else {}
        published_ms = _ms_from_seconds(item.get("pubtime"))
        season_type = str(item.get("season_type_name") or "番剧").strip()
        video_info: dict[str, Any] = {
            "provider": "bilibili",
            "bili_type": "bangumi",
            "season_id": season_id,
            "media_id": media_id,
            "season_title": title,
            "title": title,
            "index_show": index_show,
            "ep_size": ep_size,
            "episode_count": episode_count,
            "first_ep_id": _to_int(eps[0].get("id")) if eps else None,
            "cover_url": cover_url,
            "description": description,
            "tags": tags,
            "styles": styles,
            "areas": areas,
            "category": season_type,
            "published_at_ms": published_ms,
            "score": score_obj.get("score"),
            "score_users": _to_int(score_obj.get("user_count")),
            "staff": strip_html(item.get("staff")),
            "cv": strip_html(item.get("cv")),
            "source_url": url,
        }
        first_ep = eps[0] if eps else {}
        published_at_ms = published_ms
        return SearchHit(
            source="bilibili",
            kind="release",
            title=title or url,
            url=url,
            published_at_ms=published_at_ms,
            author="",
            extra={
                "provider": "bilibili",
                "bili_type": "bangumi",
                "target_kind": "anime",
                "media_type": "anime",
                "episode_count": episode_count,
                "first_ep_id": _to_int(first_ep.get("id")),
                "video_info": video_info,
            },
        )


# --------------------------------------------------------------------------- 视频完整信息


def fetch_video_detail(http: HttpClient, bvid: str) -> dict[str, Any]:
    """按 bvid 取完整视频信息（view/detail 的 View + Tags；失败退回 view）。"""
    key = str(bvid or "").strip()
    if not key:
        raise SourceError("bvid 为空")
    view: dict[str, Any] = {}
    tags: list[str] = []
    last_error: Exception | None = None
    headers = _headers(_VIDEO_REFERER, cookie=f"buvid3={uuid.uuid4()}infoc")
    try:
        payload = http.get(f"{VIEW_DETAIL_URL}?bvid={key}", headers=headers).json()
        if isinstance(payload, dict) and payload.get("code") == 0:
            data = payload.get("data") or {}
            view = data.get("View") or {}
            raw_tags = data.get("Tags") or []
            if isinstance(raw_tags, list):
                for tag in raw_tags:
                    if isinstance(tag, dict):
                        name = str(tag.get("tag_name") or "").strip()
                    else:
                        name = str(tag or "").strip()
                    if name and name not in tags:
                        tags.append(name)
    except Exception as exc:  # noqa: BLE001
        last_error = exc
    if not view:
        try:
            payload = http.get(f"{VIEW_URL}?bvid={key}", headers=headers).json()
            if isinstance(payload, dict) and payload.get("code") == 0:
                view = payload.get("data") or {}
            elif isinstance(payload, dict):
                last_error = SourceError(str(payload.get("message") or "view 接口失败"))
        except Exception as exc:  # noqa: BLE001
            last_error = exc
    if not view:
        raise SourceError(f"获取 B 站视频信息失败（{key}）: {last_error or '无数据'}")
    if not tags:
        try:
            payload = http.get(f"{TAG_URL}?bvid={key}", headers=headers).json()
            if isinstance(payload, dict) and payload.get("code") == 0 and isinstance(payload.get("data"), list):
                for tag in payload["data"]:
                    if isinstance(tag, dict):
                        name = str(tag.get("tag_name") or "").strip()
                        if name and name not in tags:
                            tags.append(name)
        except Exception:  # noqa: BLE001
            pass

    owner = view.get("owner") if isinstance(view.get("owner"), dict) else {}
    stat = view.get("stat") if isinstance(view.get("stat"), dict) else {}
    pages: list[dict[str, Any]] = []
    for page in view.get("pages") or []:
        if not isinstance(page, dict):
            continue
        pages.append(
            {
                "page": _to_int(page.get("page")),
                "part": str(page.get("part") or "").strip(),
                "cid": _to_int(page.get("cid")),
                "duration": _to_int(page.get("duration")),
            }
        )
    bvid_out = str(view.get("bvid") or key)
    title = strip_html(view.get("title"), collapse=True)
    info: dict[str, Any] = {
        "provider": "bilibili",
        "bili_type": "video",
        "bvid": bvid_out,
        "aid": _to_int(view.get("aid")),
        "cid": _to_int(view.get("cid")),
        "title": title,
        "author": str(owner.get("name") or "").strip(),
        "author_mid": _to_int(owner.get("mid")),
        "author_face": normalize_cover(owner.get("face")),
        "description": str(view.get("desc") or "").strip(),
        "cover_url": normalize_cover(view.get("pic")),
        "tags": tags,
        "category": strip_html(view.get("tname") or view.get("tname_v2"), collapse=True),
        "duration_seconds": _to_int(view.get("duration")),
        "published_at_ms": _ms_from_seconds(view.get("pubdate")),
        "stats": {
            name: _to_int(stat.get(name)) or 0
            for name in ("view", "danmaku", "reply", "favorite", "coin", "share", "like")
        },
        "pages": pages,
        "videos": _to_int(view.get("videos")),
        "source_url": f"https://www.bilibili.com/video/{bvid_out}",
    }
    return info


__all__ = [
    "BilibiliSource",
    "SEARCH_URL",
    "VIEW_DETAIL_URL",
    "VIEW_URL",
    "TAG_URL",
    "fetch_video_detail",
    "normalize_cover",
    "parse_duration_text",
    "strip_html",
]
