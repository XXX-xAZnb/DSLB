"""订阅检查与任务创建的业务编排（来源无关）。

职责：订阅 CRUD 校验 → 抓取候选 → 去重（订阅内 / 跨订阅）→ 规则过滤 → 建任务 → 入队。
真实来源适配器在批次 3 接入；批次 2 用假源 + 假后端验证这条链路。
"""
from __future__ import annotations

import time
from typing import Any, Callable, Iterable, Mapping

from . import handoff as handoff_contract
from .db import Database
from .kinds import DSLB_KINDS, draft_kind_and_meta, normalize_media_type
from .models import (
    Candidate,
    CheckReport,
    DownloadBackend,
    DownloadTask,
    RecoverReport,
    SourceAdapter,
    Subscription,
    TaskStatus,
)
from .paths import AppPaths
from .queue import TaskQueue
from .redact import redact_text
from .rules import (
    RuleError,
    RuleSet,
    normalize_url,
    parse_episode,
    parse_season,
    render_title,
    title_episode_key,
)

DEFAULT_SETTINGS: dict[str, Any] = {
    "default_backend": "native",
    "cross_dedup_keys": ["url"],
    "auto_enqueue": True,
}
CROSS_DEDUP_MODES: tuple[str, ...] = ("url", "title_episode")
FIRST_RUN_MODES: tuple[str, ...] = ("all", "baseline", "latest")
DEFAULT_FIRST_RUN_LIMIT = 3
# 订阅 extra.backend 可选的下载后端（0.9.0：内置统一引擎）
SUBSCRIPTION_BACKENDS: tuple[str, ...] = ("native",)
LEGACY_BACKEND_ALIASES: dict[str, str] = {
    "aria2": "native",
    "ytdlp": "native",
}


def _normalize_extra(extra: dict[str, Any] | None) -> dict[str, Any]:
    """订阅 extra 的公共校验（敏感键 + 首次范围策略），不改 DB schema。"""
    extra_dict = dict(extra or {})
    hits = handoff_contract.find_secret_keys(extra_dict, "extra")
    if hits:
        raise ValueError("订阅 extra 不得包含敏感键（请改用凭据引用）: " + ", ".join(hits))
    if "first_run" in extra_dict:
        mode = str(extra_dict.get("first_run") or "all").strip().lower()
        if mode not in FIRST_RUN_MODES:
            raise ValueError("extra.first_run 只能是 all / baseline / latest")
        extra_dict["first_run"] = mode
    if "first_run_limit" in extra_dict:
        raw_limit = extra_dict.get("first_run_limit")
        if isinstance(raw_limit, bool):
            raise ValueError("extra.first_run_limit 必须是 >= 1 的整数")
        try:
            limit = int(raw_limit)
        except (TypeError, ValueError) as exc:
            raise ValueError("extra.first_run_limit 必须是 >= 1 的整数") from exc
        if limit < 1:
            raise ValueError("extra.first_run_limit 必须是 >= 1 的整数")
        extra_dict["first_run_limit"] = limit
    if extra_dict.get("first_run") == "latest" and "first_run_limit" not in extra_dict:
        extra_dict["first_run_limit"] = DEFAULT_FIRST_RUN_LIMIT
    if "backend" in extra_dict:
        backend_value = str(extra_dict.get("backend") or "").strip().lower()
        backend_value = LEGACY_BACKEND_ALIASES.get(backend_value, backend_value)
        if not backend_value:
            extra_dict.pop("backend", None)
        elif backend_value not in SUBSCRIPTION_BACKENDS:
            raise ValueError("extra.backend 只能是 native")
        else:
            extra_dict["backend"] = backend_value
    return extra_dict


def _dedupe_tags(tags: Iterable[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for tag in tags or ():
        text = str(tag).strip()
        if not text:
            continue
        folded = text.casefold()
        if folded in seen:
            continue
        seen.add(folded)
        out.append(text)
    return out


class DownloaderService:
    def __init__(
        self,
        db: Database,
        paths: AppPaths,
        *,
        sources: Mapping[str, SourceAdapter] | None = None,
        backends: Mapping[str, DownloadBackend] | None = None,
        max_concurrent: int = 2,
        now_ms: Callable[[], int] | None = None,
    ):
        self.db = db
        self.paths = paths
        self.sources: dict[str, SourceAdapter] = dict(sources or {})
        self.backends: dict[str, DownloadBackend] = dict(backends or {})
        self._now = now_ms or (lambda: int(time.time() * 1000))
        self.queue = TaskQueue(
            db,
            self.backends,
            staging_root=paths.staging_dir,
            max_concurrent=max_concurrent,
            now_ms=now_ms,
        )

    def _now_ms(self) -> int:
        return int(self._now())

    # ------------------------------------------------------------------ 订阅

    def _normalize_subscription_inputs(
        self,
        *,
        name: str,
        media_type: str,
        source_type: str,
        source_url: str,
        target_kind: str | None = None,
        extra: dict[str, Any] | None = None,
        interval_min: int = 60,
        rules: dict[str, Any] | None = None,
        tags: Iterable[str] | None = None,
        title_template: str = "",
    ) -> dict[str, Any]:
        """校验并归一化订阅输入；创建订阅与「新建预览」共用，保证口径一致。"""
        if not str(name or "").strip():
            raise ValueError("订阅名称不能为空")
        if not str(source_type or "").strip():
            raise ValueError("来源类型不能为空")
        if not str(source_url or "").strip():
            raise ValueError("来源地址不能为空")
        media_key = normalize_media_type(media_type)
        if target_kind is not None and target_kind not in DSLB_KINDS:
            raise ValueError(f"未知 DSLB kind: {target_kind!r}")
        try:
            interval = int(interval_min)
        except (TypeError, ValueError) as exc:
            raise ValueError("抓取间隔必须是整数分钟") from exc
        if interval < 1:
            raise ValueError("抓取间隔必须 >= 1 分钟")
        rule_set = RuleSet.from_dict(rules or {})  # RuleError 是 ValueError 子类
        extra_dict = _normalize_extra(extra)
        return {
            "name": str(name).strip(),
            "media_type": media_key,
            "source_type": str(source_type).strip(),
            "source_url": str(source_url).strip(),
            "target_kind": target_kind,
            "extra": extra_dict,
            "interval_min": interval,
            "rules": rule_set.to_dict(),
            "tags": _dedupe_tags(tags or ()),
            "title_template": str(title_template or ""),
        }

    def create_subscription(
        self,
        *,
        name: str,
        media_type: str,
        source_type: str,
        source_url: str,
        enabled: bool = True,
        target_kind: str | None = None,
        extra: dict[str, Any] | None = None,
        interval_min: int = 60,
        rules: dict[str, Any] | None = None,
        tags: Iterable[str] | None = None,
        title_template: str = "",
        id: str | None = None,
        now_ms: int | None = None,
    ) -> Subscription:
        fields = self._normalize_subscription_inputs(
            name=name,
            media_type=media_type,
            source_type=source_type,
            source_url=source_url,
            target_kind=target_kind,
            extra=extra,
            interval_min=interval_min,
            rules=rules,
            tags=tags,
            title_template=title_template,
        )
        return self.db.add_subscription(**fields, enabled=bool(enabled), id=id, now_ms=now_ms)

    def preview_new_subscription(
        self,
        *,
        source_type: str,
        source_url: str,
        name: str = "预览",
        media_type: str = "anime",
        target_kind: str | None = None,
        extra: dict[str, Any] | None = None,
        interval_min: int = 60,
        rules: dict[str, Any] | None = None,
        tags: Iterable[str] | None = None,
        title_template: str = "",
        now_ms: int | None = None,
    ) -> CheckReport:
        """按「尚未保存的订阅参数」做一次预览检查（dry-run：不写库、不建任务、不更新订阅）。"""
        fields = self._normalize_subscription_inputs(
            name=name,
            media_type=media_type,
            source_type=source_type,
            source_url=source_url,
            target_kind=target_kind,
            extra=extra,
            interval_min=interval_min,
            rules=rules,
            tags=tags,
            title_template=title_template,
        )
        now = self._now_ms() if now_ms is None else int(now_ms)
        sub = Subscription(id="__preview__", enabled=True, **fields)
        return self._check_subscription_object(sub, now=now, preview=True)

    def update_subscription(
        self, subscription_id: str, *, now_ms: int | None = None, **fields: Any
    ) -> Subscription:
        if self.db.get_subscription(subscription_id) is None:
            raise KeyError(f"订阅不存在: {subscription_id}")
        changes: dict[str, Any] = dict(fields)
        if "name" in changes:
            if not str(changes["name"] or "").strip():
                raise ValueError("订阅名称不能为空")
            changes["name"] = str(changes["name"]).strip()
        if "media_type" in changes:
            changes["media_type"] = normalize_media_type(changes["media_type"])
        if "target_kind" in changes and changes["target_kind"] is not None:
            if changes["target_kind"] not in DSLB_KINDS:
                raise ValueError(f"未知 DSLB kind: {changes['target_kind']!r}")
        if "interval_min" in changes:
            try:
                changes["interval_min"] = int(changes["interval_min"])
            except (TypeError, ValueError) as exc:
                raise ValueError("抓取间隔必须是整数分钟") from exc
            if changes["interval_min"] < 1:
                raise ValueError("抓取间隔必须 >= 1 分钟")
        if "rules" in changes:
            changes["rules"] = RuleSet.from_dict(changes["rules"] or {}).to_dict()
        if "extra" in changes:
            changes["extra"] = _normalize_extra(changes["extra"])
        if "tags" in changes:
            changes["tags"] = _dedupe_tags(changes["tags"] or ())
        if "title_template" in changes:
            changes["title_template"] = str(changes["title_template"] or "")
        return self.db.update_subscription(subscription_id, now_ms=now_ms, **changes)

    # ------------------------------------------------------------------ 检查

    def _cross_dedup_keys(self) -> list[str]:
        raw = self.db.get_setting("cross_dedup_keys", DEFAULT_SETTINGS["cross_dedup_keys"])
        if not isinstance(raw, list):
            return list(DEFAULT_SETTINGS["cross_dedup_keys"])
        return [str(key) for key in raw if str(key) in CROSS_DEDUP_MODES]

    def _default_backend(self) -> str:
        value = str(
            self.db.get_setting("default_backend", DEFAULT_SETTINGS["default_backend"]) or ""
        ).strip().lower()
        value = LEGACY_BACKEND_ALIASES.get(value, value)
        if value == "qbittorrent":
            value = "native"
        return value or "native"

    def _auto_enqueue(self) -> bool:
        return bool(self.db.get_setting("auto_enqueue", DEFAULT_SETTINGS["auto_enqueue"]))

    def _fail_check(
        self,
        sub: Subscription,
        message: str,
        now: int,
        report: CheckReport,
        *,
        persist: bool = True,
    ) -> CheckReport:
        safe = redact_text(message)
        report.status = "error"
        report.error = safe
        if persist:
            self.db.touch_subscription_checked(
                sub.id, checked_at_ms=now, status="error", error=safe
            )
        return report

    def check_subscription(
        self,
        subscription_id: str,
        *,
        now_ms: int | None = None,
        preview: bool = False,
    ) -> CheckReport:
        """立即检查一个订阅：抓取 → 去重 → 规则 → 建任务 → 自动入队。

        preview=True 是 dry-run：只返回报告与 preview_items，不写抓取记录/任务/订阅状态。
        """
        now = self._now_ms() if now_ms is None else int(now_ms)
        sub = self.db.get_subscription(subscription_id)
        if sub is None:
            raise KeyError(f"订阅不存在: {subscription_id}")
        return self._check_subscription_object(sub, now=now, preview=preview)

    def _check_subscription_object(
        self, sub: Subscription, *, now: int, preview: bool
    ) -> CheckReport:
        report = CheckReport(subscription_id=sub.id, preview=preview)
        adapter = self.sources.get(sub.source_type)
        if adapter is None:
            return self._fail_check(
                sub,
                f"未注册来源适配器: {sub.source_type}",
                now,
                report,
                persist=not preview,
            )
        try:
            rules = RuleSet.from_dict(sub.rules or {})
        except RuleError as exc:
            return self._fail_check(
                sub, f"规则无效: {exc}", now, report, persist=not preview
            )
        try:
            candidates = list(adapter.fetch(sub) or [])
        except Exception as exc:  # 单个来源失败不影响其他订阅/任务
            return self._fail_check(
                sub, f"抓取失败: {exc}", now, report, persist=not preview
            )
        report.fetched = len(candidates)

        cross_keys = self._cross_dedup_keys()
        max_items = rules.max_items_per_check
        auto_enqueue = False if preview else self._auto_enqueue()
        default_backend = self._default_backend()
        adapter_source_type = str(getattr(adapter, "source_type", "") or sub.source_type)
        pending_keys: set[str] = set()
        extra = sub.extra or {}
        subscription_backend = str(extra.get("backend") or "").strip().lower()
        subscription_backend = LEGACY_BACKEND_ALIASES.get(subscription_backend, subscription_backend)
        if subscription_backend not in SUBSCRIPTION_BACKENDS:
            subscription_backend = default_backend
        first_check = (not preview) and sub.last_checked_at_ms is None
        first_run = str(extra.get("first_run") or "all").strip().lower()
        if first_run not in FIRST_RUN_MODES:
            first_run = "all"
        try:
            first_run_limit = max(1, int(extra.get("first_run_limit", DEFAULT_FIRST_RUN_LIMIT)))
        except (TypeError, ValueError):
            first_run_limit = DEFAULT_FIRST_RUN_LIMIT
        first_run_accepted = 0

        for cand in candidates:
            title = str(cand.title or "").strip()
            url = str(cand.url or "").strip()
            if not url:
                report.skipped_rule += 1
                report.add_reason("missing_url")
                continue
            if not title:
                title = url
            cand.title = title
            cand.url = url
            # 归一化媒体类型 / 来源类型（候选可覆盖订阅的媒体类型）
            candidate_media = str(cand.media_type or "").strip()
            if candidate_media:
                try:
                    candidate_media = normalize_media_type(candidate_media)
                except ValueError:
                    pass
            else:
                candidate_media = sub.media_type
            cand.media_type = candidate_media
            cand.source_type = str(cand.source_type or adapter_source_type)

            guid = str(cand.guid or "").strip()
            norm_url = normalize_url(url)
            title_key = title_episode_key(title)
            dedup_key = f"g:{guid}" if guid else f"u:{norm_url or url}"

            def record_skip(reason: str) -> None:
                if preview:
                    return
                self.db.add_entry(
                    subscription_id=sub.id,
                    guid=guid,
                    dedup_key=dedup_key,
                    normalized_url=norm_url,
                    title_key=title_key,
                    title=title,
                    url=url,
                    published_at_ms=cand.published_at_ms,
                    raw=cand.raw,
                    skipped_reason=reason,
                    now_ms=now,
                )

            # 1) 订阅内去重
            if self.db.entry_exists(sub.id, dedup_key) or (
                preview and dedup_key in pending_keys
            ):
                report.skipped_duplicate += 1
                report.add_reason("duplicate_seen")
                continue
            # 2) 跨订阅去重（只看已接受记录）
            if cross_keys:
                duplicate = self.db.find_cross_duplicate(
                    normalized_url=norm_url,
                    title_key=title_key,
                    keys=cross_keys,
                    exclude_subscription_id=sub.id,
                )
                if duplicate is not None:
                    record_skip(f"duplicate_cross:{duplicate.get('subscription_id', '')}")
                    report.skipped_cross_duplicate += 1
                    report.add_reason("duplicate_cross")
                    continue
            # 3) 规则过滤
            decision = rules.evaluate(cand)
            if not decision.ok:
                record_skip(f"rule:{decision.code}")
                report.skipped_rule += 1
                report.add_reason(decision.code)
                continue
            # 4) 候选 meta 不得带敏感键（进任务 meta / 后续 handoff）
            secret_hits = handoff_contract.find_secret_keys(cand.suggested_meta or {}, "suggested_meta")
            if secret_hits:
                record_skip("rule:secret_meta")
                report.skipped_rule += 1
                report.add_reason("secret_meta")
                continue
            # 4.5) 首次范围：只关注之后的新内容（首次只记基线）/ 从最新 N 条开始（其余记已见）
            if first_check and first_run == "baseline":
                record_skip("baseline")
                report.skipped_baseline += 1
                report.add_reason("baseline")
                continue
            if first_check and first_run == "latest" and first_run_accepted >= first_run_limit:
                record_skip("first_run_limit")
                report.skipped_baseline += 1
                report.add_reason("first_run_limit")
                continue
            # 5) 每次检查上限（只计通过规则的新候选）
            if max_items is not None and report.accepted >= max_items:
                record_skip("limit_per_check")
                report.skipped_limit += 1
                report.add_reason("limit_per_check")
                continue
            # 6) 接受：写入抓取记录 + 建任务
            try:
                kind, merged_meta = draft_kind_and_meta(
                    sub.media_type,
                    override=sub.target_kind,
                    meta=dict(cand.suggested_meta or {}),
                )
            except ValueError:
                record_skip("rule:kind_invalid")
                report.skipped_rule += 1
                report.add_reason("kind_invalid")
                continue
            task_title = render_title(sub.title_template, cand)
            task_tags = _dedupe_tags(list(sub.tags) + list(cand.suggested_tags or []))
            if preview:
                report.preview_items.append(
                    {
                        "title": task_title,
                        "source_url": url,
                        "guid": guid,
                        "published_at_ms": cand.published_at_ms,
                        "size_bytes": cand.size_bytes,
                        "quality": cand.quality,
                        "author": (cand.suggested_tags or [""])[0],
                        "season": parse_season(title),
                        "episode": parse_episode(title),
                        "target_kind": kind,
                        "media_type": sub.media_type,
                        "tags": task_tags,
                        "backend": subscription_backend,
                    }
                )
                report.accepted += 1
                if first_check and first_run == "latest":
                    first_run_accepted += 1
                pending_keys.add(dedup_key)
                continue
            entry_id, created = self.db.add_entry(
                subscription_id=sub.id,
                guid=guid,
                dedup_key=dedup_key,
                normalized_url=norm_url,
                title_key=title_key,
                title=title,
                url=url,
                published_at_ms=cand.published_at_ms,
                raw=cand.raw,
                skipped_reason="",
                now_ms=now,
            )
            if not created:
                report.skipped_duplicate += 1
                report.add_reason("duplicate_seen")
                continue
            task_meta = {
                "origin": "subscription",
                "subscription_id": sub.id,
                "subscription_name": sub.name,
                "guid": guid,
                "published_at_ms": cand.published_at_ms,
                "source_url": url,
                "normalized_url": norm_url,
                "suggested_meta": merged_meta,
                "raw": cand.raw,
            }
            task = self.db.create_task(
                subscription_id=sub.id,
                entry_id=entry_id,
                title=task_title,
                source_url=url,
                media_type=sub.media_type,
                target_kind=kind,
                tags=task_tags,
                backend=subscription_backend,
                status=TaskStatus.PENDING,
                meta=task_meta,
                now_ms=now,
            )
            report.accepted += 1
            if first_check and first_run == "latest":
                first_run_accepted += 1
            report.task_ids.append(task.id)
            if auto_enqueue:
                self.queue.enqueue(task.id)

        if not preview:
            self.db.touch_subscription_checked(
                sub.id, checked_at_ms=now, status="ok", error=""
            )
        return report

    # ------------------------------------------------------------------ 手动 URL 任务

    def manual_add(
        self,
        url: str,
        *,
        title: str = "",
        media_type: str = "movie",
        tags: Iterable[str] = (),
        target_kind: str | None = None,
        backend: str | None = None,
        extra_meta: dict[str, Any] | None = None,
        now_ms: int | None = None,
    ) -> DownloadTask:
        """手动粘贴 URL 建任务（不建订阅）。"""
        source_url = str(url or "").strip()
        if not source_url:
            raise ValueError("URL 不能为空")
        media_key = normalize_media_type(media_type)
        if target_kind is not None and target_kind not in DSLB_KINDS:
            raise ValueError(f"未知 DSLB kind: {target_kind!r}")
        kind, merged_meta = draft_kind_and_meta(media_key, override=target_kind, meta={})
        extra_meta_dict = dict(extra_meta or {})
        if extra_meta_dict:
            hits = handoff_contract.find_secret_keys(extra_meta_dict, "extra_meta")
            if hits:
                raise ValueError("extra_meta 不得包含敏感键: " + ", ".join(hits))
        now = self._now_ms() if now_ms is None else int(now_ms)
        backend_name = str(backend or self._default_backend()).strip()
        if not backend_name:
            raise ValueError("backend 不能为空")
        task_meta: dict[str, Any] = {"origin": "manual", "suggested_meta": merged_meta}
        task_meta.update(extra_meta_dict)
        task = self.db.create_task(
            title=str(title or "").strip() or source_url,
            source_url=source_url,
            media_type=media_key,
            target_kind=kind,
            tags=_dedupe_tags(tags),
            backend=backend_name,
            status=TaskStatus.PENDING,
            meta=task_meta,
            now_ms=now,
        )
        if self._auto_enqueue():
            self.queue.enqueue(task.id)
        return self.db.get_task(task.id)  # type: ignore[return-value]

    # ------------------------------------------------------------------ 队列快捷入口

    def dispatch(self) -> int:
        return self.queue.dispatch_ready()

    def poll(self) -> int:
        return self.queue.poll_active()

    def recover(self) -> RecoverReport:
        return self.queue.recover()


__all__ = ["DownloaderService", "DEFAULT_SETTINGS", "CROSS_DEDUP_MODES", "SUBSCRIPTION_BACKENDS"]
