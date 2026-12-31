"""Bangumi 官方番组日历（正在热播信息流）抓取与本地缓存。

接口：GET https://api.bgm.tv/calendar —— 一周七天、每天正在放送的番剧条目。
只取展示所需字段（标题、封面、评分、首播日期、Bangumi 条目 id）；失败不抛给 UI 阻塞主流程。
缓存默认放在 Downloader 数据目录（DSLB 内嵌时即 <Vault>/.vault/downloader/cache/bangumi_calendar.json）。
"""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from pathlib import Path

BANGUMI_CALENDAR_URL = "https://api.bgm.tv/calendar"
BANGUMI_CALENDAR_UA = "DSLB/0.56 (local media manager; https://bgm.tv/)"
CALENDAR_CACHE_SOURCE = "bangumi"
CALENDAR_CACHE_MAX_AGE = 6 * 60 * 60

WEEKDAY_LABELS: dict[int, str] = {
    1: "周一", 2: "周二", 3: "周三", 4: "周四", 5: "周五", 6: "周六", 7: "周日",
}


def _https(url: str) -> str:
    url = str(url or "").strip()
    if url.startswith("http://"):
        return "https://" + url[7:]
    return url


def normalize_calendar(payload: object) -> list[dict]:
    """把 Bangumi /calendar 响应清洗为 [{weekday, items:[{id,title,cover_url,score,air_date,url}]}]。"""
    if not isinstance(payload, list):
        return []
    days: list[dict] = []
    for raw_day in payload:
        if not isinstance(raw_day, dict):
            continue
        weekday_info = raw_day.get("weekday") if isinstance(raw_day.get("weekday"), dict) else {}
        try:
            weekday = int(weekday_info.get("id") or raw_day.get("weekday") or 0)
        except (TypeError, ValueError):
            weekday = 0
        if weekday not in WEEKDAY_LABELS:
            continue
        items: list[dict] = []
        seen: set[str] = set()
        for raw in raw_day.get("items") or []:
            if not isinstance(raw, dict):
                continue
            title = str(raw.get("name_cn") or raw.get("name") or "").strip()
            if not title:
                continue
            subject_id = str(raw.get("id") or "").strip()
            if subject_id and subject_id in seen:
                continue
            images = raw.get("images") if isinstance(raw.get("images"), dict) else {}
            cover = ""
            for key in ("large", "common", "medium", "small", "grid"):
                candidate = str(images.get(key) or "").strip()
                if candidate:
                    cover = _https(candidate)
                    break
            rating = raw.get("rating") if isinstance(raw.get("rating"), dict) else {}
            try:
                score = float(rating.get("score") or 0.0)
            except (TypeError, ValueError):
                score = 0.0
            air_date = str(raw.get("air_date") or raw.get("air_date") or "").strip()
            if subject_id:
                seen.add(subject_id)
            items.append(
                {
                    "id": subject_id,
                    "title": title,
                    "name": str(raw.get("name") or "").strip(),
                    "cover_url": cover,
                    "score": round(score, 1) if score > 0 else 0.0,
                    "air_date": air_date[:10],
                    "url": f"https://bgm.tv/subject/{subject_id}" if subject_id else "",
                }
            )
        if items:
            days.append({"weekday": weekday, "items": items})
    days.sort(key=lambda day: day["weekday"])
    return days


def fetch_calendar(timeout: float = 12.0) -> list[dict]:
    """同步抓取 Bangumi 官方日历；可能抛 urllib/解析异常，由后台线程接住。"""
    req = urllib.request.Request(
        BANGUMI_CALENDAR_URL,
        headers={
            "User-Agent": BANGUMI_CALENDAR_UA,
            "Accept": "application/json",
            "Referer": "https://bgm.tv/",
        },
        method="GET",
    )
    with urllib.request.urlopen(req, timeout=float(timeout)) as resp:
        raw = resp.read(6 * 1024 * 1024 + 1)
    if len(raw) > 6 * 1024 * 1024:
        raise ValueError("Bangumi 日历响应过大")
    days = normalize_calendar(json.loads(raw.decode("utf-8")))
    if not days:
        raise ValueError("Bangumi 日历响应为空")
    return days


def load_calendar_cache(path: str | Path) -> tuple[list[dict], float]:
    cache = Path(path)
    if not cache.exists():
        return [], 0.0
    try:
        payload = json.loads(cache.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return [], 0.0
    if not isinstance(payload, dict):
        return [], 0.0
    # 只信任 Bangumi 官方日历缓存；旧版/B 站时间表兜底写入的无 source 缓存一律丢弃重拉
    if payload.get("source") != CALENDAR_CACHE_SOURCE:
        return [], 0.0
    days = payload.get("days")
    if not isinstance(days, list):
        return [], 0.0
    cleaned: list[dict] = []
    for raw_day in days:
        if not isinstance(raw_day, dict):
            continue
        try:
            weekday = int(raw_day.get("weekday") or 0)
        except (TypeError, ValueError):
            continue
        items = [item for item in (raw_day.get("items") or []) if isinstance(item, dict) and item.get("title")]
        if weekday in WEEKDAY_LABELS and items:
            cleaned.append({"weekday": weekday, "items": items})
    cleaned.sort(key=lambda day: day["weekday"])
    try:
        fetched_at = float(payload.get("fetched_at") or 0.0)
    except (TypeError, ValueError):
        fetched_at = 0.0
    return cleaned, fetched_at


def save_calendar_cache(path: str | Path, days: list[dict], fetched_at: float | None = None) -> None:
    cache = Path(path)
    try:
        cache.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "source": CALENDAR_CACHE_SOURCE,
            "fetched_at": float(fetched_at if fetched_at is not None else time.time()),
            "days": days,
        }
        tmp = cache.with_name(f".{cache.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, cache)
    except OSError:
        pass
