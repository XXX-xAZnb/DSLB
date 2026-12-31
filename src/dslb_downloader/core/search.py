"""统一搜索（只读、不写库）：把用户关键词分发到已接入的番剧来源。

- mikan 适配器自带 `search(keyword, limit=)`（番剧 + 发布）；其余源复用 `fetch(临时 Subscription(keyword))`。
- 单源失败只记入 `SearchReport.errors[source]`，不影响其他源。
- 结果只是候选项：落地时由调用方（CLI / 以后 UI）决定「按关键词订阅」「用订阅 URL」「下载这一条」。
"""
from __future__ import annotations

import re
from typing import Any, Iterable, Mapping

from .models import Candidate, SearchHit, SearchReport, SourceAdapter, Subscription
from .redact import redact_text
from .rules import parse_episode, parse_season

SEARCH_SOURCES: tuple[str, ...] = (
    "mikan",
    "nyaa",
    "dmhy",
    "acgrip",
    "bangumimoe",
    "bilibili",
    "gutenberg",
    "standardebooks",
    "wikisource",
)
_QUALITY_RE = re.compile(
    r"(?i)(?<![A-Za-z0-9])(2160p|4k|1080p|720p|480p)(?![A-Za-z0-9])"
)


def _guess_quality(title: str, fallback: str = "") -> str:
    if fallback:
        return fallback
    match = _QUALITY_RE.search(title or "")
    return match.group(1) if match else ""


def hit_from_candidate(source: str, keyword: str, candidate: Candidate) -> SearchHit:
    """把来源适配器的 Candidate 转成统一 SearchHit（release 类型）。"""
    title = candidate.title or candidate.url
    author = candidate.suggested_tags[0] if candidate.suggested_tags else ""
    suggested_meta = candidate.suggested_meta if isinstance(candidate.suggested_meta, dict) else {}
    seeders = suggested_meta.get("seeders")
    if not (isinstance(seeders, int) and not isinstance(seeders, bool)):
        seeders = None
    suggested_rules: dict[str, Any] = {"include_keywords": [author]} if author else {}
    return SearchHit(
        source=source,
        kind="release",
        title=title,
        url=candidate.url,
        subscription_source_type=source,
        subscription_url=keyword,
        size_bytes=candidate.size_bytes,
        published_at_ms=candidate.published_at_ms,
        author=author,
        seeders=seeders,
        season=parse_season(title),
        episode=parse_episode(title),
        quality=_guess_quality(title, candidate.quality),
        suggested_rules=suggested_rules,
        extra={
            "guid": candidate.guid,
            "suggested_tags": list(candidate.suggested_tags),
            "suggested_meta": dict(suggested_meta),
        },
    )


def select_release(hits: Iterable[SearchHit], *, match: str = "", pick: int = 1) -> SearchHit:
    """从搜索结果里挑一个可下载的 release 命中（跳过番剧实体）。

    match：标题包含该子串（大小写不敏感）；pick：1 起序号。无命中抛 IndexError。
    """
    candidates = [hit for hit in hits if hit.kind == "release"]
    needle = str(match or "").strip().casefold()
    if needle:
        candidates = [hit for hit in candidates if needle in hit.title.casefold()]
    index = int(pick)
    if index < 1 or index > len(candidates):
        raise IndexError(
            f"没有第 {index} 个可下载结果（可选 {len(candidates)} 个"
            + (f"，筛选用 match={match!r}" if needle else "")
            + "）"
        )
    return candidates[index - 1]


def search_anime(
    keyword: str,
    adapters: Mapping[str, SourceAdapter],
    *,
    sources: Iterable[str] | None = None,
    limit_per_source: int = 30,
    source_limits: Mapping[str, int] | None = None,
) -> SearchReport:
    """在指定番剧来源中搜索关键词；不写任何 DB/文件，也不创建任务。"""
    term = str(keyword or "").strip()
    if not term:
        raise ValueError("搜索关键词不能为空")
    limit = max(1, int(limit_per_source))
    report = SearchReport(keyword=term)
    selected = (
        list(sources)
        if sources is not None
        else [name for name in SEARCH_SOURCES if name in adapters]
    )
    for source in selected:
        adapter = adapters.get(source)
        if adapter is None:
            report.errors[source] = "来源未注册"
            report.counts[source] = 0
            continue
        source_limit = limit
        if isinstance(source_limits, Mapping) and source in source_limits:
            try:
                source_limit = max(1, int(source_limits[source]))
            except (TypeError, ValueError):
                source_limit = limit
        try:
            search_method = getattr(adapter, "search", None)
            if callable(search_method):
                hits = list(search_method(term, limit=source_limit))
            else:
                temporary = Subscription(
                    id="__search__",
                    name="搜索",
                    media_type="anime",
                    source_type=source,
                    source_url=term,
                )
                candidates = list(adapter.fetch(temporary) or [])
                hits = [
                    hit_from_candidate(source, term, candidate)
                    for candidate in candidates[:source_limit]
                ]
            hits = hits[:source_limit]
            report.hits.extend(hits)
            report.counts[source] = len(hits)
        except Exception as exc:  # 单源失败不影响其他源
            report.errors[source] = redact_text(str(exc))[:300]
            report.counts[source] = 0
    return report


__all__ = ["SEARCH_SOURCES", "hit_from_candidate", "select_release", "search_anime"]
