"""UI 展示用格式化（大小、时间、状态标签、规则摘要、原因标签）。"""
from __future__ import annotations

import datetime as _dt
from pathlib import Path
from typing import Any

from ..core.models import TASK_STATUS_LABELS, CheckReport, TaskStatus

SOURCE_LABELS: dict[str, str] = {
    "mikan": "蜜柑",
    "nyaa": "Nyaa",
    "dmhy": "动漫花园",
    "acgrip": "ACG.RIP",
    "bangumimoe": "萌番组",
    "rss": "通用 RSS",
    "bilibili": "B站",
    "gutenberg": "古腾堡",
    "standardebooks": "Standard Ebooks",
    "wikisource": "维基文库",
}
SEARCH_SOURCE_ORDER: tuple[str, ...] = (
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
# 订阅向导可选来源：5 个番剧搜索源 + 通用 RSS/Atom（播客、博客、任意 feed；0.6.0）
# B 站只进搜索栏做单次搜索下载（0.7.0），不提供订阅，不放入订阅向导。
SUBSCRIPTION_SOURCE_ORDER: tuple[str, ...] = (
    "mikan",
    "nyaa",
    "dmhy",
    "acgrip",
    "bangumimoe",
    "rss",
)
MEDIA_LABELS: dict[str, str] = {
    "anime": "番剧",
    "movie": "电影",
    "series": "剧集",
    "novel": "小说",
    "book": "书籍",
    "manga": "漫画",
    "music": "音乐",
    "audiobook": "有声书",
}
SOURCE_PLACEHOLDERS: dict[str, str] = {
    "mikan": "番剧 RSS 地址或纯数字 bangumiId（如 https://mikanani.me/RSS/Bangumi?bangumiId=3141）",
    "nyaa": "关键词，或 nyaa.si 搜索 / RSS 地址（如 葬送的芙莉莲）",
    "dmhy": "关键词，或动漫花园 RSS 地址",
    "acgrip": "关键词，或 acg.rip API 地址",
    "bangumimoe": "关键词，或萌番组 API / RSS 地址",
    "rss": "RSS / Atom 地址",
}
SOURCE_HINTS: dict[str, str] = {
    "mikan": "蜜柑：填番剧 RSS 地址或纯数字 id；可先用「搜索作品」找到番剧再建订阅。",
    "nyaa": "Nyaa：关键词即可追踪新发布，也可粘贴 nyaa.si 搜索页或 RSS 地址。",
    "dmhy": "动漫花园：关键词即可，也可粘贴 share.dmhy.org 的 RSS 地址。",
    "acgrip": "ACG.RIP：关键词即可，也可粘贴 acg.rip API 地址。",
    "bangumimoe": "萌番组：关键词即可，也可粘贴 bangumi.moe 的 API 或 RSS 地址。",
    "rss": "通用 RSS / Atom：填订阅源地址。",
}
REASON_LABELS: dict[str, str] = {
    "duplicate_seen": "已见过",
    "duplicate_cross": "跨订阅重复",
    "missing_url": "缺少下载链接",
    "include_keyword": "不含包含关键词",
    "exclude_keyword": "命中排除关键词",
    "include_regex": "不含包含正则",
    "exclude_regex": "命中排除正则",
    "media_type": "媒体类型不符",
    "source_type": "来源类型不符",
    "secret_meta": "候选含敏感字段",
    "kind_invalid": "媒体类型无法映射",
    "limit_per_check": "达到每轮上限",
    "baseline": "首次基线（只记录已见）",
    "first_run_limit": "超出首次最新条数",
    "size_min": "小于最小体积",
    "size_max": "大于最大体积",
    "season_unparsed": "解析不出季",
    "episode_unparsed": "解析不出集",
    "volume_unparsed": "解析不出卷",
    "season_range": "季不在范围",
    "episode_range": "集不在范围",
    "volume_range": "卷不在范围",
    "quality_include": "清晰度未命中包含项",
    "quality_exclude": "清晰度命中排除项",
    "format_include": "格式未命中包含项",
    "format_exclude": "格式命中排除项",
    "codec_include": "视频编码未命中包含项",
    "codec_exclude": "视频编码命中排除项",
}


def fmt_size(size: int | None) -> str:
    if size is None:
        return "—"
    value = float(max(0, int(size)))
    if value < 1024:
        return f"{int(value)} B"
    for unit in ("KiB", "MiB", "GiB", "TiB"):
        value /= 1024.0
        if value < 1024 or unit == "TiB":
            return f"{value:.1f} {unit}"
    return f"{value:.1f} TiB"


def fmt_time(ms: int | None, *, fallback: str = "—") -> str:
    if not ms:
        return fallback
    try:
        return _dt.datetime.fromtimestamp(int(ms) / 1000.0).strftime("%Y-%m-%d %H:%M")
    except (OverflowError, OSError, ValueError):
        return fallback


def fmt_duration(seconds: int | None) -> str:
    """秒数 → mm:ss / h:mm:ss；空/非法返回空串。"""
    try:
        total = int(seconds or 0)
    except (TypeError, ValueError):
        return ""
    if total <= 0:
        return ""
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes:02d}:{secs:02d}"


def fmt_count(count: int | None) -> str:
    """播放/点赞等计数 → 万/亿 简写；空返回空串。"""
    try:
        value = int(count or 0)
    except (TypeError, ValueError):
        return ""
    if value <= 0:
        return ""
    if value >= 100_000_000:
        return f"{value / 100_000_000:.1f}亿"
    if value >= 10_000:
        return f"{value / 10_000:.1f}万"
    return str(value)


def fmt_relative(ms: int | None) -> str:
    if not ms:
        return "从未"
    delta = max(0, int(_dt.datetime.now().timestamp() * 1000) - int(ms))
    if delta < 60_000:
        return "刚刚"
    if delta < 3_600_000:
        return f"{delta // 60_000} 分钟前"
    if delta < 86_400_000:
        return f"{delta // 3_600_000} 小时前"
    return f"{delta // 86_400_000} 天前"


def fmt_remaining(ms: int | None) -> str:
    if ms is None or ms < 0:
        return ""
    seconds = int(ms // 1000)
    if seconds < 60:
        return f"{seconds} 秒"
    if seconds < 3600:
        return f"{seconds // 60} 分 {seconds % 60} 秒"
    return f"{seconds // 3600} 小时 {(seconds % 3600) // 60} 分"


def fmt_speed(bps: int | None) -> str:
    if not bps or bps <= 0:
        return ""
    return f"{fmt_size(bps)}/s"


def source_label(source_type: str) -> str:
    return SOURCE_LABELS.get(source_type, source_type or "未知来源")


def media_label(media_type: str) -> str:
    return MEDIA_LABELS.get(media_type, media_type or "未知类型")


def status_label(status: str) -> str:
    return TASK_STATUS_LABELS.get(status, status or "")


def status_tone(status: str) -> str:
    if status == TaskStatus.FAILED:
        return "danger"
    if status == TaskStatus.CANCELLED:
        return "warning"
    if status == TaskStatus.PAUSED:
        return "warning"
    if status in (TaskStatus.DOWNLOADING, TaskStatus.QUEUED, TaskStatus.PENDING):
        return "info"
    if status in (TaskStatus.COMPLETED, TaskStatus.IMPORT_READY, TaskStatus.IMPORTED):
        return "success"
    return ""


def format_reasons(reasons: dict[str, int]) -> str:
    if not reasons:
        return ""
    parts = [f"{REASON_LABELS.get(code, code)} {count}" for code, count in reasons.items()]
    return " · ".join(parts)


def format_report_line(report: CheckReport) -> str:
    parts = [
        f"抓取 {report.fetched}",
        f"接受 {report.accepted}",
        f"已见 {report.skipped_duplicate}",
        f"规则 {report.skipped_rule}",
        f"跨订阅 {report.skipped_cross_duplicate}",
        f"上限 {report.skipped_limit}",
        f"基线 {report.skipped_baseline}",
    ]
    return " · ".join(parts)


def split_csv(text: str) -> list[str]:
    """把中文/英文逗号、换行分隔的输入拆成去重列表。"""
    raw = str(text or "").replace("，", ",").replace("、", ",").replace("\n", ",")
    seen: set[str] = set()
    out: list[str] = []
    for part in raw.split(","):
        item = part.strip()
        if not item:
            continue
        folded = item.casefold()
        if folded in seen:
            continue
        seen.add(folded)
        out.append(item)
    return out


def join_csv(items: Any) -> str:
    if not items:
        return ""
    return "，".join(str(item) for item in items)


def first_run_label(extra: dict[str, Any] | None) -> str:
    extra = extra or {}
    mode = str(extra.get("first_run") or "all")
    if mode == "baseline":
        return "只关注之后的新内容"
    if mode == "latest":
        return f"从最新 {extra.get('first_run_limit', 3)} 条开始"
    return "全部候选"


def rules_summary(rules: dict[str, Any] | None) -> str:
    rules = rules or {}
    parts: list[str] = []
    include = rules.get("include_keywords") or []
    exclude = rules.get("exclude_keywords") or []
    if include:
        parts.append("含 " + " / ".join(str(x) for x in include[:3]) + ("…" if len(include) > 3 else ""))
    if exclude:
        parts.append("排除 " + " / ".join(str(x) for x in exclude[:2]) + ("…" if len(exclude) > 2 else ""))
    if rules.get("include_regex"):
        parts.append("正则 " + " / ".join(str(x) for x in rules["include_regex"][:2]))
    if rules.get("exclude_regex"):
        parts.append("排除正则 " + " / ".join(str(x) for x in rules["exclude_regex"][:2]))
    seasons = []
    if rules.get("min_season") is not None:
        seasons.append(f"S≥{rules['min_season']}")
    if rules.get("max_season") is not None:
        seasons.append(f"S≤{rules['max_season']}")
    if seasons:
        parts.append("季 " + " ".join(seasons))
    episodes = []
    if rules.get("min_episode") is not None:
        episodes.append(f"E≥{rules['min_episode']}")
    if rules.get("max_episode") is not None:
        episodes.append(f"E≤{rules['max_episode']}")
    if episodes:
        parts.append("集 " + " ".join(episodes))
    if rules.get("min_size_bytes") is not None or rules.get("max_size_bytes") is not None:
        lo = fmt_size(rules.get("min_size_bytes")) if rules.get("min_size_bytes") is not None else "不限"
        hi = fmt_size(rules.get("max_size_bytes")) if rules.get("max_size_bytes") is not None else "不限"
        parts.append(f"大小 {lo}–{hi}")
    if rules.get("qualities_include"):
        parts.append("清晰度 " + "/".join(str(x) for x in rules["qualities_include"][:3]))
    if rules.get("qualities_exclude"):
        parts.append("排除清晰度 " + "/".join(str(x) for x in rules["qualities_exclude"][:2]))
    if rules.get("formats_include"):
        parts.append("格式 " + "/".join(str(x) for x in rules["formats_include"][:3]))
    if rules.get("max_items_per_check") is not None:
        parts.append(f"每轮最多 {rules['max_items_per_check']}")
    return " · ".join(parts) if parts else "无额外筛选"


def list_task_files(staging_dir: str) -> list[dict[str, Any]]:
    if not staging_dir:
        return []
    root = Path(staging_dir)
    if not root.exists():
        return []
    rows: list[dict[str, Any]] = []
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        try:
            size = path.stat().st_size
        except OSError:
            size = 0
        rows.append({"name": path.name, "path": str(path), "size_bytes": size})
    return rows


__all__ = [
    "MEDIA_LABELS",
    "REASON_LABELS",
    "SEARCH_SOURCE_ORDER",
    "SUBSCRIPTION_SOURCE_ORDER",
    "SOURCE_HINTS",
    "SOURCE_LABELS",
    "SOURCE_PLACEHOLDERS",
    "first_run_label",
    "fmt_count",
    "fmt_duration",
    "fmt_relative",
    "fmt_remaining",
    "fmt_size",
    "fmt_speed",
    "fmt_time",
    "format_reasons",
    "format_report_line",
    "join_csv",
    "list_task_files",
    "media_label",
    "rules_summary",
    "source_label",
    "split_csv",
    "status_label",
    "status_tone",
]
