"""来源适配器集合与默认注册表。"""
from __future__ import annotations

from typing import Any

from ...core.http import HttpClient
from ...core.models import SourceAdapter
from .bilibili import BilibiliSource, fetch_video_detail
from .books import GutenbergSource, StandardEbooksSource, WikisourceSource
from .anime import (
    AcgRipSource,
    BangumiMoeSource,
    DmhySource,
    MikanSource,
    NyaaSource,
)
from .rss import FeedItem, RssSource, parse_feed, parse_size_text


def build_default_sources(http: HttpClient) -> dict[str, SourceAdapter]:
    """批次 3A 的番剧来源 + 通用 RSS。返回 {source_type: adapter}。"""
    adapters: list[SourceAdapter] = [
        RssSource(http),
        BilibiliSource(http),
        MikanSource(http),
        NyaaSource(http),
        DmhySource(http),
        AcgRipSource(http),
        BangumiMoeSource(http),
        GutenbergSource(http),
        StandardEbooksSource(http),
        WikisourceSource(http),
    ]
    return {adapter.source_type: adapter for adapter in adapters}


__all__ = [
    "FeedItem",
    "RssSource",
    "BilibiliSource",
    "GutenbergSource",
    "StandardEbooksSource",
    "WikisourceSource",
    "fetch_video_detail",
    "parse_feed",
    "parse_size_text",
    "MikanSource",
    "NyaaSource",
    "DmhySource",
    "AcgRipSource",
    "BangumiMoeSource",
    "build_default_sources",
]
