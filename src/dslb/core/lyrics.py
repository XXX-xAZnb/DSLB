"""本地音乐歌词读取与 LRC 时间轴解析（底栏歌词用）。

支持：目录元数据/下载时写入的 lyrics、同名 .lrc 文件、音频内嵌歌词标签。
不联网，不修改原文件；无法解析时返回空列表，由 UI 留空。
"""
from __future__ import annotations

import re
from bisect import bisect_right
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class LyricLine:
    time_ms: int | None
    text: str


_TIME_TAG = re.compile(r"\[(\d{1,3}):(\d{2})(?:[.:](\d{1,3}))?\]")
_META_TAG = re.compile(r"^\[(ar|al|ti|by|re|ve|length|kana|offset):.*?\]\s*$", re.I)
_OFFSET = re.compile(r"\[offset:\s*([+-]?\d+)\s*\]", re.I)
_DECODE_ORDER = ("utf-8-sig", "utf-8", "gb18030", "utf-16", "latin-1")


def _decode(raw: bytes) -> str:
    for enc in _DECODE_ORDER:
        try:
            return raw.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
    return raw.decode("utf-8", errors="replace")


def parse_lrc(text: str) -> list[LyricLine]:
    """解析标准/多时间标签 LRC；无时间戳的纯文本逐行返回（time_ms=None）。"""
    raw = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    if not raw.strip():
        return []
    offset_match = _OFFSET.search(raw)
    try:
        offset = int(offset_match.group(1)) if offset_match else 0
    except (TypeError, ValueError):
        offset = 0
    timed: list[LyricLine] = []
    static: list[str] = []
    for original in raw.split("\n"):
        line = original.strip()
        if not line:
            continue
        if _META_TAG.match(line):
            continue
        stamps = list(_TIME_TAG.finditer(line))
        if stamps:
            content = _TIME_TAG.sub("", line).strip()
            for match in stamps:
                mm = int(match.group(1))
                ss = int(match.group(2))
                frac = match.group(3) or "0"
                if len(frac) == 1:
                    ms = int(frac) * 100
                elif len(frac) == 2:
                    ms = int(frac) * 10
                else:
                    ms = int(frac[:3])
                time_ms = max(0, (mm * 60 + ss) * 1000 + ms - offset)
                timed.append(LyricLine(time_ms, content))
            continue
        if line.startswith("[") and line.endswith("]") and ":" in line:
            # 未识别的元数据标签，不当歌词显示
            continue
        static.append(line)
    if timed:
        timed.sort(key=lambda item: (item.time_ms if item.time_ms is not None else 0))
        return timed
    return [LyricLine(None, line) for line in static]


def lyric_at(lines: list[LyricLine] | tuple[LyricLine, ...], position_ms: int, duration_ms: int = 0) -> str:
    """返回 position_ms 对应的当前歌词行；无歌词/尚未到首句返回空字符串。"""
    if not lines:
        return ""
    timed = [line for line in lines if line.time_ms is not None]
    if timed:
        times = [int(line.time_ms or 0) for line in timed]
        idx = bisect_right(times, max(0, int(position_ms))) - 1
        return timed[idx].text if 0 <= idx < len(timed) else ""
    static = [line for line in lines if line.text]
    if not static:
        return ""
    if duration_ms and duration_ms > 0:
        frac = max(0.0, min(0.999999, float(position_ms) / float(duration_ms)))
        idx = min(len(static) - 1, int(frac * len(static)))
    else:
        idx = 0
    return static[idx].text


def _read_sidecar(path: Path) -> str:
    try:
        parent = path.parent
        direct = path.with_suffix(".lrc")
        if direct.is_file():
            return _decode(direct.read_bytes())
        if parent.is_dir():
            for candidate in parent.iterdir():
                if candidate.is_file() and candidate.stem == path.stem and candidate.suffix.lower() == ".lrc":
                    return _decode(candidate.read_bytes())
    except OSError:
        return ""
    return ""


def _read_embedded(path: Path) -> str:
    try:
        import mutagen
    except Exception:
        return ""
    try:
        audio = mutagen.File(str(path))
    except Exception:
        return ""
    if audio is None:
        return ""
    try:
        tags = getattr(audio, "tags", None)
        if tags is None:
            return ""
        for key in ("lyrics", "LYRICS", "unsyncedlyrics", "UNSYNCEDLYRICS", "\xa9lyr"):
            value = tags.get(key)
            if value:
                return _flatten_tag(value)
        try:
            items = tags.getall("USLT")
            for item in items or []:
                text = getattr(item, "text", "")
                if text:
                    return str(text)
        except Exception:
            pass
        try:
            for key in tags.keys():
                if str(key).upper().startswith("USLT"):
                    text = getattr(tags[key], "text", "")
                    if text:
                        return str(text)
        except Exception:
            pass
    except Exception:
        return ""
    return ""


def _flatten_tag(value: Any) -> str:
    if isinstance(value, (list, tuple)):
        return "\n".join(str(item) for item in value if item)
    return str(value or "")


def load_track_lyrics(track: Any) -> list[LyricLine]:
    """按 元数据 lyrics → 同名 .lrc → 内嵌标签 读取并解析歌词。"""
    try:
        meta = getattr(track, "meta", None) or {}
        text = str(meta.get("lyrics") or meta.get("lyric") or "") if isinstance(meta, dict) else ""
    except Exception:
        text = ""
    path_raw = str(getattr(track, "path", "") or "")
    path = Path(path_raw) if path_raw else None
    if not text and path is not None:
        text = _read_sidecar(path)
    if not text and path is not None and path.is_file():
        text = _read_embedded(path)
    return parse_lrc(text) if text else []
