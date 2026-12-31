"""版本化 JSON 规则、URL 规范化、标题/集数键与标题模板。

规则只接受 JSON 数据，不执行任意脚本/代码。版本 1 的字段见 RuleSet。
语义（规则评估，按顺序短路，返回 RuleDecision(code)）：

1. include_keywords：非空时，标题须包含其中任意一个（大小写不敏感）；
2. exclude_keywords：标题包含任意一个即排除；
3. include_regex：非空时，标题须匹配其中任意一个（re.IGNORECASE）；
4. exclude_regex：标题匹配任意一个即排除；
5. media_types：非空时，candidate.media_type 须在其中（归一化 key/中文别名）；
6. source_types：非空时，candidate.source_type 须在其中（大小写不敏感）；
7. min/max_season、min/max_episode、min/max_volume：设置了任一界时，标题必须能解析出
   对应编号（否则 *_unparsed 排除），且解析值在闭区间内；
8. min/max_size_bytes：仅当来源提供 candidate.size_bytes 时生效；未提供则放行
   （对应交接文档「若来源提供」）；
9. qualities / video_codecs / formats 的 include/exclude：仅当候选有对应字段时做
   include 判定与 exclude 判定；值为空且设置了 include 列表时排除。
   （这些元数据来自来源，缺省不臆造；audio_codec 暂只存储不参与规则。）
10. max_items_per_check 由 service 层在通过规则的候选中计数执行（不在 evaluate 里）。

成功返回 code="ok"。
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field, fields
from typing import Any, Iterable
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from .kinds import normalize_media_type
from .models import Candidate

RULES_VERSION = 1

_NUMBER_TOKEN_RE = re.compile(r"\{(\w+)\}")


class RuleError(ValueError):
    """规则 JSON 结构/取值非法。"""


@dataclass(frozen=True)
class RuleDecision:
    ok: bool
    code: str
    detail: str = ""


# --------------------------------------------------------------------------- 标题编号解析

# 顺序有意义：带 SxxEyy 的整体式优先于单独的 Sxx。
_SEASON_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?i)(?<![A-Za-z])S(\d{1,2})E\d"),
    re.compile(r"(?i)(?<![A-Za-z])S(\d{1,2})(?![0-9])"),
    re.compile(r"(?i)\bSeason\s*(\d{1,2})\b"),
    re.compile(r"第\s*(\d{1,2})\s*季"),
)
_EPISODE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?i)(?<![A-Za-z])S\d{1,2}E(\d{1,4}(?:\.\d+)?)(?![0-9])"),
    re.compile(r"第\s*(\d{1,4}(?:\.\d+)?)\s*[集话話期回]"),
    re.compile(r"(?i)(?<![A-Za-z])EP?\s*(\d{1,4}(?:\.\d+)?)(?![0-9])"),
    re.compile(r"(?i)\bEpisode\s*(\d{1,4}(?:\.\d+)?)(?![0-9])"),
)
_VOLUME_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"第\s*(\d{1,3})\s*[卷册冊部]"),
    re.compile(r"(?i)(?<![A-Za-z])Vol(?:ume)?\.?\s*(\d{1,3})(?![0-9])"),
)
# 用于 title_episode_key：从标题里剥掉季/集/卷标记，避免「第01话」与「第1话」不相等。
# 整体 SxxEyy 必须先剥，否则 Sxx 会残留数字。
_MARKER_STRIP_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?i)(?<![A-Za-z])S\d{1,2}E\d+(?:\.\d+)?"),
    re.compile(r"(?i)(?<![A-Za-z])S(\d{1,2})(?![0-9])"),
    re.compile(r"(?i)\bSeason\s*(\d{1,2})\b"),
    re.compile(r"第\s*(\d{1,2})\s*季"),
    *_EPISODE_PATTERNS,
    *_VOLUME_PATTERNS,
)


def _first_number(patterns: Iterable[re.Pattern[str]], text: str) -> float | None:
    for pattern in patterns:
        match = pattern.search(text or "")
        if match:
            try:
                return float(match.group(1))
            except ValueError:
                continue
    return None


def parse_season(title: str) -> int | None:
    value = _first_number(_SEASON_PATTERNS, title or "")
    return int(value) if value is not None else None


def parse_episode(title: str) -> float | None:
    return _first_number(_EPISODE_PATTERNS, title or "")


def parse_volume(title: str) -> int | None:
    value = _first_number(_VOLUME_PATTERNS, title or "")
    return int(value) if value is not None else None


def format_number(value: float | int | None) -> str:
    if value is None:
        return ""
    number = float(value)
    return str(int(number)) if number.is_integer() else str(number)


def _strip_markers(title: str) -> str:
    text = title or ""
    for pattern in _MARKER_STRIP_PATTERNS:
        text = pattern.sub(" ", text)
    return text


# --------------------------------------------------------------------------- URL / 去重键

TRACKING_QUERY_PARAMS: frozenset[str] = frozenset(
    {
        "utm_source",
        "utm_medium",
        "utm_campaign",
        "utm_term",
        "utm_content",
        "utm_id",
        "spm",
        "fbclid",
        "gclid",
        "msclkid",
        "mc_cid",
        "mc_eid",
        "igshid",
        "yclid",
        "wt_mc",
    }
)

_MAGNET_BTIH_RE = re.compile(r"(?i)^urn:btih:([0-9a-z]+)$")


def normalize_url(url: str) -> str:
    """规范化 URL 以便去重：scheme/host 小写、去默认端口、去 fragment、去追综参数、排序查询、去尾斜杠。"""
    raw = str(url or "").strip()
    if not raw:
        return ""
    if raw.lower().startswith("magnet:"):
        if "?" not in raw:
            return raw.lower()
        query = raw.split("?", 1)[1]
        for key, value in parse_qsl(query, keep_blank_values=True):
            if key.lower() != "xt":
                continue
            match = _MAGNET_BTIH_RE.match(value.strip())
            if match:
                return "magnet:?xt=urn:btih:" + match.group(1).lower()
        return raw
    try:
        parts = urlsplit(raw)
    except ValueError:
        return raw
    if not parts.scheme or not parts.netloc:
        return raw
    scheme = parts.scheme.lower()
    host = (parts.hostname or "").lower().rstrip(".")
    if not host:
        return raw
    try:
        port = parts.port
    except ValueError:
        port = None
    if port is not None and not (
        (scheme == "http" and port == 80) or (scheme == "https" and port == 443)
    ):
        netloc = f"{host}:{port}"
    else:
        netloc = host
    if parts.username:
        netloc = f"{parts.username}@{netloc}"
    path = parts.path or ""
    if len(path) > 1:
        path = path.rstrip("/")
    elif path == "/":
        path = ""
    kept = [
        (key, value)
        for key, value in parse_qsl(parts.query, keep_blank_values=True)
        if key.lower() not in TRACKING_QUERY_PARAMS
    ]
    kept.sort(key=lambda pair: (pair[0], pair[1]))
    query = urlencode(kept)
    return urlunsplit((scheme, netloc, path, query, ""))


def title_episode_key(title: str) -> str:
    """标题+集数去重键：NFKC + casefold；剥掉季/集/卷标记后的字母数字核心 + 编号。"""
    season = parse_season(title)
    episode = parse_episode(title)
    volume = parse_volume(title)
    cleaned = _strip_markers(unicodedata.normalize("NFKC", title or "").casefold())
    core = "".join(ch for ch in cleaned if ch.isalnum())
    if not core:
        return ""
    parts = [core]
    if season is not None:
        parts.append(f"s{season}")
    if episode is not None:
        parts.append(f"e{format_number(episode)}")
    elif volume is not None:
        parts.append(f"v{volume}")
    return "|".join(parts)


# --------------------------------------------------------------------------- 标题模板


def render_title(template: str, candidate: Candidate) -> str:
    """按订阅标题模板渲染；只替换已知占位符，未知 {token} 原样保留。"""
    if not template:
        return candidate.title
    values = {
        "title": candidate.title,
        "guid": candidate.guid,
        "media_type": candidate.media_type,
        "source_type": candidate.source_type,
        "quality": candidate.quality,
        "format": candidate.format,
        "season": format_number(parse_season(candidate.title)),
        "episode": format_number(parse_episode(candidate.title)),
        "volume": format_number(parse_volume(candidate.title)),
        "date": _format_date(candidate.published_at_ms),
    }

    def repl(match: re.Match[str]) -> str:
        key = match.group(1)
        return values[key] if key in values else match.group(0)

    rendered = _NUMBER_TOKEN_RE.sub(repl, template).strip()
    return rendered or candidate.title


def _format_date(published_at_ms: int | None) -> str:
    if published_at_ms is None:
        return ""
    import datetime

    try:
        return datetime.datetime.fromtimestamp(published_at_ms / 1000).strftime("%Y-%m-%d")
    except (OverflowError, OSError, ValueError):
        return ""


# --------------------------------------------------------------------------- 规则

_LIST_STR_FIELDS = (
    "include_keywords",
    "exclude_keywords",
    "include_regex",
    "exclude_regex",
    "media_types",
    "source_types",
    "qualities_include",
    "qualities_exclude",
    "video_codecs_include",
    "video_codecs_exclude",
    "formats_include",
    "formats_exclude",
)
_INT_FIELDS = ("min_season", "max_season", "min_volume", "max_volume", "max_items_per_check")
_NUM_FIELDS = ("min_episode", "max_episode")
_SIZE_FIELDS = ("min_size_bytes", "max_size_bytes")


@dataclass
class RuleSet:
    version: int = RULES_VERSION
    include_keywords: list[str] = field(default_factory=list)
    exclude_keywords: list[str] = field(default_factory=list)
    include_regex: list[str] = field(default_factory=list)
    exclude_regex: list[str] = field(default_factory=list)
    media_types: list[str] = field(default_factory=list)
    source_types: list[str] = field(default_factory=list)
    min_season: int | None = None
    max_season: int | None = None
    min_episode: float | None = None
    max_episode: float | None = None
    min_volume: int | None = None
    max_volume: int | None = None
    min_size_bytes: int | None = None
    max_size_bytes: int | None = None
    qualities_include: list[str] = field(default_factory=list)
    qualities_exclude: list[str] = field(default_factory=list)
    video_codecs_include: list[str] = field(default_factory=list)
    video_codecs_exclude: list[str] = field(default_factory=list)
    formats_include: list[str] = field(default_factory=list)
    formats_exclude: list[str] = field(default_factory=list)
    max_items_per_check: int | None = None

    # ---- 序列化 ----

    def to_dict(self) -> dict[str, Any]:
        data = {f.name: getattr(self, f.name) for f in fields(self)}
        data["version"] = RULES_VERSION
        for key in _LIST_STR_FIELDS:
            data[key] = list(data[key])
        return data

    def to_json(self) -> str:
        import json

        return json.dumps(self.to_dict(), ensure_ascii=False, indent=2, allow_nan=False)

    @classmethod
    def from_json(cls, text: str) -> "RuleSet":
        import json

        try:
            data = json.loads(text)
        except (TypeError, ValueError) as exc:
            raise RuleError(f"规则不是合法 JSON: {exc}") from exc
        return cls.from_dict(data)

    @classmethod
    def from_dict(cls, data: Any) -> "RuleSet":
        if data is None:
            data = {}
        if not isinstance(data, dict):
            raise RuleError("规则必须是 JSON 对象")
        known = {f.name for f in fields(cls)}
        errors: list[str] = []
        unknown = sorted(set(data) - known)
        if unknown:
            raise RuleError("未知规则字段: " + ", ".join(map(str, unknown)))
        version = data.get("version", RULES_VERSION)
        if type(version) is not int or version != RULES_VERSION:
            raise RuleError(f"不支持的规则版本: {version!r}（当前仅支持 {RULES_VERSION}）")

        values: dict[str, Any] = {}
        for key in _LIST_STR_FIELDS:
            raw = data.get(key, [])
            if not isinstance(raw, list) or any(
                not isinstance(item, str) or not item.strip() for item in raw
            ):
                errors.append(f"{key} 必须是非空字符串数组")
                continue
            values[key] = [item.strip() for item in raw]

        for key in _INT_FIELDS:
            raw = data.get(key)
            if raw is not None and (type(raw) is not int or raw < 0):
                errors.append(f"{key} 必须是非负整数或 null")
            else:
                values[key] = raw
        if values.get("max_items_per_check") == 0:
            errors.append("max_items_per_check 必须 >= 1 或 null")

        for key in _NUM_FIELDS:
            raw = data.get(key)
            if raw is not None and (
                isinstance(raw, bool)
                or not isinstance(raw, (int, float))
                or float(raw) < 0
            ):
                errors.append(f"{key} 必须是非负数字或 null")
            else:
                values[key] = None if raw is None else float(raw)

        for key in _SIZE_FIELDS:
            raw = data.get(key)
            if raw is not None and (type(raw) is not int or raw < 0):
                errors.append(f"{key} 必须是非负整数或 null")
            else:
                values[key] = raw

        if errors:
            raise RuleError("; ".join(errors))

        # 归一化 media_types（支持中文别名）
        try:
            values["media_types"] = [
                normalize_media_type(item) for item in values.get("media_types", [])
            ]
        except ValueError as exc:
            raise RuleError(str(exc)) from exc

        # 编译校验正则
        for key in ("include_regex", "exclude_regex"):
            for pattern in values.get(key, []):
                try:
                    re.compile(pattern)
                except re.error as exc:
                    raise RuleError(f"{key} 正则非法 {pattern!r}: {exc}") from exc

        # 上下界一致性
        for low, high in (
            ("min_season", "max_season"),
            ("min_episode", "max_episode"),
            ("min_volume", "max_volume"),
            ("min_size_bytes", "max_size_bytes"),
        ):
            lo, hi = values.get(low), values.get(high)
            if lo is not None and hi is not None and lo > hi:
                raise RuleError(f"{low} 不能大于 {high}")

        try:
            return cls(**values)
        except TypeError as exc:
            raise RuleError(f"规则字段非法: {exc}") from exc

    # ---- 评估 ----

    def evaluate(self, candidate: Candidate) -> RuleDecision:
        title = candidate.title or ""
        cf = title.casefold()

        if self.include_keywords and not any(k.casefold() in cf for k in self.include_keywords):
            return RuleDecision(False, "include_keyword", "未命中包含关键词")
        for keyword in self.exclude_keywords:
            if keyword.casefold() in cf:
                return RuleDecision(False, "exclude_keyword", f"命中排除关键词: {keyword}")
        if self.include_regex and not any(
            re.search(pattern, title, re.IGNORECASE) for pattern in self.include_regex
        ):
            return RuleDecision(False, "include_regex", "未命中包含正则")
        for pattern in self.exclude_regex:
            if re.search(pattern, title, re.IGNORECASE):
                return RuleDecision(False, "exclude_regex", f"命中排除正则: {pattern}")

        if self.media_types:
            media_type = (candidate.media_type or "").casefold()
            if media_type not in {item.casefold() for item in self.media_types}:
                return RuleDecision(False, "media_type", f"媒体类型不符: {candidate.media_type}")
        if self.source_types:
            source_type = (candidate.source_type or "").casefold()
            if source_type not in {item.casefold() for item in self.source_types}:
                return RuleDecision(False, "source_type", f"来源类型不符: {candidate.source_type}")

        season = parse_season(title)
        episode = parse_episode(title)
        volume = parse_volume(title)
        if self.min_season is not None or self.max_season is not None:
            if season is None:
                return RuleDecision(False, "season_unparsed", "标题无法解析季号")
            if (self.min_season is not None and season < self.min_season) or (
                self.max_season is not None and season > self.max_season
            ):
                return RuleDecision(False, "season_range", f"季号 {season} 超出范围")
        if self.min_episode is not None or self.max_episode is not None:
            if episode is None:
                return RuleDecision(False, "episode_unparsed", "标题无法解析集数")
            if (self.min_episode is not None and episode < self.min_episode) or (
                self.max_episode is not None and episode > self.max_episode
            ):
                return RuleDecision(False, "episode_range", f"集数 {episode} 超出范围")
        if self.min_volume is not None or self.max_volume is not None:
            if volume is None:
                return RuleDecision(False, "volume_unparsed", "标题无法解析卷号")
            if (self.min_volume is not None and volume < self.min_volume) or (
                self.max_volume is not None and volume > self.max_volume
            ):
                return RuleDecision(False, "volume_range", f"卷号 {volume} 超出范围")

        if candidate.size_bytes is not None:
            if self.min_size_bytes is not None and candidate.size_bytes < self.min_size_bytes:
                return RuleDecision(False, "size_min", "文件小于最小大小")
            if self.max_size_bytes is not None and candidate.size_bytes > self.max_size_bytes:
                return RuleDecision(False, "size_max", "文件大于最大大小")

        for attr, include_key, exclude_key, code in (
            ("quality", "qualities_include", "qualities_exclude", "quality"),
            ("video_codec", "video_codecs_include", "video_codecs_exclude", "video_codec"),
            ("format", "formats_include", "formats_exclude", "format"),
        ):
            value = (getattr(candidate, attr) or "").strip().casefold()
            includes = [item.casefold() for item in getattr(self, include_key)]
            excludes = [item.casefold() for item in getattr(self, exclude_key)]
            if includes and value not in includes:
                return RuleDecision(
                    False, f"{code}_include", f"{attr} 不在包含列表: {getattr(candidate, attr)!r}"
                )
            if value and value in excludes:
                return RuleDecision(
                    False, f"{code}_exclude", f"{attr} 命中排除列表: {getattr(candidate, attr)!r}"
                )

        return RuleDecision(True, "ok")


__all__ = [
    "RULES_VERSION",
    "RuleError",
    "RuleDecision",
    "RuleSet",
    "normalize_url",
    "title_episode_key",
    "render_title",
    "parse_season",
    "parse_episode",
    "parse_volume",
    "format_number",
]
