"""动画作品元数据补充（Bangumi.tv 公开搜索 API + ACG.RIP 发布详情回退）。

只做搜索页的作品封面/简介展示，不写库、不建任务、不保存登录态：
- Bangumi.tv 搜索 `type=2`（动画）返回中文名/原名/封面/简介/话数/首播日期/评分；
- 连接失败或未匹配时，ACG.RIP 用自身公开详情 API 的 `content_html` 提取封面与文字；
- 所有异常转为 `SourceError`，由 Runtime 转为可重试的中文提示，不拖垮其他来源。
"""
from __future__ import annotations

import html
import re
from typing import Any
from urllib.parse import quote, urlsplit, urlunsplit

from ...core.http import HttpClient
from ...core.models import SearchHit, SourceError

BANGUMI_SUBJECT_SEARCH_URL = (
    "https://api.bgm.tv/search/subject/{keyword}"
    "?type=2&responseGroup=large&max_results={max_results}"
)
ACG_RIP_POST_URL = "https://acg.rip/api/public/posts/{post_id}"
_ACG_ID_RE = re.compile(r"acg\.rip/(?:t/)?(\d+)", re.I)
_IMG_SRC_RE = re.compile(r"<img[^>]+src=[\"']([^\"']+)[\"']", re.I)
_STRONG_RE = re.compile(r"<strong[^>]*>(.*?)</strong>", re.I | re.S)
_TAG_RE = re.compile(r"<[^>]+>")
_BR_RE = re.compile(r"<br\s*/?>", re.I)


def _https_url(value: Any) -> str:
    text = html.unescape(str(value or "")).strip()
    if not text:
        return ""
    if text.startswith("//"):
        return "https:" + text
    if text.startswith("http://"):
        return "https://" + text[len("http://") :]
    if text.startswith("https://"):
        return text
    return ""


def _clean_plain(fragment: str) -> str:
    text = html.unescape(_TAG_RE.sub(" ", fragment or ""))
    return re.sub(r"\s+", " ", text).strip()


def clean_bangumi_summary(value: Any, *, max_chars: int = 1600) -> str:
    text = html.unescape(str(value or "")).replace("\r\n", "\n").replace("\r", "\n")
    lines: list[str] = []
    for raw_line in text.split("\n"):
        line = raw_line.strip().strip("\u3000").strip()
        if line:
            lines.append(line)
    summary = "\n".join(lines)
    if len(summary) > max_chars:
        summary = summary[:max_chars].rstrip() + "…"
    return summary


def parse_bangumi_search_payload(payload: Any, *, max_results: int = 5) -> list[dict[str, Any]]:
    if not isinstance(payload, dict):
        raise SourceError("Bangumi.tv 返回格式异常")
    raw_items = payload.get("list")
    if raw_items is None:
        raw_items = payload.get("results")
    if raw_items is None:
        return []
    if not isinstance(raw_items, list):
        raise SourceError("Bangumi.tv 返回缺少作品列表")
    works: list[dict[str, Any]] = []
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        title_cn = _clean_plain(str(item.get("name_cn") or ""))
        original = _clean_plain(str(item.get("name") or ""))
        title = title_cn or original
        if not title:
            continue
        images = item.get("images") if isinstance(item.get("images"), dict) else {}
        cover = ""
        for key in ("large", "common", "medium", "small", "grid"):
            cover = _https_url(images.get(key))
            if cover:
                break
        eps = item.get("eps")
        if eps in (None, ""):
            eps = item.get("eps_count")
        try:
            episodes = int(eps) if eps not in (None, "") else None
        except (TypeError, ValueError):
            episodes = None
        rating = item.get("rating") if isinstance(item.get("rating"), dict) else {}
        score_raw = item.get("score", rating.get("score"))
        try:
            score = float(score_raw) if score_raw not in (None, "") else None
        except (TypeError, ValueError):
            score = None
        works.append(
            {
                "id": item.get("id"),
                "title": title,
                "original_title": original if original and original != title else "",
                "cover_url": cover,
                "summary": clean_bangumi_summary(item.get("summary")),
                "episodes": episodes,
                "air_date": str(item.get("air_date") or "").strip(),
                "score": score,
                "source": "bangumi",
                "fallback": False,
            }
        )
        if len(works) >= max(1, int(max_results)):
            break
    return works


def search_bangumi_anime(
    http: HttpClient,
    keyword: str,
    *,
    max_results: int = 5,
    timeout: float = 10.0,
) -> list[dict[str, Any]]:
    term = str(keyword or "").strip()
    if not term:
        return []
    url = BANGUMI_SUBJECT_SEARCH_URL.format(
        keyword=quote(term, safe=""), max_results=max(1, min(10, int(max_results)))
    )
    try:
        response = http.get(
            url,
            headers={"Accept": "application/json", "Referer": "https://bgm.tv/"},
            timeout=timeout,
            max_bytes=4 * 1024 * 1024,
        )
        payload = response.json()
    except SourceError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise SourceError(f"Bangumi.tv 搜索失败：{exc}") from exc
    return parse_bangumi_search_payload(payload, max_results=max_results)


def parse_acgrip_content(content_html: str) -> dict[str, str]:
    raw = str(content_html or "")
    cover_match = _IMG_SRC_RE.search(raw)
    cover_url = _https_url(cover_match.group(1) if cover_match else "")
    title = ""
    for strong in _STRONG_RE.finditer(raw):
        text = _clean_plain(strong.group(1))
        if text:
            title = text
            break
    # 保留段落换行用于简介阅读：br/p/div 转换行后去标签、去空行
    text = _BR_RE.sub("\n", raw)
    text = re.sub(r"</(?:p|div|li)>", "\n", text, flags=re.I)
    lines: list[str] = []
    for line in html.unescape(_TAG_RE.sub(" ", text)).split("\n"):
        clean = re.sub(r"\s+", " ", line).strip()
        if clean:
            lines.append(clean)
    if title and lines and lines[0] == title:
        body_lines = lines[1:]
    else:
        body_lines = lines
    summary = "\n".join(body_lines)
    if len(summary) > 1200:
        summary = summary[:1200].rstrip() + "…"
    if len(title) > 120:
        title = title[:120].rstrip()
    return {"title": title, "cover_url": cover_url, "summary": summary}


def acgrip_post_id(hit: SearchHit | str | int) -> str:
    if isinstance(hit, int):
        return str(hit)
    if isinstance(hit, str):
        text = hit.strip()
        if text.isdigit():
            return text
        match = _ACG_ID_RE.search(text)
        return match.group(1) if match else ""
    extra = hit.extra if isinstance(hit.extra, dict) else {}
    candidates = [
        str(extra.get("id") or ""),
        str(extra.get("post_id") or ""),
        str(extra.get("detail_url") or ""),
        str(getattr(hit, "url", "") or ""),
    ]
    for value in candidates:
        found = acgrip_post_id(value)
        if found:
            return found
    return ""


def fetch_acgrip_detail(http: HttpClient, hit: SearchHit | str | int, *, timeout: float = 15.0) -> dict[str, Any]:
    post_id = acgrip_post_id(hit)
    if not post_id:
        raise SourceError("ACG.RIP 发布 id 无法识别")
    url = ACG_RIP_POST_URL.format(post_id=post_id)
    try:
        response = http.get(
            url,
            headers={"Accept": "application/json", "Referer": f"https://acg.rip/t/{post_id}"},
            timeout=timeout,
            max_bytes=4 * 1024 * 1024,
        )
        payload = response.json()
    except Exception as exc:  # noqa: BLE001
        raise SourceError(f"ACG.RIP 详情获取失败：{exc}") from exc
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, dict):
        raise SourceError("ACG.RIP 详情返回格式异常")
    content = parse_acgrip_content(str(data.get("content_html") or ""))
    title = content["title"] or _clean_plain(str(data.get("title") or "")) or f"ACG.RIP 发布 {post_id}"
    return {
        "id": post_id,
        "title": title,
        "original_title": "",
        "cover_url": content["cover_url"],
        "summary": content["summary"],
        "episodes": None,
        "air_date": "",
        "score": None,
        "source": "acgrip",
        "fallback": True,
    }


__all__ = [
    "BANGUMI_SUBJECT_SEARCH_URL",
    "ACG_RIP_POST_URL",
    "parse_bangumi_search_payload",
    "search_bangumi_anime",
    "parse_acgrip_content",
    "fetch_acgrip_detail",
    "acgrip_post_id",
]
