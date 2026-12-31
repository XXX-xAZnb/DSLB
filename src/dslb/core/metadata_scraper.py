"""在线元数据与封面刮削（Bangumi 公开 HTTP API）。

设计边界：
- 只调用公开 HTTP API，不复制第三方服务端代码；数据来源与条目链接写入 item.meta_json。
- 搜索成功结果才进缓存，失败不缓存；请求带自定义 User-Agent 并做礼貌限流。
- 默认只填充空字段并追加标签；已有标题/作者/简介与手动封面默认保留，覆盖需显式开启。
"""
from __future__ import annotations

import functools
import html
import json
import re
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass, field
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any, Callable, Iterable

from .. import __version__
from .tag_presets import apply_batch_tags, normalize_tag_list

BANGUMI_SOURCE = "bangumi"
BANGUMI_API_BASE = "https://api.bgm.tv"
BANGUMI_WEB_BASE = "https://bgm.tv"
BANGUMI_USER_AGENT = f"DSLB/{__version__} (DS'Local Base personal media library)"
BANGUMI_TIMEOUT_SECONDS = 20.0
BANGUMI_MIN_INTERVAL_SECONDS = 1.0
BANGUMI_SEARCH_CACHE_TTL = 24 * 3600
BANGUMI_SEARCH_LIMIT = 8
BANGUMI_COVER_MAX_BYTES = 8 * 1024 * 1024


def _is_bangumi_cover_host(host: str) -> bool:
    return host == "bgm.tv" or host.endswith(".bgm.tv")


def _is_configured_cover_host(host: str) -> bool:
    return any(host == suffix or host.endswith("." + suffix) for suffix in COVER_ALLOWED_HOST_SUFFIXES)


@functools.lru_cache(maxsize=8)
def _validated_cover_opener(allow_host):
    """封面下载 opener：3xx 每一跳都重新校验 host/scheme，避免跳转到本机或内网。"""

    class _RedirectGuard(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            parsed = urllib.parse.urlparse(str(newurl or ""))
            host = (parsed.hostname or "").lower()
            if parsed.scheme not in ("http", "https") or not allow_host(host):
                raise urllib.error.HTTPError(newurl, code, "redirect to disallowed host", headers, fp)
            return super().redirect_request(req, fp, code, msg, headers, newurl)

    return urllib.request.build_opener(_RedirectGuard())
# 自动采用必须同时满足“高分 + 唯一”：文件名直接当查询词时常有多个同名候选，
# 仅靠 0.85 阈值和 0.05 边际会把同名不同季/剧场版/改编误判为可自动匹配。
AUTO_MATCH_MIN_SCORE = 0.90
BANGUMI_TAG_LIMIT = 8

SUBJECT_TYPE_LABELS: dict[int, str] = {
    1: "书籍",
    2: "动画",
    3: "音乐",
    4: "游戏",
    6: "三次元",
}

# 内置内容分类 → Bangumi 条目类型（1=书籍 2=动画 3=音乐 4=游戏 6=三次元）。
CATEGORY_SUBJECT_TYPES: dict[str, tuple[int, ...]] = {
    "anime": (2,),
    "movie": (2, 6),
    "series": (6,),
    "manga": (1,),
    "novel": (1,),
    "book": (1,),
    "music": (3,),
    "docs": (1,),
}

# 自定义分类的 family 兜底映射。
FAMILY_SUBJECT_TYPES: dict[str, tuple[int, ...]] = {
    "video": (2, 6),
    "comic": (1,),
    "ebook": (1,),
    "text": (1,),
    "document": (1,),
    "audio": (3,),
}

_CREATOR_KEYS: dict[int, tuple[str, ...]] = {
    1: ("作者", "原著", "原作", "作画", "著者", "编者"),
    2: ("导演", "監督", "动画制作", "制作", "原作"),
    3: ("艺术家", "表演者", "歌手", "演唱", "作曲", "编曲"),
    4: ("开发", "发行", "制作"),
    6: ("导演", "監督", "编剧", "原作", "制作"),
}


class MetadataScrapeError(Exception):
    """元数据源网络/解析失败；message 可直接展示给用户。"""


def subject_types_for_category(kind: str, family: str = "") -> tuple[int, ...]:
    """按内容分类（或自定义分类 family）映射 Bangumi 类型；不支持时返回空元组。"""
    key = str(kind or "").strip()
    if key in CATEGORY_SUBJECT_TYPES:
        return CATEGORY_SUBJECT_TYPES[key]
    fam = str(family or "").strip()
    return FAMILY_SUBJECT_TYPES.get(fam, ())


def _clean_text(value: Any) -> str:
    text = html.unescape(str(value or ""))
    text = re.sub(r"<br\s*/?>", "\n", text, flags=re.IGNORECASE)
    text = re.sub(r"<[^>]+>", "", text)
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in text.splitlines()]
    return "\n".join(line for line in lines if line).strip()


def _infobox_entries(infobox: Any) -> list[tuple[str, Any]]:
    out: list[tuple[str, Any]] = []
    if not isinstance(infobox, list):
        return out
    for entry in infobox:
        if not isinstance(entry, dict):
            continue
        key = _clean_text(entry.get("key"))
        if key:
            out.append((key, entry.get("value")))
    return out


def _infobox_values(infobox: list[tuple[str, Any]], key: str) -> list[str]:
    for item_key, value in infobox:
        if item_key != key:
            continue
        if isinstance(value, str):
            text = _clean_text(value)
            return [text] if text else []
        if isinstance(value, list):
            out: list[str] = []
            for piece in value:
                if isinstance(piece, dict):
                    text = _clean_text(piece.get("v") if piece.get("v") is not None else piece.get("value"))
                else:
                    text = _clean_text(piece)
                if text and text not in out:
                    out.append(text)
            return out
        if isinstance(value, dict):
            text = _clean_text(value.get("v") if value.get("v") is not None else value.get("value"))
            return [text] if text else []
        text = _clean_text(value)
        return [text] if text else []
    return []


def _extract_creator(infobox: list[tuple[str, Any]], subject_type: int) -> str:
    for key in _CREATOR_KEYS.get(subject_type, ("作者", "导演", "艺术家", "制作")):
        values = _infobox_values(infobox, key)
        if not values:
            continue
        if subject_type == 1 and key == "原作":
            extra = _infobox_values(infobox, "作画")
            if extra:
                values = values + extra
        uniq: list[str] = []
        for value in values:
            if value and value not in uniq:
                uniq.append(value)
        if uniq:
            return " / ".join(uniq)[:240]
    return ""


def _extract_year(date: str, infobox: list[tuple[str, Any]]) -> int | None:
    candidates = [date] + [
        value
        for key in ("放送开始", "发售日", "上映日", "出版年", "开始")
        for value in _infobox_values(infobox, key)
    ]
    for raw in candidates:
        match = re.search(r"(19|20)\d{2}", str(raw or ""))
        if match:
            year = int(match.group(0))
            if 1900 <= year <= 2100:
                return year
    return None


def _extract_tags(raw: Any) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    if not isinstance(raw, list):
        return out
    for entry in raw:
        name = _clean_text(entry.get("name") if isinstance(entry, dict) else entry)
        if not name:
            continue
        key = name.casefold()
        if key in seen:
            continue
        seen.add(key)
        out.append(name)
        if len(out) >= BANGUMI_TAG_LIMIT:
            break
    return normalize_tag_list(out)


@dataclass
class ScrapeCandidate:
    """一个规范化后的候选条目；跨线程以 dict 传递。"""

    source: str = BANGUMI_SOURCE
    source_id: str = ""
    subject_type: int = 0
    title: str = ""
    name: str = ""
    creator: str = ""
    description: str = ""
    tags: list[str] = field(default_factory=list)
    aliases: list[str] = field(default_factory=list)
    year: int | None = None
    date: str = ""
    platform: str = ""
    cover_url: str = ""
    source_url: str = ""
    community_score: float | None = None
    rank: int | None = None
    collection_total: int = 0
    match_score: float = 0.0

    @property
    def subject_type_label(self) -> str:
        return SUBJECT_TYPE_LABELS.get(int(self.subject_type or 0), "其他")

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Any) -> "ScrapeCandidate":
        if isinstance(data, ScrapeCandidate):
            return data
        if not isinstance(data, dict):
            return cls()
        aliases = data.get("aliases")
        tags = data.get("tags")
        try:
            subject_type = int(data.get("subject_type") or 0)
        except (TypeError, ValueError):
            subject_type = 0
        try:
            year_val = data.get("year")
            year = int(year_val) if year_val not in (None, "") else None
        except (TypeError, ValueError):
            year = None
        try:
            score_val = data.get("community_score")
            community_score = float(score_val) if score_val not in (None, "") else None
        except (TypeError, ValueError):
            community_score = None
        try:
            rank_val = data.get("rank")
            rank = int(rank_val) if rank_val not in (None, "") else None
        except (TypeError, ValueError):
            rank = None
        try:
            collection_total = int(data.get("collection_total") or 0)
        except (TypeError, ValueError):
            collection_total = 0
        try:
            match_score = float(data.get("match_score") or 0.0)
        except (TypeError, ValueError):
            match_score = 0.0
        return cls(
            source=str(data.get("source") or BANGUMI_SOURCE),
            source_id=str(data.get("source_id") or ""),
            subject_type=subject_type,
            title=_clean_text(data.get("title")),
            name=_clean_text(data.get("name")),
            creator=_clean_text(data.get("creator")),
            description=_clean_text(data.get("description")),
            tags=normalize_tag_list(tags if isinstance(tags, list) else []),
            aliases=[_clean_text(a) for a in (aliases if isinstance(aliases, list) else []) if _clean_text(a)],
            year=year,
            date=str(data.get("date") or ""),
            platform=str(data.get("platform") or ""),
            cover_url=str(data.get("cover_url") or ""),
            source_url=str(data.get("source_url") or ""),
            community_score=community_score,
            rank=rank,
            collection_total=collection_total,
            match_score=match_score,
        )


def candidate_from_bangumi(raw: Any) -> ScrapeCandidate | None:
    """把 Bangumi search/data 的 Subject JSON 转为候选；缺关键字段返回 None。"""
    if not isinstance(raw, dict):
        return None
    source_id = str(raw.get("id") or "").strip()
    name = _clean_text(raw.get("name"))
    name_cn = _clean_text(raw.get("name_cn"))
    title = name_cn or name
    if not source_id or not title:
        return None
    try:
        subject_type = int(raw.get("type") or 0)
    except (TypeError, ValueError):
        subject_type = 0
    images = raw.get("images") if isinstance(raw.get("images"), dict) else {}
    cover_url = ""
    for key in ("large", "common", "medium", "small", "grid"):
        value = str(images.get(key) or "").strip()
        if value:
            cover_url = value
            break
    infobox = _infobox_entries(raw.get("infobox"))
    aliases = _infobox_values(infobox, "别名")
    date = _clean_text(raw.get("date"))
    summary = _clean_text(raw.get("summary") or raw.get("short_summary") or "")
    rating = raw.get("rating") if isinstance(raw.get("rating"), dict) else {}
    try:
        raw_score = float(rating.get("score") or 0.0)
    except (TypeError, ValueError):
        raw_score = 0.0
    try:
        rank_val = int(rating.get("rank") or 0)
    except (TypeError, ValueError):
        rank_val = 0
    collection = raw.get("collection") if isinstance(raw.get("collection"), dict) else {}
    try:
        collection_total = int(raw.get("collection_total") or collection.get("collect") or 0)
    except (TypeError, ValueError):
        collection_total = 0
    return ScrapeCandidate(
        source=BANGUMI_SOURCE,
        source_id=source_id,
        subject_type=subject_type,
        title=title,
        name=name,
        creator=_extract_creator(infobox, subject_type),
        description=summary[:6000],
        tags=_extract_tags(raw.get("tags")),
        aliases=aliases,
        year=_extract_year(date, infobox),
        date=date,
        platform=_clean_text(raw.get("platform")),
        cover_url=cover_url,
        source_url=f"{BANGUMI_WEB_BASE}/subject/{source_id}",
        community_score=raw_score if raw_score > 0 else None,
        rank=rank_val or None,
        collection_total=max(0, collection_total),
    )


def normalize_title_for_match(value: Any) -> str:
    text = unicodedata.normalize("NFKC", str(value or "")).casefold()
    return re.sub(r"[\s\W_]+", "", text, flags=re.UNICODE)


def score_candidate(item_title: str, candidate: ScrapeCandidate) -> float:
    """按条目标题与候选标题/原名/别名计算 0–1 匹配度（保守，不猜同系列其他季）。

    额外识别「艺人 - 歌名」格式：候选标题精确命中歌名且候选作者命中艺人时给 0.97；
    只有短片段包含关系且覆盖比例不足时不抬分，避免把「Beyond - 真的爱你」配到专辑「Beyond」。
    """
    left = normalize_title_for_match(item_title)
    if not left:
        return 0.0
    names = [candidate.title, candidate.name, *candidate.aliases]
    normalized_names = [normalize_title_for_match(name) for name in names]
    best = 0.0
    for right in normalized_names:
        if not right:
            continue
        if left == right:
            score = 1.0
        else:
            ratio = SequenceMatcher(None, left, right).ratio()
            if left in right or right in left:
                shorter = min(len(left), len(right))
                longer = max(len(left), len(right))
                coverage = shorter / max(1, longer)
                if coverage >= 0.75:
                    ratio = max(ratio, 0.68 + 0.27 * coverage)
            score = min(1.0, ratio)
        if score > best:
            best = score
        if best >= 0.999:
            break
    parts = [p.strip() for p in re.split(r"\s*[-–—－|｜]\s*", str(item_title or "")) if p.strip()]
    if len(parts) >= 2:
        song = normalize_title_for_match(parts[-1])
        artist_part = normalize_title_for_match(" ".join(parts[:-1]))
        if song and any(name == song for name in normalized_names if name):
            creator = normalize_title_for_match(candidate.creator)
            if creator and artist_part and (creator == artist_part or creator in artist_part or artist_part in creator):
                best = max(best, 0.97)
            else:
                best = max(best, 0.90)
    return round(best, 4)


def rank_candidates(item_title: str, candidates: Iterable[ScrapeCandidate]) -> list[ScrapeCandidate]:
    """给候选写 match_score 并按匹配度降序返回（同分保持接口原顺序）。"""
    rows = list(candidates or [])
    for index, cand in enumerate(rows):
        cand.match_score = score_candidate(item_title, cand)
    # 同分时用收藏数更高者优先，再保持原顺序；避免仅因接口热度排序影响标题匹配。
    indexed = list(enumerate(rows))
    indexed.sort(key=lambda pair: (-pair[1].match_score, -int(pair[1].collection_total or 0), pair[0]))
    return [cand for _, cand in indexed]


def _same_work_candidate(a: ScrapeCandidate, b: ScrapeCandidate) -> bool:
    """能否证明两个候选是同一作品（视为重复而非二选一）。

    标题、作者、年份、类型都要一致；年份或作者缺失时无法证明等价，宁可返回
    review 让用户确认。同一来源内再比较 platform（TV/剧场版等）；跨来源的
    platform 取值语义不同（如维基百科为“维基百科”），不参与比较。
    """
    if a.source == b.source and a.source_id and a.source_id == b.source_id:
        return True
    title_a = normalize_title_for_match(a.title)
    if not title_a or title_a != normalize_title_for_match(b.title):
        return False
    creator_a = normalize_title_for_match(a.creator)
    if not creator_a or creator_a != normalize_title_for_match(b.creator):
        return False
    if int(a.subject_type or 0) != int(b.subject_type or 0):
        return False
    if a.year is None or a.year != b.year:
        return False
    if a.source == b.source and str(a.platform or "").strip().casefold() != str(b.platform or "").strip().casefold():
        return False
    return True


def choose_best_candidate(
    item_title: str,
    candidates: Iterable[ScrapeCandidate],
) -> tuple[ScrapeCandidate | None, str]:
    """返回 (最佳候选或 None, 状态)。

    状态：matched=可自动匹配；review=需人工确认；not_found=无结果。
    规则：最高分必须达到 AUTO_MATCH_MIN_SCORE，且所有同样达到该分数的候选
    都必须是可证明的同一作品（重复）；只要存在另一个高分不同作品（不同年份/
    季/版本/作者等）或同分候选，就转 review 由用户手选。
    """
    ranked = rank_candidates(item_title, candidates)
    if not ranked:
        return None, "not_found"
    top = ranked[0]
    if top.match_score < AUTO_MATCH_MIN_SCORE:
        return None, "review"
    for other in ranked[1:]:
        if other.match_score < AUTO_MATCH_MIN_SCORE:
            break
        if _same_work_candidate(top, other):
            continue
        return None, "review"
    return top, "matched"


def _cache_key(keyword: str, subject_types: Iterable[int], limit: int) -> str:
    types = ",".join(str(int(t)) for t in subject_types)
    return f"bangumi|{str(keyword or '').strip().casefold()}|{types}|{int(limit)}"


class BangumiClient:
    """Bangumi 公开搜索/封面客户端（线程安全限流；成功结果磁盘缓存）。"""

    def __init__(
        self,
        *,
        timeout: float = BANGUMI_TIMEOUT_SECONDS,
        min_interval: float = BANGUMI_MIN_INTERVAL_SECONDS,
        cache_path: str | Path | None = None,
        cache_ttl: int = BANGUMI_SEARCH_CACHE_TTL,
        max_attempts: int = 2,
        retry_backoff: float = 1.2,
        user_agent: str = BANGUMI_USER_AGENT,
    ):
        self.timeout = max(1.0, float(timeout))
        self.min_interval = max(0.0, float(min_interval))
        self.cache_path = Path(cache_path) if cache_path else None
        self.cache_ttl = int(cache_ttl)
        self.max_attempts = max(1, int(max_attempts))
        self.retry_backoff = max(0.0, float(retry_backoff))
        self.user_agent = str(user_agent)
        self._throttle_lock = threading.Lock()
        self._cache_lock = threading.Lock()
        self._last_request = 0.0
        self._cover_memory: dict[str, bytes] = {}
        self._cache: dict[str, dict] = self._load_cache()

    # --------------------------------------------------------------- cache
    def _load_cache(self) -> dict[str, dict]:
        if self.cache_path is None:
            return {}
        try:
            obj = json.loads(self.cache_path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            return {}
        entries = obj.get("entries") if isinstance(obj, dict) else None
        return entries if isinstance(entries, dict) else {}

    def _save_cache_locked(self) -> None:
        if self.cache_path is None:
            return
        now = time.time()
        with self._cache_lock:
            fresh = {
                key: value
                for key, value in self._cache.items()
                if isinstance(value, dict) and (now - float(value.get("cached_at") or 0)) <= self.cache_ttl
            }
            # 限制条目数量，淘汰最旧缓存。
            if len(fresh) > 400:
                ordered = sorted(fresh.items(), key=lambda kv: float(kv[1].get("cached_at") or 0))
                fresh = dict(ordered[-400:])
            self._cache = fresh
            payload = {"version": 1, "entries": fresh}
        try:
            self.cache_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.cache_path.with_name(self.cache_path.name + ".tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            tmp.replace(self.cache_path)
        except OSError:
            pass

    def _cache_get(self, key: str) -> list[ScrapeCandidate] | None:
        if self.cache_ttl <= 0:
            return None
        with self._cache_lock:
            entry = self._cache.get(key)
            if not isinstance(entry, dict):
                return None
            age = time.time() - float(entry.get("cached_at") or 0)
            if age < 0 or age > self.cache_ttl:
                return None
            raw_candidates = entry.get("candidates")
            if not isinstance(raw_candidates, list):
                return None
            return [ScrapeCandidate.from_dict(item) for item in raw_candidates]

    def _cache_put(self, key: str, candidates: list[ScrapeCandidate]) -> None:
        with self._cache_lock:
            self._cache[key] = {
                "cached_at": time.time(),
                "candidates": [cand.to_dict() for cand in candidates],
            }
        self._save_cache_locked()

    # --------------------------------------------------------------- network
    def _throttle(self) -> None:
        if self.min_interval <= 0:
            return
        with self._throttle_lock:
            now = time.monotonic()
            wait = self.min_interval - (now - self._last_request)
            if wait > 0:
                time.sleep(wait)
            self._last_request = time.monotonic()

    def _request_json(self, method: str, path: str, payload: dict | None = None) -> Any:
        url = f"{BANGUMI_API_BASE}{path}"
        data = None
        headers = {
            "User-Agent": self.user_agent,
            "Accept": "application/json",
            "Referer": BANGUMI_WEB_BASE + "/",
        }
        if payload is not None:
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        last_error: MetadataScrapeError | None = None
        for attempt in range(self.max_attempts):
            self._throttle()
            req = urllib.request.Request(url, data=data, method=method, headers=headers)
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    raw = resp.read()
                try:
                    return json.loads(raw.decode("utf-8"))
                except (UnicodeDecodeError, ValueError) as exc:
                    raise MetadataScrapeError("Bangumi 返回了无法解析的数据") from exc
            except MetadataScrapeError as exc:
                last_error = exc
            except urllib.error.HTTPError as exc:
                last_error = MetadataScrapeError(f"Bangumi 返回 HTTP {exc.code}")
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                reason = str(getattr(exc, "reason", exc))
                last_error = MetadataScrapeError(f"无法连接 Bangumi：{reason[:140]}")
            if attempt + 1 < self.max_attempts and self.retry_backoff > 0:
                time.sleep(self.retry_backoff * (attempt + 1))
        raise last_error or MetadataScrapeError("Bangumi 请求失败")

    def search(
        self,
        keyword: str,
        subject_types: Iterable[int] | None = None,
        *,
        limit: int = BANGUMI_SEARCH_LIMIT,
    ) -> list[ScrapeCandidate]:
        """搜索候选条目；成功结果（包括空结果）写缓存，任何失败都不写缓存。"""
        kw = str(keyword or "").strip()
        if not kw:
            return []
        types = tuple(int(t) for t in (subject_types or ()) if int(t) > 0)
        limit_val = max(1, min(20, int(limit)))
        key = _cache_key(kw, types, limit_val)
        cached = self._cache_get(key)
        if cached is not None:
            return cached
        payload: dict[str, Any] = {"keyword": kw, "sort": "match", "filter": {"nsfw": False}}
        if types:
            payload["filter"]["type"] = list(types)
        data = self._request_json("POST", f"/v0/search/subjects?limit={limit_val}&offset=0", payload)
        raw_items = data.get("data") if isinstance(data, dict) else None
        if not isinstance(raw_items, list):
            raise MetadataScrapeError("Bangumi 搜索返回格式异常")
        candidates: list[ScrapeCandidate] = []
        for raw in raw_items:
            cand = candidate_from_bangumi(raw)
            if cand is not None:
                candidates.append(cand)
        self._cache_put(key, candidates)
        return candidates

    def fetch_cover_bytes(self, url: str, *, max_bytes: int = BANGUMI_COVER_MAX_BYTES) -> bytes:
        """下载封面；仅允许 bgm.tv 域，校验 Content-Type 与大小上限。"""
        raw_url = str(url or "").strip()
        if not raw_url:
            raise MetadataScrapeError("没有封面地址")
        parsed = urllib.parse.urlparse(raw_url)
        host = (parsed.hostname or "").lower()
        if parsed.scheme not in ("http", "https") or not (host == "bgm.tv" or host.endswith(".bgm.tv")):
            raise MetadataScrapeError("封面地址不在 Bangumi 域名内")
        cached = self._cover_memory.get(raw_url)
        if cached is not None:
            return cached
        req = urllib.request.Request(
            raw_url,
            headers={"User-Agent": self.user_agent, "Referer": BANGUMI_WEB_BASE + "/"},
            method="GET",
        )
        try:
            opener = _validated_cover_opener(_is_bangumi_cover_host)
            with opener.open(req, timeout=min(self.timeout, 20.0)) as resp:
                ctype = str(resp.headers.get("Content-Type") or "").lower()
                if ctype and not ctype.startswith("image/"):
                    raise MetadataScrapeError("封面响应不是图片")
                data = resp.read(int(max_bytes) + 1)
        except MetadataScrapeError:
            raise
        except urllib.error.HTTPError as exc:
            raise MetadataScrapeError(f"封面下载失败：HTTP {exc.code}") from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise MetadataScrapeError(f"封面下载失败：{str(exc)[:120]}") from exc
        if not data:
            raise MetadataScrapeError("封面文件为空")
        if len(data) > int(max_bytes):
            raise MetadataScrapeError("封面文件过大")
        if len(self._cover_memory) >= 64:
            self._cover_memory.clear()
        self._cover_memory[raw_url] = data
        return data


# ------------------------------------------------------------------ apply
def _item_meta(item: dict) -> dict:
    try:
        meta = json.loads(str(item.get("meta_json") or "{}"))
        return meta if isinstance(meta, dict) else {}
    except (TypeError, ValueError):
        return {}


def apply_scrape_candidate(
    catalog,
    thumbs,
    item_id: str,
    candidate: ScrapeCandidate | dict,
    *,
    overwrite_existing: bool = False,
    overwrite_manual_cover: bool = False,
    cover_fetcher: Callable[[str], bytes] | None = None,
) -> dict:
    """把候选合并进条目（非破坏写入）。

    - title/creator/description/year：默认只补空；overwrite_existing=True 才覆盖已有非空值。
    - tags：始终保留本地标签，只追加缺失项。
    - 封面：手动封面默认保留；overwrite_manual_cover=True 才替换。下载失败不阻塞字段写入。
    """
    cand = ScrapeCandidate.from_dict(candidate)
    item = catalog.get_item(item_id)
    if item is None:
        raise ValueError(f"条目不存在：{item_id}")
    if not cand.source_id or not cand.title:
        raise ValueError("候选缺少来源 ID 或标题")
    old_meta = _item_meta(item)
    old_title = str(item.get("title") or "")
    old_creator = str(item.get("creator") or "")
    old_desc = str(item.get("description") or "")
    old_year = item.get("year")
    old_cover_mode = str(old_meta.get("cover_mode") or "")
    cover_is_manual = old_cover_mode == "manual"
    cover_allowed = (not cover_is_manual) or bool(overwrite_manual_cover)

    new_title = old_title
    if cand.title and (overwrite_existing or not old_title.strip() or old_title.strip() == "未命名"):
        new_title = cand.title
    new_creator = old_creator
    if cand.creator and (overwrite_existing or not old_creator.strip()):
        new_creator = cand.creator
    new_desc = old_desc
    if cand.description and (overwrite_existing or not old_desc.strip()):
        new_desc = cand.description
    new_year = old_year
    if cand.year and (overwrite_existing or old_year in (None, "", 0, "0")):
        new_year = int(cand.year)

    fields: list[str] = []
    if new_title != old_title:
        fields.append("title")
    if new_creator != old_creator:
        fields.append("creator")
    if new_desc != old_desc:
        fields.append("description")
    if new_year != old_year:
        fields.append("year")
    if fields:
        catalog.update_item(
            item_id, title=new_title, creator=new_creator, description=new_desc
        )
        if new_year != old_year:
            catalog.set_item_year(item_id, new_year)

    current_tags = catalog.get_item_tags(item_id)
    merged_tags = apply_batch_tags(current_tags, cand.tags)
    added_tags = [
        tag for tag in merged_tags
        if tag.casefold() not in {t.casefold() for t in current_tags}
    ]
    if len(merged_tags) != len(current_tags):
        catalog.set_item_tags(item_id, merged_tags)

    cover_applied = False
    cover_error = ""
    if not cover_allowed:
        cover_error = "保留手动封面"
    elif not cand.cover_url:
        cover_error = "候选没有封面"
    else:
        try:
            data = None
            if cover_fetcher is not None:
                data = cover_fetcher(cand.cover_url)
            if data:
                thumbs.set_scraped_cover(
                    item_id,
                    data,
                    source={
                        "source": cand.source,
                        "source_id": cand.source_id,
                        "url": cand.cover_url,
                    },
                )
                cover_applied = True
            else:
                cover_error = "没有下载到封面"
        except Exception as exc:  # 封面失败不阻塞元数据
            cover_error = str(exc)[:160]

    record = {
        "source": cand.source,
        "source_id": cand.source_id,
        "source_url": cand.source_url,
        "title": cand.title,
        "name": cand.name,
        "subject_type": cand.subject_type,
        "community_score": cand.community_score,
        "rank": cand.rank,
        "collection_total": cand.collection_total,
        "tags": cand.tags,
        "applied_at": int(time.time() * 1000),
        "fields": fields,
        "tags_added": added_tags,
        "cover_applied": cover_applied,
    }
    catalog.set_item_meta_keys(item_id, {"metadata_scrape": record})
    if fields or added_tags or cover_applied:
        try:
            catalog.touch_item(item_id)
        except Exception:
            pass
    return {
        "ok": True,
        "item_id": item_id,
        "fields": fields,
        "tags_added": added_tags,
        "cover_applied": cover_applied,
        "cover_error": cover_error,
        "changed": bool(fields or added_tags or cover_applied),
        "source_id": cand.source_id,
        "source": cand.source,
    }


# ------------------------------------------------------------ multi-source
SOURCE_LABELS: dict[str, str] = {
    "bangumi": "Bangumi",
    "netease": "网易云音乐",
    "qqmusic": "QQ音乐",
    "tvmaze": "TVmaze",
    "openlibrary": "Open Library",
    "wikipedia": "维基百科",
}

# 自动匹配优先顺序：先用最擅长该分类的来源；高置信命中即停止，否则继续下一来源。
SOURCE_AUTO_ORDER: dict[str, tuple[str, ...]] = {
    "anime": ("bangumi", "wikipedia"),
    "movie": ("bangumi", "wikipedia"),
    "series": ("bangumi", "tvmaze", "wikipedia"),
    "manga": ("bangumi", "wikipedia"),
    "novel": ("bangumi", "openlibrary", "wikipedia"),
    "book": ("bangumi", "openlibrary", "wikipedia"),
    "music": ("netease", "qqmusic", "wikipedia"),
    "docs": ("bangumi", "openlibrary", "wikipedia"),
}

FAMILY_AUTO_SOURCES: dict[str, tuple[str, ...]] = {
    "video": ("bangumi", "tvmaze", "wikipedia"),
    "comic": ("bangumi", "wikipedia"),
    "ebook": ("bangumi", "openlibrary", "wikipedia"),
    "text": ("bangumi", "openlibrary", "wikipedia"),
    "document": ("bangumi", "openlibrary", "wikipedia"),
    "audio": ("netease", "qqmusic", "wikipedia"),
}

COVER_ALLOWED_HOST_SUFFIXES: tuple[str, ...] = (
    "bgm.tv",
    "music.126.net",
    "gtimg.cn",
    "tvmaze.com",
    "openlibrary.org",
    "wikimedia.org",
)


def auto_sources_for_category(kind: str, family: str = "") -> tuple[str, ...]:
    key = str(kind or "").strip()
    if key in SOURCE_AUTO_ORDER:
        return SOURCE_AUTO_ORDER[key]
    return FAMILY_AUTO_SOURCES.get(str(family or "").strip(), ())


def _year_from_any(value: Any) -> int | None:
    match = re.search(r"(19|20)\d{2}", str(value or ""))
    if match:
        year = int(match.group(0))
        if 1900 <= year <= 2100:
            return year
    return None


def _track_candidate(track: Any, source: str, source_url: str) -> ScrapeCandidate | None:
    title = _clean_text(getattr(track, "title", ""))
    if not title:
        return None
    artist = _clean_text(getattr(track, "artist", ""))
    album = _clean_text(getattr(track, "album", ""))
    year = _year_from_any(getattr(track, "year", ""))
    if year is None:
        year = _year_from_any(getattr(track, "publish_time", ""))
    description_parts: list[str] = []
    if album:
        description_parts.append(f"专辑：{album}")
    if artist:
        description_parts.append(f"歌手：{artist}")
    if year:
        description_parts.append(f"年份：{year}")
    cover = str(getattr(track, "cover_url", "") or "").strip()
    if cover.startswith("http://"):
        cover = "https://" + cover[len("http://"):]
    return ScrapeCandidate(
        source=source,
        source_id=str(getattr(track, "id", "") or ""),
        subject_type=3,
        title=title,
        name=title,
        creator=artist,
        description="\n".join(description_parts),
        tags=[],
        aliases=[],
        year=year,
        date=str(year or ""),
        platform=SOURCE_LABELS.get(source, source),
        cover_url=cover,
        source_url=source_url,
        community_score=None,
        rank=None,
        collection_total=0,
    )


class BangumiSourceAdapter:
    source = "bangumi"

    def __init__(self, client: BangumiClient | None = None):
        self.client = client or BangumiClient(cache_path=None)

    def search(
        self, keyword: str, *, kind: str = "", family: str = "", limit: int = BANGUMI_SEARCH_LIMIT
    ) -> list[ScrapeCandidate]:
        types = subject_types_for_category(kind, family)
        return self.client.search(keyword, types or None, limit=limit)


class NeteaseSourceAdapter:
    source = "netease"

    def __init__(self, client=None):
        self._client = client

    def _get_client(self):
        if self._client is None:
            from .netease_music import NeteaseClient

            self._client = NeteaseClient()
        return self._client

    def search(
        self, keyword: str, *, kind: str = "", family: str = "", limit: int = 8
    ) -> list[ScrapeCandidate]:
        tracks, _more = self._get_client().search_songs(keyword, limit=max(1, min(12, int(limit))))
        out: list[ScrapeCandidate] = []
        for track in tracks[:limit]:
            tid = str(getattr(track, "id", "") or "")
            cand = _track_candidate(track, self.source, f"https://music.163.com/#/song?id={tid}")
            if cand is not None and cand.source_id:
                out.append(cand)
        return out


class QQMusicSourceAdapter:
    source = "qqmusic"

    def __init__(self, client=None):
        self._client = client

    def _get_client(self):
        if self._client is None:
            from .music_providers import QQMusicClient

            self._client = QQMusicClient()
        return self._client

    def search(
        self, keyword: str, *, kind: str = "", family: str = "", limit: int = 8
    ) -> list[ScrapeCandidate]:
        tracks, _more = self._get_client().search_songs(keyword, limit=max(1, min(12, int(limit))))
        out: list[ScrapeCandidate] = []
        for track in tracks[:limit]:
            tid = str(getattr(track, "id", "") or "")
            cand = _track_candidate(track, self.source, f"https://y.qq.com/n/ryqq/songDetail/{tid}")
            if cand is not None and cand.source_id:
                out.append(cand)
        return out


def _fetch_json_url(url: str, *, timeout: float, label: str) -> Any:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": BANGUMI_USER_AGENT,
            "Accept": "application/json",
            "Referer": "https://bgm.tv/" if "bgm.tv" in url else url.split("/", 3)[0] + "//" + url.split("/")[2] + "/",
        },
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=float(timeout)) as resp:
            raw = resp.read()
    except urllib.error.HTTPError as exc:
        raise MetadataScrapeError(f"{label} 返回 HTTP {exc.code}") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise MetadataScrapeError(f"无法连接 {label}：{str(getattr(exc, 'reason', exc))[:120]}") from exc
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise MetadataScrapeError(f"{label} 返回了无法解析的数据") from exc


class TVmazeSourceAdapter:
    source = "tvmaze"

    def __init__(self, *, timeout: float = 20.0):
        self.timeout = float(timeout)

    def search(
        self, keyword: str, *, kind: str = "", family: str = "", limit: int = 8
    ) -> list[ScrapeCandidate]:
        url = "https://api.tvmaze.com/search/shows?" + urllib.parse.urlencode({"q": keyword})
        data = _fetch_json_url(url, timeout=self.timeout, label="TVmaze")
        if not isinstance(data, list):
            raise MetadataScrapeError("TVmaze 搜索返回格式异常")
        out: list[ScrapeCandidate] = []
        for entry in data[: max(1, int(limit))]:
            show = entry.get("show") if isinstance(entry, dict) else None
            if not isinstance(show, dict):
                continue
            name = _clean_text(show.get("name"))
            if not name:
                continue
            image = show.get("image") if isinstance(show.get("image"), dict) else {}
            rating = show.get("rating") if isinstance(show.get("rating"), dict) else {}
            try:
                score = float(rating.get("average") or 0.0)
            except (TypeError, ValueError):
                score = 0.0
            premiered = str(show.get("premiered") or "")
            out.append(ScrapeCandidate(
                source=self.source,
                source_id=str(show.get("id") or ""),
                subject_type=6,
                title=name,
                name=name,
                creator="",
                description=_clean_text(show.get("summary"))[:4000],
                tags=normalize_tag_list(show.get("genres") or [])[:BANGUMI_TAG_LIMIT],
                aliases=[],
                year=_year_from_any(premiered),
                date=premiered,
                platform=_clean_text(show.get("type") or show.get("language") or ""),
                cover_url=str(image.get("original") or image.get("medium") or ""),
                source_url=str(show.get("url") or ""),
                community_score=score if score > 0 else None,
                rank=None,
                collection_total=0,
            ))
        return out


class OpenLibrarySourceAdapter:
    source = "openlibrary"

    def __init__(self, *, timeout: float = 20.0):
        self.timeout = float(timeout)

    def search(
        self, keyword: str, *, kind: str = "", family: str = "", limit: int = 8
    ) -> list[ScrapeCandidate]:
        url = "https://openlibrary.org/search.json?" + urllib.parse.urlencode({
            "q": keyword, "limit": max(1, min(20, int(limit))),
        })
        data = _fetch_json_url(url, timeout=self.timeout, label="Open Library")
        docs = data.get("docs") if isinstance(data, dict) else None
        if not isinstance(docs, list):
            raise MetadataScrapeError("Open Library 搜索返回格式异常")
        out: list[ScrapeCandidate] = []
        for doc in docs[: max(1, int(limit))]:
            if not isinstance(doc, dict):
                continue
            title = _clean_text(doc.get("title"))
            key = str(doc.get("key") or "").strip()
            if not title or not key:
                continue
            authors = [
                _clean_text(a) for a in (doc.get("author_name") or [])
                if _clean_text(a)
            ]
            creator = " / ".join(authors[:3])
            fs = doc.get("first_sentence")
            if isinstance(fs, list):
                description = " ".join(str(x) for x in fs if x)
            else:
                description = str(fs or "")
            description = _clean_text(description)
            year = _year_from_any(doc.get("first_publish_year"))
            if not description:
                bits = []
                if creator:
                    bits.append(f"作者：{creator}")
                if year:
                    bits.append(f"首次出版：{year}")
                description = "\n".join(bits)
            cover_id = doc.get("cover_i")
            cover_url = f"https://covers.openlibrary.org/b/id/{cover_id}-L.jpg" if cover_id else ""
            rating = doc.get("ratings_average")
            try:
                score = float(rating) if rating not in (None, "") else None
            except (TypeError, ValueError):
                score = None
            source_url = f"https://openlibrary.org{key}" if key.startswith("/") else f"https://openlibrary.org/works/{key}"
            out.append(ScrapeCandidate(
                source=self.source,
                source_id=key,
                subject_type=1,
                title=title,
                name=title,
                creator=creator,
                description=description[:4000],
                tags=normalize_tag_list(doc.get("subject") or [])[:BANGUMI_TAG_LIMIT],
                aliases=[],
                year=year,
                date=str(year or ""),
                platform="",
                cover_url=cover_url,
                source_url=source_url,
                community_score=score,
                rank=None,
                collection_total=0,
            ))
        return out


def _wiki_clean_title(title: str) -> str:
    return re.sub(r"\s*[（(][^（）()]*[）)]\s*$", "", str(title or "")).strip() or str(title or "").strip()


def _wiki_claim_entity_ids(claims: dict, prop: str) -> list[str]:
    out: list[str] = []
    for claim in claims.get(prop) or []:
        if not isinstance(claim, dict):
            continue
        snak = claim.get("mainsnak") if isinstance(claim.get("mainsnak"), dict) else {}
        dv = snak.get("datavalue") if isinstance(snak.get("datavalue"), dict) else {}
        value = dv.get("value")
        if isinstance(value, dict) and value.get("id"):
            qid = str(value["id"])
            if qid not in out:
                out.append(qid)
    return out


def _wiki_claim_year(claims: dict, prop: str = "P577") -> int | None:
    years: list[int] = []
    for claim in claims.get(prop) or []:
        if not isinstance(claim, dict):
            continue
        snak = claim.get("mainsnak") if isinstance(claim.get("mainsnak"), dict) else {}
        dv = snak.get("datavalue") if isinstance(snak.get("datavalue"), dict) else {}
        value = dv.get("value")
        if isinstance(value, dict):
            match = re.match(r"[+-](\d{4})", str(value.get("time") or ""))
            if match:
                year = int(match.group(1))
                if 1800 <= year <= 2100:
                    years.append(year)
    return min(years) if years else None


def _wiki_image_from_claims(claims: dict) -> str:
    for filename in _wiki_claim_entity_ids_text(claims, "P18"):
        return (
            "https://commons.wikimedia.org/wiki/Special:FilePath/"
            + urllib.parse.quote(filename)
            + "?width=600"
        )
    return ""


def _wiki_claim_entity_ids_text(claims: dict, prop: str) -> list[str]:
    out: list[str] = []
    for claim in claims.get(prop) or []:
        if not isinstance(claim, dict):
            continue
        snak = claim.get("mainsnak") if isinstance(claim.get("mainsnak"), dict) else {}
        dv = snak.get("datavalue") if isinstance(snak.get("datavalue"), dict) else {}
        value = dv.get("value")
        if isinstance(value, str) and value.strip():
            out.append(value.strip())
    return out


class WikipediaSourceAdapter:
    """中文维基百科（搜索/简介/封面）+ Wikidata（导演/作者/年份/类型）。"""

    source = "wikipedia"
    API = "https://zh.wikipedia.org/w/api.php"
    WIKIDATA_API = "https://www.wikidata.org/w/api.php"

    def __init__(self, *, timeout: float = 20.0, min_interval: float = 0.5):
        self.timeout = float(timeout)
        self.min_interval = max(0.0, float(min_interval))
        self._throttle_lock = threading.Lock()
        self._last_call = 0.0

    def _throttle(self) -> None:
        if self.min_interval <= 0:
            return
        with self._throttle_lock:
            now = time.monotonic()
            wait = self.min_interval - (now - self._last_call)
            if wait > 0:
                time.sleep(wait)
            self._last_call = time.monotonic()

    @staticmethod
    def _subject_type_for_kind(kind: str) -> int:
        return {
            "anime": 2, "movie": 6, "series": 6,
            "manga": 1, "novel": 1, "book": 1, "docs": 1,
            "music": 3,
        }.get(str(kind or ""), 0)

    @staticmethod
    def _creator_props(kind: str) -> tuple[str, ...]:
        if kind == "music":
            return ("P175", "P86", "P50", "P170")
        if kind in ("book", "novel", "manga", "docs"):
            return ("P50", "P170", "P98")
        if kind in ("movie", "series", "anime"):
            return ("P57", "P170", "P86")
        return ("P57", "P50", "P170", "P175", "P86", "P178")

    def search(
        self, keyword: str, *, kind: str = "", family: str = "", limit: int = 8
    ) -> list[ScrapeCandidate]:
        params = {
            "action": "query",
            "generator": "search",
            "gsrsearch": keyword,
            "gsrlimit": str(max(1, min(20, int(limit)))),
            "gsrnamespace": "0",
            "prop": "pageimages|extracts|info|pageprops",
            "piprop": "thumbnail|original",
            "pithumbsize": "600",
            "pilicense": "any",
            "inprop": "url",
            "exintro": "1",
            "explaintext": "1",
            "variant": "zh-cn",
            "format": "json",
            "formatversion": "2",
        }
        url = self.API + "?" + urllib.parse.urlencode(params)
        self._throttle()
        data = _fetch_json_url(url, timeout=self.timeout, label="维基百科")
        pages_raw = data.get("query", {}).get("pages") if isinstance(data, dict) else None
        if not isinstance(pages_raw, list):
            raise MetadataScrapeError("维基百科搜索返回格式异常")
        pages = sorted(
            [p for p in pages_raw if isinstance(p, dict)],
            key=lambda p: int(p.get("index") or 9999),
        )
        pages = [p for p in pages if self._is_article(p)][: max(1, int(limit))]
        if not pages:
            return []

        qids = [
            str((p.get("pageprops") or {}).get("wikibase_item") or "")
            for p in pages
        ]
        qids = [q for q in qids if q]
        claims_by_qid: dict[str, dict] = {}
        labels_by_qid: dict[str, str] = {}
        label_map: dict[str, str] = {}
        if qids:
            wd_url = self.WIKIDATA_API + "?" + urllib.parse.urlencode({
                "action": "wbgetentities",
                "ids": "|".join(qids),
                "props": "claims|labels",
                "languages": "zh|zh-cn|zh-hans|en",
                "format": "json",
            })
            self._throttle()
            try:
                wd = _fetch_json_url(wd_url, timeout=self.timeout, label="Wikidata")
            except MetadataScrapeError:
                # 百科正文/封面仍可用；Wikidata 限流或临时不可用时不拖垮整个来源。
                wd = {}
            entities = wd.get("entities") if isinstance(wd, dict) else {}
            entities = entities if isinstance(entities, dict) else {}
            referenced: set[str] = set()
            for qid in qids:
                ent = entities.get(qid) if isinstance(entities.get(qid), dict) else {}
                claims = ent.get("claims") if isinstance(ent.get("claims"), dict) else {}
                claims_by_qid[qid] = claims
                labels = ent.get("labels") if isinstance(ent.get("labels"), dict) else {}
                for lang in ("zh-cn", "zh-hans", "zh", "en"):
                    row = labels.get(lang)
                    if isinstance(row, dict) and row.get("value"):
                        labels_by_qid[qid] = _clean_text(row["value"])
                        break
                for prop in ("P57", "P50", "P170", "P175", "P86", "P178", "P136", "P98"):
                    for rid in _wiki_claim_entity_ids(claims, prop):
                        referenced.add(rid)
            ref_list = sorted(referenced)
            for start in range(0, min(len(ref_list), 200), 50):
                chunk = ref_list[start:start + 50]
                if not chunk:
                    continue
                lab_url = self.WIKIDATA_API + "?" + urllib.parse.urlencode({
                    "action": "wbgetentities",
                    "ids": "|".join(chunk),
                    "props": "labels",
                    "languages": "zh|zh-cn|zh-hans|en",
                    "format": "json",
                })
                self._throttle()
                try:
                    lab = _fetch_json_url(lab_url, timeout=self.timeout, label="Wikidata")
                except MetadataScrapeError:
                    continue
                for rid, ent in (lab.get("entities") or {}).items():
                    if not isinstance(ent, dict):
                        continue
                    labels = ent.get("labels") if isinstance(ent.get("labels"), dict) else {}
                    for lang in ("zh-cn", "zh-hans", "zh", "en"):
                        row = labels.get(lang)
                        if isinstance(row, dict) and row.get("value"):
                            label_map[str(rid)] = _clean_text(row["value"])
                            break

        out: list[ScrapeCandidate] = []
        subject_type = self._subject_type_for_kind(kind)
        for page in pages:
            page_title = _clean_text(page.get("title"))
            extract = _clean_text(page.get("extract") or "")
            qid = str((page.get("pageprops") or {}).get("wikibase_item") or "")
            claims = claims_by_qid.get(qid, {})
            base_title = _wiki_clean_title(page_title)
            match_start = re.match(r"^《([^》]{1,60})》", extract)
            display_title = _clean_text(match_start.group(1)) if match_start else base_title
            aliases: list[str] = []
            for value in (
                page_title, base_title, display_title, labels_by_qid.get(qid, "")
            ):
                if value and value not in aliases:
                    aliases.append(value)
            creator = ""
            for prop in self._creator_props(str(kind or "")):
                ids = _wiki_claim_entity_ids(claims, prop)
                names = [label_map.get(rid, "") for rid in ids if label_map.get(rid)]
                if names:
                    creator = " / ".join(dict.fromkeys(names))[:240]
                    break
            year = (
                _wiki_claim_year(claims, "P577")
                or _wiki_claim_year(claims, "P571")
                or _year_from_any(extract)
            )
            genres = normalize_tag_list([
                label_map.get(rid, "")
                for rid in _wiki_claim_entity_ids(claims, "P136")
                if label_map.get(rid)
            ])[:BANGUMI_TAG_LIMIT]
            image = page.get("thumbnail") if isinstance(page.get("thumbnail"), dict) else {}
            original = page.get("original") if isinstance(page.get("original"), dict) else {}
            cover_url = str(original.get("source") or image.get("source") or "").strip()
            if cover_url:
                cover_url = cover_url.split("?", 1)[0]
            if not cover_url:
                cover_url = _wiki_image_from_claims(claims)
            fullurl = str(page.get("fullurl") or "").strip()
            if not fullurl:
                fullurl = "https://zh.wikipedia.org/wiki/" + urllib.parse.quote(page_title)
            out.append(ScrapeCandidate(
                source=self.source,
                source_id=qid or f"page:{page.get('pageid') or page_title}",
                subject_type=subject_type,
                title=display_title or page_title,
                name=page_title,
                creator=creator,
                description=extract[:4000],
                tags=genres,
                aliases=aliases,
                year=year,
                date=str(year or ""),
                platform="维基百科",
                cover_url=cover_url,
                source_url=fullurl,
                community_score=None,
                rank=None,
                collection_total=0,
            ))
        return out

    @staticmethod
    def _is_article(page: dict) -> bool:
        title = _clean_text(page.get("title"))
        if not title:
            return False
        props = page.get("pageprops") if isinstance(page.get("pageprops"), dict) else {}
        if "disambiguation" in props or "消歧义" in title or "消歧義" in title:
            return False
        extract = _clean_text(page.get("extract") or "")
        if extract.startswith("可以指") or extract.startswith("可以指："):
            return False
        return True


class MetadataScrapeService:
    """多来源搜索门面：分类自动选源、按来源手动搜索、统一缓存与封面下载。"""

    def __init__(
        self,
        *,
        adapters: dict[str, Any] | None = None,
        cache_path: str | Path | None = None,
        cache_ttl: int = BANGUMI_SEARCH_CACHE_TTL,
        timeout: float = BANGUMI_TIMEOUT_SECONDS,
    ):
        self.adapters: dict[str, Any] = dict(adapters) if adapters is not None else {
            "bangumi": BangumiSourceAdapter(),
            "netease": NeteaseSourceAdapter(),
            "qqmusic": QQMusicSourceAdapter(),
            "tvmaze": TVmazeSourceAdapter(timeout=timeout),
            "openlibrary": OpenLibrarySourceAdapter(timeout=timeout),
            "wikipedia": WikipediaSourceAdapter(timeout=timeout),
        }
        self.cache_path = Path(cache_path) if cache_path else None
        self.cache_ttl = int(cache_ttl)
        self.timeout = float(timeout)
        self._cache_lock = threading.Lock()
        self._cover_memory: dict[str, bytes] = {}
        self._cache: dict[str, dict] = self._load_cache()

    def _load_cache(self) -> dict[str, dict]:
        if self.cache_path is None:
            return {}
        try:
            obj = json.loads(self.cache_path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            return {}
        entries = obj.get("entries") if isinstance(obj, dict) else None
        return entries if isinstance(entries, dict) else {}

    def _save_cache(self) -> None:
        if self.cache_path is None:
            return
        now = time.time()
        with self._cache_lock:
            fresh = {
                k: v for k, v in self._cache.items()
                if isinstance(v, dict) and (now - float(v.get("cached_at") or 0)) <= self.cache_ttl
            }
            if len(fresh) > 600:
                ordered = sorted(fresh.items(), key=lambda kv: float(kv[1].get("cached_at") or 0))
                fresh = dict(ordered[-600:])
            self._cache = fresh
            payload = {"version": 1, "entries": fresh}
        try:
            self.cache_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.cache_path.with_name(self.cache_path.name + ".tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            tmp.replace(self.cache_path)
        except OSError:
            pass

    def _cache_key(self, source: str, keyword: str, kind: str, family: str, limit: int) -> str:
        return f"{source}|{keyword.casefold()}|{kind}|{family}|{int(limit)}"

    def _cache_get(self, key: str) -> list[ScrapeCandidate] | None:
        if self.cache_ttl <= 0:
            return None
        with self._cache_lock:
            entry = self._cache.get(key)
            if not isinstance(entry, dict):
                return None
            age = time.time() - float(entry.get("cached_at") or 0)
            if age < 0 or age > self.cache_ttl:
                return None
            rows = entry.get("candidates")
            if not isinstance(rows, list):
                return None
            return [ScrapeCandidate.from_dict(row) for row in rows]

    def _cache_put(self, key: str, candidates: list[ScrapeCandidate]) -> None:
        with self._cache_lock:
            self._cache[key] = {
                "cached_at": time.time(),
                "candidates": [cand.to_dict() for cand in candidates],
            }
        self._save_cache()

    def source_list(self) -> list[tuple[str, str]]:
        return [(src, SOURCE_LABELS.get(src, src)) for src in self.adapters]

    def label_for(self, source: str) -> str:
        return SOURCE_LABELS.get(str(source or ""), str(source or ""))

    def auto_sources(self, kind: str, family: str = "") -> tuple[str, ...]:
        return tuple(
            src for src in auto_sources_for_category(kind, family) if src in self.adapters
        )

    def search(
        self,
        source: str,
        keyword: str,
        *,
        kind: str = "",
        family: str = "",
        limit: int = 8,
    ) -> list[ScrapeCandidate]:
        source = str(source or "").strip()
        kw = str(keyword or "").strip()
        if not kw:
            return []
        adapter = self.adapters.get(source)
        if adapter is None:
            raise MetadataScrapeError(f"未知来源：{source}")
        lim = max(1, min(20, int(limit)))
        key = self._cache_key(source, kw, str(kind or ""), str(family or ""), lim)
        cached = self._cache_get(key)
        if cached is not None:
            return cached
        try:
            candidates = adapter.search(kw, kind=kind, family=family, limit=lim)
        except MetadataScrapeError:
            raise
        except Exception as exc:
            raise MetadataScrapeError(f"{self.label_for(source)}搜索失败：{str(exc)[:140]}") from exc
        candidates = [cand for cand in (candidates or []) if isinstance(cand, ScrapeCandidate)]
        for cand in candidates:
            if not cand.source:
                cand.source = source
        self._cache_put(key, candidates)
        return candidates

    def search_auto(
        self,
        keyword: str,
        *,
        kind: str = "",
        family: str = "",
        limit: int = 8,
        early_stop: bool = True,
    ) -> tuple[list[ScrapeCandidate], list[str], bool]:
        """按分类顺序搜索；某来源有高置信命中（≥0.90）可提前停止，失败记录错误但继续其它来源。"""
        sources = self.auto_sources(kind, family)
        if not sources:
            return [], ["该分类没有可用的自动来源，请手动选择来源或使用手动填写"], False
        collected: list[ScrapeCandidate] = []
        errors: list[str] = []
        any_ok = False
        for source in sources:
            try:
                cands = self.search(source, keyword, kind=kind, family=family, limit=limit)
            except MetadataScrapeError as exc:
                errors.append(f"{self.label_for(source)}：{exc}")
                continue
            except Exception as exc:  # pragma: no cover - 防御性
                errors.append(f"{self.label_for(source)}：{str(exc)[:120]}")
                continue
            any_ok = True
            collected.extend(cands)
            if early_stop and cands:
                best, state = choose_best_candidate(keyword, collected)
                if state == "matched" and best is not None and best.match_score >= 0.90:
                    break
        return collected, errors, any_ok

    def fetch_cover_bytes(self, url: str, *, max_bytes: int = BANGUMI_COVER_MAX_BYTES) -> bytes:
        raw_url = str(url or "").strip()
        if not raw_url:
            raise MetadataScrapeError("没有封面地址")
        parsed = urllib.parse.urlparse(raw_url)
        host = (parsed.hostname or "").lower()
        if parsed.scheme not in ("http", "https"):
            raise MetadataScrapeError("不支持的封面地址")
        if host == "bgm.tv" or host.endswith(".bgm.tv"):
            adapter = self.adapters.get("bangumi")
            client = getattr(adapter, "client", None)
            if client is not None and hasattr(client, "fetch_cover_bytes"):
                return client.fetch_cover_bytes(raw_url)
        if not any(host == suffix or host.endswith("." + suffix) for suffix in COVER_ALLOWED_HOST_SUFFIXES):
            raise MetadataScrapeError("封面地址不在已支持来源域名内")
        cached = self._cover_memory.get(raw_url)
        if cached is not None:
            return cached
        req = urllib.request.Request(
            raw_url, headers={"User-Agent": BANGUMI_USER_AGENT}, method="GET"
        )
        try:
            opener = _validated_cover_opener(_is_configured_cover_host)
            with opener.open(req, timeout=min(self.timeout, 20.0)) as resp:
                ctype = str(resp.headers.get("Content-Type") or "").lower()
                if ctype and not ctype.startswith("image/"):
                    raise MetadataScrapeError("封面响应不是图片")
                data = resp.read(int(max_bytes) + 1)
        except MetadataScrapeError:
            raise
        except urllib.error.HTTPError as exc:
            raise MetadataScrapeError(f"封面下载失败：HTTP {exc.code}") from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise MetadataScrapeError(f"封面下载失败：{str(exc)[:120]}") from exc
        if not data:
            raise MetadataScrapeError("封面文件为空")
        if len(data) > int(max_bytes):
            raise MetadataScrapeError("封面文件过大")
        if len(self._cover_memory) >= 64:
            self._cover_memory.clear()
        self._cover_memory[raw_url] = data
        return data


def apply_manual_metadata(
    catalog,
    thumbs,
    item_id: str,
    *,
    title: str,
    creator: str = "",
    description: str = "",
    year: int | str | None = None,
    tags: list[str] | str | None = None,
    cover_path: str | Path | None = None,
    clear_cover: bool = False,
) -> dict:
    """手动填写/编辑条目元数据（不经过外部来源）；标签按用户输入完整替换。"""
    item = catalog.get_item(item_id)
    if item is None:
        raise ValueError(f"条目不存在：{item_id}")
    new_title = str(title or "").strip() or "未命名"
    new_creator = str(creator or "").strip()
    new_description = str(description or "").strip()
    year_val: int | None
    if year in (None, "", 0, "0"):
        year_val = None
    else:
        try:
            year_val = int(year)
        except (TypeError, ValueError) as exc:
            raise ValueError("年份必须是 1000–9999 的整数或留空") from exc
        if not (1000 <= year_val <= 9999):
            raise ValueError("年份必须是 1000–9999 的整数或留空")
    old_title = str(item.get("title") or "")
    old_creator = str(item.get("creator") or "")
    old_desc = str(item.get("description") or "")
    old_year = item.get("year")
    fields: list[str] = []
    if new_title != old_title:
        fields.append("title")
    if new_creator != old_creator:
        fields.append("creator")
    if new_description != old_desc:
        fields.append("description")
    if year_val != old_year:
        fields.append("year")
    if fields:
        catalog.update_item(
            item_id, title=new_title, creator=new_creator, description=new_description
        )
        if year_val != old_year:
            catalog.set_item_year(item_id, year_val)
    old_tags = catalog.get_item_tags(item_id)
    new_tags = normalize_tag_list(tags or [])
    if [t.casefold() for t in new_tags] != [t.casefold() for t in old_tags]:
        catalog.set_item_tags(item_id, new_tags)
        fields.append("tags")
    cover_applied = False
    cover_error = ""
    cover_action = ""
    if clear_cover:
        try:
            thumbs.restore_auto_cover(item_id)
            cover_action = "auto"
            cover_applied = True
        except Exception as exc:
            cover_error = str(exc)[:160]
    elif cover_path:
        try:
            thumbs.set_manual_cover(item_id, cover_path)
            cover_action = "manual"
            cover_applied = True
        except Exception as exc:
            cover_error = str(exc)[:160]
    record = {
        "source": "manual",
        "source_id": "",
        "source_url": "",
        "title": new_title,
        "name": "",
        "subject_type": 0,
        "community_score": None,
        "rank": None,
        "collection_total": 0,
        "tags": new_tags,
        "applied_at": int(time.time() * 1000),
        "fields": fields,
        "tags_added": [],
        "cover_applied": cover_applied,
        "cover_action": cover_action,
    }
    catalog.set_item_meta_keys(item_id, {"metadata_scrape": record})
    if fields or cover_applied:
        try:
            catalog.touch_item(item_id)
        except Exception:
            pass
    return {
        "ok": True,
        "item_id": item_id,
        "fields": fields,
        "cover_applied": cover_applied,
        "cover_error": cover_error,
        "changed": bool(fields or cover_applied),
        "source": "manual",
    }
