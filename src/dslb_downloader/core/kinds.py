"""媒体类型 → DSLB 交接分类的映射（独立项目内的契约快照）。

契约来源：DSLB 0.32.4 的 docs/DOWNLOAD_HANDOFF.md §5.2，分类键表对应
src/dslb/core/kinds.py 的 KINDS。本模块不 import dslb，只保存键名快照；
真正拼回 DSLB 时由其导入侧再校验一次。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

# DSLB 0.32.4 合法 kind（顺序与 DSLB KINDS 声明顺序一致）。
DSLB_KINDS: tuple[str, ...] = (
    "anime",
    "movie",
    "series",
    "home_video",
    "photo",
    "manga",
    "novel",
    "book",
    "music",
    "docs",
)
DSLB_KIND_LABELS: dict[str, str] = {
    "anime": "番剧",
    "movie": "电影",
    "series": "剧集",
    "home_video": "个人视频",
    "photo": "照片",
    "manga": "漫画",
    "novel": "小说",
    "book": "书籍",
    "music": "音乐",
    "docs": "资料",
}


@dataclass(frozen=True)
class MediaTypeSpec:
    """独立项目媒体类型 → DSLB 交接分类的默认映射。"""

    media_type: str
    label: str
    default_kind: str
    pending: bool = False
    note: str = ""


MEDIA_TYPES: tuple[MediaTypeSpec, ...] = (
    MediaTypeSpec("movie", "电影", "movie"),
    MediaTypeSpec("series", "剧集 / 电视剧", "series"),
    MediaTypeSpec("anime", "番剧 / 动画", "anime"),
    MediaTypeSpec("novel", "小说 / 网文 / 同人", "novel"),
    MediaTypeSpec("book", "书籍 / 电子书", "book"),
    MediaTypeSpec("manga", "漫画", "manga"),
    MediaTypeSpec("music", "音乐", "music"),
    MediaTypeSpec(
        "audiobook",
        "有声书",
        "music",
        pending=True,
        note=(
            "DSLB 暂无有声书独立分类：默认映射 music 并在 meta 标 audiobook=true；"
            "拼回 DSLB 前由用户确认是否新增分类（届时升级 handoff schema）"
        ),
    ),
)
MEDIA_TYPE_SPECS: dict[str, MediaTypeSpec] = {spec.media_type: spec for spec in MEDIA_TYPES}
MEDIA_TYPE_KEYS: tuple[str, ...] = tuple(MEDIA_TYPE_SPECS)

# 中文别名（来自用户来源清单/交接文档的用词）→ 媒体类型 key。
_MEDIA_TYPE_ALIASES: dict[str, str] = {
    "电影": "movie",
    "电视剧": "series",
    "剧集": "series",
    "电视": "series",
    "剧": "series",
    "番剧": "anime",
    "番": "anime",
    "动画": "anime",
    "小说": "novel",
    "网文": "novel",
    "同人": "novel",
    "书籍": "book",
    "电子书": "book",
    "图书": "book",
    "漫画": "manga",
    "音乐": "music",
    "有声书": "audiobook",
    "有声读物": "audiobook",
    "有声小说": "audiobook",
}


def normalize_media_type(value: str) -> str:
    """把媒体类型 key 或中文别名归一化为 key；未知值抛 ValueError。"""
    if isinstance(value, str):
        text = value.strip()
        if text in MEDIA_TYPE_SPECS:
            return text
        lowered = text.lower()
        if lowered in MEDIA_TYPE_SPECS:
            return lowered
        if text in _MEDIA_TYPE_ALIASES:
            return _MEDIA_TYPE_ALIASES[text]
    raise ValueError(
        f"未知媒体类型: {value!r}（可选: {', '.join(MEDIA_TYPE_KEYS)}）"
    )


def resolve_kind(media_type: str, *, override: str | None = None) -> str:
    """媒体类型 → DSLB kind；override 必须是 DSLB 合法 kind。"""
    key = normalize_media_type(media_type)
    if override is not None and override != "":
        if override not in DSLB_KIND_LABELS:
            raise ValueError(f"未知 DSLB kind: {override!r}")
        return override
    return MEDIA_TYPE_SPECS[key].default_kind


def kind_meta(media_type: str) -> dict[str, Any]:
    """随映射一起写入 draft.meta 的标记（目前仅有声书）。"""
    key = normalize_media_type(media_type)
    return {"audiobook": True} if key == "audiobook" else {}


def draft_kind_and_meta(
    media_type: str,
    *,
    override: str | None = None,
    meta: Mapping[str, Any] | None = None,
) -> tuple[str, dict[str, Any]]:
    """一次得到 (kind, meta)：保留调用方 meta，并自动补映射标记。"""
    kind = resolve_kind(media_type, override=override)
    merged: dict[str, Any] = dict(meta or {})
    for marker_key, marker_value in kind_meta(media_type).items():
        merged.setdefault(marker_key, marker_value)
    return kind, merged
