"""SQLite 存储层：订阅 / 抓取记录 / 下载任务 / 状态事件 / 交接导出 / 设置。

- 独立项目自己的库文件，不碰 DSLB 的 catalog.db。
- schema 版本用 PRAGMA user_version 管理；当前 SCHEMA_VERSION = 1。
- 敏感信息不入库：只存凭据引用（见 credentials.py），日志/清单脱敏见 redact.py。
"""
from __future__ import annotations

import json
import secrets
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Iterable

from .models import (
    TASK_STATUSES,
    DownloadTask,
    Subscription,
    TaskStatus,
    check_transition,
)

SCHEMA_VERSION = 1

_UNSET = object()

_SUBSCRIPTION_JSON_FIELDS = {"extra": "extra_json", "rules": "rules_json", "tags": "tags_json"}
_SUBSCRIPTION_FIELDS = {
    "name",
    "enabled",
    "media_type",
    "target_kind",
    "source_type",
    "source_url",
    "extra",
    "interval_min",
    "rules",
    "tags",
    "title_template",
}

_TASK_TRANSITION_FIELDS = {
    "remote_id",
    "staging_dir",
    "progress",
    "speed_bps",
    "remaining_ms",
    "error",
    "attempts",
    "started_at_ms",
    "finished_at_ms",
    "handoff_state",
    "handoff_job_id",
    "handoff_message",
}

_SCHEMA_V1 = """
CREATE TABLE IF NOT EXISTS subscriptions (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1,
    media_type TEXT NOT NULL,
    target_kind TEXT,
    source_type TEXT NOT NULL,
    source_url TEXT NOT NULL,
    extra_json TEXT NOT NULL DEFAULT '{}',
    interval_min INTEGER NOT NULL DEFAULT 60,
    rules_json TEXT NOT NULL DEFAULT '{}',
    tags_json TEXT NOT NULL DEFAULT '[]',
    title_template TEXT NOT NULL DEFAULT '',
    created_at_ms INTEGER NOT NULL,
    updated_at_ms INTEGER NOT NULL,
    last_checked_at_ms INTEGER,
    last_status TEXT NOT NULL DEFAULT '',
    last_error TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS feed_entries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    subscription_id TEXT NOT NULL REFERENCES subscriptions(id) ON DELETE CASCADE,
    guid TEXT NOT NULL DEFAULT '',
    dedup_key TEXT NOT NULL,
    normalized_url TEXT NOT NULL DEFAULT '',
    title_key TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL,
    url TEXT NOT NULL,
    published_at_ms INTEGER,
    raw_json TEXT NOT NULL DEFAULT '{}',
    skipped_reason TEXT NOT NULL DEFAULT '',
    first_seen_at_ms INTEGER NOT NULL,
    UNIQUE(subscription_id, dedup_key)
);
CREATE INDEX IF NOT EXISTS idx_entries_url ON feed_entries(normalized_url);
CREATE INDEX IF NOT EXISTS idx_entries_title_key ON feed_entries(title_key);

CREATE TABLE IF NOT EXISTS download_tasks (
    id TEXT PRIMARY KEY,
    subscription_id TEXT,
    entry_id INTEGER,
    title TEXT NOT NULL DEFAULT '',
    source_url TEXT NOT NULL,
    media_type TEXT NOT NULL DEFAULT '',
    target_kind TEXT NOT NULL DEFAULT '',
    tags_json TEXT NOT NULL DEFAULT '[]',
    backend TEXT NOT NULL,
    status TEXT NOT NULL,
    remote_id TEXT NOT NULL DEFAULT '',
    staging_dir TEXT NOT NULL DEFAULT '',
    progress REAL NOT NULL DEFAULT 0,
    speed_bps INTEGER NOT NULL DEFAULT 0,
    remaining_ms INTEGER,
    error TEXT NOT NULL DEFAULT '',
    attempts INTEGER NOT NULL DEFAULT 0,
    created_at_ms INTEGER NOT NULL,
    started_at_ms INTEGER,
    finished_at_ms INTEGER,
    updated_at_ms INTEGER NOT NULL,
    handoff_state TEXT NOT NULL DEFAULT 'none',
    handoff_job_id TEXT NOT NULL DEFAULT '',
    handoff_message TEXT NOT NULL DEFAULT '',
    meta_json TEXT NOT NULL DEFAULT '{}'
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_tasks_entry_unique
    ON download_tasks(entry_id) WHERE entry_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_tasks_status ON download_tasks(status);

CREATE TABLE IF NOT EXISTS task_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT NOT NULL,
    from_status TEXT NOT NULL DEFAULT '',
    to_status TEXT NOT NULL,
    message TEXT NOT NULL DEFAULT '',
    at_ms INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_task_events_task ON task_events(task_id);

CREATE TABLE IF NOT EXISTS handoff_exports (
    job_id TEXT PRIMARY KEY,
    manifest_path TEXT NOT NULL,
    exported_at_ms INTEGER NOT NULL,
    imported_at_ms INTEGER,
    import_message TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value_json TEXT NOT NULL
);
"""


def _now_ms() -> int:
    return int(time.time() * 1000)


def _dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, allow_nan=False)


def _loads(text: str | None, default: Any) -> Any:
    if text is None or text == "":
        return default
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return default


def _new_id(prefix: str) -> str:
    return f"{prefix}_{secrets.token_hex(6)}"


class Database:
    """SQLite 持久化。单连接 + 可重入锁；跨线程访问由锁串行化。"""

    def __init__(self, path: str | Path):
        raw = str(path)
        self._is_memory = raw == ":memory:"
        self.path = Path(raw)
        if not self._is_memory:
            self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(
            ":memory:" if self._is_memory else str(self.path), check_same_thread=False
        )
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA foreign_keys = ON")
        self._conn.execute("PRAGMA journal_mode = WAL")
        self._migrate()

    # ------------------------------------------------------------------ 生命周期

    def _migrate(self) -> None:
        version = int(self._conn.execute("PRAGMA user_version").fetchone()[0])
        if version > SCHEMA_VERSION:
            raise RuntimeError(
                f"数据库 schema 版本 {version} 高于本程序支持的 {SCHEMA_VERSION}，请升级程序"
            )
        if version < 1:
            self._conn.executescript(_SCHEMA_V1)
            self._conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            self._conn.commit()

    @property
    def schema_version(self) -> int:
        with self._lock:
            return int(self._conn.execute("PRAGMA user_version").fetchone()[0])

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def __enter__(self) -> "Database":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    # ------------------------------------------------------------------ 订阅

    def add_subscription(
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
        now = _now_ms() if now_ms is None else int(now_ms)
        sub_id = id or _new_id("sub")
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO subscriptions(
                    id, name, enabled, media_type, target_kind, source_type, source_url,
                    extra_json, interval_min, rules_json, tags_json, title_template,
                    created_at_ms, updated_at_ms
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    sub_id,
                    name,
                    1 if enabled else 0,
                    media_type,
                    target_kind,
                    source_type,
                    source_url,
                    _dumps(extra or {}),
                    int(interval_min),
                    _dumps(rules or {}),
                    _dumps(list(tags or [])),
                    title_template,
                    now,
                    now,
                ),
            )
            self._conn.commit()
        return self.get_subscription(sub_id)  # type: ignore[return-value]

    def _row_to_subscription(self, row: sqlite3.Row) -> Subscription:
        return Subscription(
            id=row["id"],
            name=row["name"],
            enabled=bool(row["enabled"]),
            media_type=row["media_type"],
            target_kind=row["target_kind"],
            source_type=row["source_type"],
            source_url=row["source_url"],
            extra=_loads(row["extra_json"], {}),
            interval_min=int(row["interval_min"]),
            rules=_loads(row["rules_json"], {}),
            tags=_loads(row["tags_json"], []),
            title_template=row["title_template"],
            created_at_ms=int(row["created_at_ms"]),
            updated_at_ms=int(row["updated_at_ms"]),
            last_checked_at_ms=row["last_checked_at_ms"],
            last_status=row["last_status"],
            last_error=row["last_error"],
        )

    def get_subscription(self, subscription_id: str) -> Subscription | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM subscriptions WHERE id = ?", (subscription_id,)
            ).fetchone()
        return self._row_to_subscription(row) if row is not None else None

    def list_subscriptions(self, enabled: bool | None = None) -> list[Subscription]:
        with self._lock:
            if enabled is None:
                rows = self._conn.execute(
                    "SELECT * FROM subscriptions ORDER BY created_at_ms, id"
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM subscriptions WHERE enabled = ? ORDER BY created_at_ms, id",
                    (1 if enabled else 0,),
                ).fetchall()
        return [self._row_to_subscription(row) for row in rows]

    def update_subscription(
        self, subscription_id: str, *, now_ms: int | None = None, **fields: Any
    ) -> Subscription:
        now = _now_ms() if now_ms is None else int(now_ms)
        unknown = sorted(set(fields) - _SUBSCRIPTION_FIELDS)
        if unknown:
            raise ValueError("不允许更新的订阅字段: " + ", ".join(unknown))
        with self._lock:
            if self.get_subscription(subscription_id) is None:
                raise KeyError(f"订阅不存在: {subscription_id}")
            if fields:
                sets: list[str] = []
                params: list[Any] = []
                for key, value in fields.items():
                    column = _SUBSCRIPTION_JSON_FIELDS.get(key, key)
                    if key in _SUBSCRIPTION_JSON_FIELDS:
                        value = _dumps(value)
                    elif key == "enabled":
                        value = 1 if value else 0
                    sets.append(f"{column} = ?")
                    params.append(value)
                sets.append("updated_at_ms = ?")
                params.append(now)
                params.append(subscription_id)
                self._conn.execute(
                    f"UPDATE subscriptions SET {', '.join(sets)} WHERE id = ?", params
                )
                self._conn.commit()
        return self.get_subscription(subscription_id)  # type: ignore[return-value]

    def touch_subscription_checked(
        self,
        subscription_id: str,
        *,
        checked_at_ms: int,
        status: str,
        error: str = "",
    ) -> None:
        with self._lock:
            self._conn.execute(
                """
                UPDATE subscriptions
                SET last_checked_at_ms = ?, last_status = ?, last_error = ?
                WHERE id = ?
                """,
                (int(checked_at_ms), status, error, subscription_id),
            )
            self._conn.commit()

    def delete_subscription(self, subscription_id: str) -> bool:
        with self._lock:
            cur = self._conn.execute(
                "DELETE FROM subscriptions WHERE id = ?", (subscription_id,)
            )
            self._conn.commit()
            return cur.rowcount > 0

    # ------------------------------------------------------------------ 抓取记录

    def add_entry(
        self,
        *,
        subscription_id: str,
        guid: str = "",
        dedup_key: str,
        normalized_url: str = "",
        title_key: str = "",
        title: str,
        url: str,
        published_at_ms: int | None = None,
        raw: dict[str, Any] | None = None,
        skipped_reason: str = "",
        now_ms: int | None = None,
    ) -> tuple[int, bool]:
        """记录一个抓取到的候选。返回 (entry_id, 是否新建)。同一订阅同 dedup_key 只一条。"""
        now = _now_ms() if now_ms is None else int(now_ms)
        with self._lock:
            try:
                cur = self._conn.execute(
                    """
                    INSERT INTO feed_entries(
                        subscription_id, guid, dedup_key, normalized_url, title_key,
                        title, url, published_at_ms, raw_json, skipped_reason, first_seen_at_ms
                    ) VALUES (?,?,?,?,?,?,?,?,?,?,?)
                    """,
                    (
                        subscription_id,
                        guid,
                        dedup_key,
                        normalized_url,
                        title_key,
                        title,
                        url,
                        published_at_ms,
                        _dumps(raw or {}),
                        skipped_reason,
                        now,
                    ),
                )
                self._conn.commit()
                return int(cur.lastrowid), True
            except sqlite3.IntegrityError:
                self._conn.rollback()
                row = self._conn.execute(
                    """
                    SELECT id FROM feed_entries
                    WHERE subscription_id = ? AND dedup_key = ?
                    """,
                    (subscription_id, dedup_key),
                ).fetchone()
                if row is None:  # 理论上不会发生（外键失败等）
                    raise
                return int(row["id"]), False

    def entry_exists(self, subscription_id: str, dedup_key: str) -> bool:
        with self._lock:
            row = self._conn.execute(
                "SELECT 1 FROM feed_entries WHERE subscription_id = ? AND dedup_key = ? LIMIT 1",
                (subscription_id, dedup_key),
            ).fetchone()
        return row is not None

    def _row_to_entry(self, row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": int(row["id"]),
            "subscription_id": row["subscription_id"],
            "guid": row["guid"],
            "dedup_key": row["dedup_key"],
            "normalized_url": row["normalized_url"],
            "title_key": row["title_key"],
            "title": row["title"],
            "url": row["url"],
            "published_at_ms": row["published_at_ms"],
            "raw": _loads(row["raw_json"], {}),
            "skipped_reason": row["skipped_reason"],
            "first_seen_at_ms": int(row["first_seen_at_ms"]),
        }

    def get_entry(self, entry_id: int) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM feed_entries WHERE id = ?", (entry_id,)
            ).fetchone()
        return self._row_to_entry(row) if row is not None else None

    def list_entries(
        self, subscription_id: str | None = None, *, limit: int = 200
    ) -> list[dict[str, Any]]:
        with self._lock:
            if subscription_id is None:
                rows = self._conn.execute(
                    "SELECT * FROM feed_entries ORDER BY id DESC LIMIT ?", (int(limit),)
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM feed_entries WHERE subscription_id = ? ORDER BY id DESC LIMIT ?",
                    (subscription_id, int(limit)),
                ).fetchall()
        return [self._row_to_entry(row) for row in rows]

    def count_entries(
        self, subscription_id: str | None = None, *, skipped: bool | None = None
    ) -> int:
        sql = "SELECT COUNT(*) AS n FROM feed_entries WHERE 1=1"
        params: list[Any] = []
        if subscription_id is not None:
            sql += " AND subscription_id = ?"
            params.append(subscription_id)
        if skipped is True:
            sql += " AND skipped_reason != ''"
        elif skipped is False:
            sql += " AND skipped_reason = ''"
        with self._lock:
            return int(self._conn.execute(sql, params).fetchone()["n"])

    def find_cross_duplicate(
        self,
        *,
        normalized_url: str = "",
        title_key: str = "",
        keys: Iterable[str] = ("url",),
        exclude_subscription_id: str = "",
    ) -> dict[str, Any] | None:
        """跨订阅查重：只在已接受（skipped_reason=''）的抓取记录里找。"""
        key_set = {str(k) for k in keys}
        conditions: list[str] = []
        params: list[Any] = [exclude_subscription_id]
        if "url" in key_set and normalized_url:
            conditions.append("normalized_url = ? AND normalized_url != ''")
            params.append(normalized_url)
        if "title_episode" in key_set and title_key:
            conditions.append("title_key = ? AND title_key != ''")
            params.append(title_key)
        if not conditions:
            return None
        sql = (
            "SELECT id, subscription_id, title, normalized_url, title_key "
            "FROM feed_entries WHERE subscription_id != ? AND skipped_reason = '' AND ("
            + " OR ".join(conditions)
            + ") ORDER BY id LIMIT 1"
        )
        with self._lock:
            row = self._conn.execute(sql, params).fetchone()
        if row is None:
            return None
        return {
            "id": int(row["id"]),
            "subscription_id": row["subscription_id"],
            "title": row["title"],
            "normalized_url": row["normalized_url"],
            "title_key": row["title_key"],
        }

    # ------------------------------------------------------------------ 下载任务

    def _row_to_task(self, row: sqlite3.Row) -> DownloadTask:
        return DownloadTask(
            id=row["id"],
            status=row["status"],
            backend=row["backend"],
            source_url=row["source_url"],
            title=row["title"],
            media_type=row["media_type"],
            target_kind=row["target_kind"],
            subscription_id=row["subscription_id"],
            entry_id=row["entry_id"],
            tags=_loads(row["tags_json"], []),
            remote_id=row["remote_id"],
            staging_dir=row["staging_dir"],
            progress=float(row["progress"]),
            speed_bps=int(row["speed_bps"]),
            remaining_ms=row["remaining_ms"],
            error=row["error"],
            attempts=int(row["attempts"]),
            created_at_ms=int(row["created_at_ms"]),
            started_at_ms=row["started_at_ms"],
            finished_at_ms=row["finished_at_ms"],
            updated_at_ms=int(row["updated_at_ms"]),
            handoff_state=row["handoff_state"],
            handoff_job_id=row["handoff_job_id"],
            handoff_message=row["handoff_message"],
            meta=_loads(row["meta_json"], {}),
        )

    def create_task(
        self,
        *,
        source_url: str,
        backend: str,
        title: str = "",
        media_type: str = "",
        target_kind: str = "",
        subscription_id: str | None = None,
        entry_id: int | None = None,
        tags: Iterable[str] | None = None,
        status: str = TaskStatus.PENDING,
        meta: dict[str, Any] | None = None,
        id: str | None = None,
        now_ms: int | None = None,
    ) -> DownloadTask:
        now = _now_ms() if now_ms is None else int(now_ms)
        task_id = id or _new_id("job")
        if not str(backend).strip():
            raise ValueError("backend 不能为空")
        if not str(source_url).strip():
            raise ValueError("source_url 不能为空")
        if status not in TASK_STATUSES:
            raise ValueError(f"非法任务状态: {status!r}")
        with self._lock:
            try:
                self._conn.execute(
                    """
                    INSERT INTO download_tasks(
                        id, subscription_id, entry_id, title, source_url, media_type,
                        target_kind, tags_json, backend, status, created_at_ms,
                        updated_at_ms, meta_json
                    ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
                    """,
                    (
                        task_id,
                        subscription_id,
                        entry_id,
                        title,
                        source_url,
                        media_type,
                        target_kind,
                        _dumps(list(tags or [])),
                        backend,
                        status,
                        now,
                        now,
                        _dumps(meta or {}),
                    ),
                )
                self._conn.execute(
                    "INSERT INTO task_events(task_id, from_status, to_status, message, at_ms) "
                    "VALUES (?,?,?,?,?)",
                    (task_id, "", status, "任务创建", now),
                )
                self._conn.commit()
            except sqlite3.IntegrityError as exc:
                self._conn.rollback()
                raise ValueError(f"创建任务失败（该候选可能已有任务）: {exc}") from exc
        return self.get_task(task_id)  # type: ignore[return-value]

    def get_task(self, task_id: str) -> DownloadTask | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM download_tasks WHERE id = ?", (task_id,)
            ).fetchone()
        return self._row_to_task(row) if row is not None else None

    def get_task_by_entry(self, entry_id: int) -> DownloadTask | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM download_tasks WHERE entry_id = ?", (entry_id,)
            ).fetchone()
        return self._row_to_task(row) if row is not None else None

    def get_task_by_handoff_job(self, job_id: str) -> DownloadTask | None:
        """按交接清单 job_id 找任务（handoff_job_id 由导出时写入）。"""
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM download_tasks WHERE handoff_job_id = ? "
                "ORDER BY updated_at_ms DESC LIMIT 1",
                (str(job_id),),
            ).fetchone()
        return self._row_to_task(row) if row is not None else None

    def list_tasks(
        self, status: str | Iterable[str] | None = None, *, limit: int = 500
    ) -> list[DownloadTask]:
        params: list[Any] = []
        sql = "SELECT * FROM download_tasks"
        if status is not None:
            if isinstance(status, str):
                statuses = [status]
            else:
                statuses = list(status)
            if not statuses:
                return []
            sql += " WHERE status IN (" + ",".join("?" for _ in statuses) + ")"
            params.extend(statuses)
        sql += " ORDER BY created_at_ms ASC, id ASC LIMIT ?"
        params.append(int(limit))
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [self._row_to_task(row) for row in rows]

    def count_tasks(self, status: str | Iterable[str] | None = None) -> int:
        params: list[Any] = []
        sql = "SELECT COUNT(*) AS n FROM download_tasks"
        if status is not None:
            if isinstance(status, str):
                statuses = [status]
            else:
                statuses = list(status)
            if not statuses:
                return 0
            sql += " WHERE status IN (" + ",".join("?" for _ in statuses) + ")"
            params.extend(statuses)
        with self._lock:
            return int(self._conn.execute(sql, params).fetchone()["n"])

    def transition_task(
        self,
        task_id: str,
        to_status: str,
        *,
        message: str = "",
        now_ms: int | None = None,
        **fields: Any,
    ) -> DownloadTask:
        """按状态机迁移任务并记录事件；非法迁移抛 InvalidTransition。"""
        now = _now_ms() if now_ms is None else int(now_ms)
        unknown = sorted(set(fields) - _TASK_TRANSITION_FIELDS)
        if unknown:
            raise ValueError("不允许在状态迁移中更新的字段: " + ", ".join(unknown))
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM download_tasks WHERE id = ?", (task_id,)
            ).fetchone()
            if row is None:
                raise KeyError(f"任务不存在: {task_id}")
            from_status = row["status"]
            check_transition(from_status, to_status)
            sets = ["status = ?", "updated_at_ms = ?"]
            params: list[Any] = [to_status, now]
            for key, value in fields.items():
                sets.append(f"{key} = ?")
                params.append(value)
            params.append(task_id)
            self._conn.execute(
                f"UPDATE download_tasks SET {', '.join(sets)} WHERE id = ?", params
            )
            self._conn.execute(
                "INSERT INTO task_events(task_id, from_status, to_status, message, at_ms) "
                "VALUES (?,?,?,?,?)",
                (task_id, from_status, to_status, message or "", now),
            )
            self._conn.commit()
        return self.get_task(task_id)  # type: ignore[return-value]

    def update_task_progress(
        self,
        task_id: str,
        *,
        progress: float | None = None,
        speed_bps: int | None = None,
        remaining_ms: Any = _UNSET,
        error: str | None = None,
        now_ms: int | None = None,
    ) -> DownloadTask:
        """不改状态，只更新进度/速度/剩余/错误信息。"""
        now = _now_ms() if now_ms is None else int(now_ms)
        sets = ["updated_at_ms = ?"]
        params: list[Any] = [now]
        if progress is not None:
            sets.append("progress = ?")
            params.append(float(progress))
        if speed_bps is not None:
            sets.append("speed_bps = ?")
            params.append(int(speed_bps))
        if remaining_ms is not _UNSET:
            sets.append("remaining_ms = ?")
            params.append(remaining_ms)
        if error is not None:
            sets.append("error = ?")
            params.append(str(error))
        params.append(task_id)
        with self._lock:
            cur = self._conn.execute(
                f"UPDATE download_tasks SET {', '.join(sets)} WHERE id = ?", params
            )
            if cur.rowcount == 0:
                raise KeyError(f"任务不存在: {task_id}")
            self._conn.commit()
        return self.get_task(task_id)  # type: ignore[return-value]

    def merge_task_meta(
        self,
        task_id: str,
        updates: dict[str, Any],
        *,
        now_ms: int | None = None,
    ) -> DownloadTask:
        """浅合并更新任务的 meta_json（不改状态机状态；0.7.0 用于回写下载结果）。"""
        now = _now_ms() if now_ms is None else int(now_ms)
        with self._lock:
            row = self._conn.execute(
                "SELECT meta_json FROM download_tasks WHERE id = ?", (task_id,)
            ).fetchone()
            if row is None:
                raise KeyError(f"任务不存在: {task_id}")
            meta = _loads(row["meta_json"], {})
            if not isinstance(meta, dict):
                meta = {}
            meta.update(dict(updates or {}))
            self._conn.execute(
                "UPDATE download_tasks SET meta_json = ?, updated_at_ms = ? WHERE id = ?",
                (_dumps(meta), now, task_id),
            )
            self._conn.commit()
        return self.get_task(task_id)  # type: ignore[return-value]

    def set_task_handoff(
        self,
        task_id: str,
        *,
        handoff_state: str | None = None,
        handoff_job_id: str | None = None,
        handoff_message: str | None = None,
        now_ms: int | None = None,
    ) -> DownloadTask:
        """只更新任务的交接字段（不改状态机状态）；用于重复导出与导入结果回写。"""
        now = _now_ms() if now_ms is None else int(now_ms)
        sets = ["updated_at_ms = ?"]
        params: list[Any] = [now]
        for column, value in (
            ("handoff_state", handoff_state),
            ("handoff_job_id", handoff_job_id),
            ("handoff_message", handoff_message),
        ):
            if value is not None:
                sets.append(f"{column} = ?")
                params.append(str(value))
        params.append(task_id)
        with self._lock:
            cur = self._conn.execute(
                f"UPDATE download_tasks SET {', '.join(sets)} WHERE id = ?", params
            )
            if cur.rowcount == 0:
                raise KeyError(f"任务不存在: {task_id}")
            self._conn.commit()
        return self.get_task(task_id)  # type: ignore[return-value]

    def delete_task(self, task_id: str) -> bool:
        with self._lock:
            self._conn.execute("DELETE FROM task_events WHERE task_id = ?", (task_id,))
            cur = self._conn.execute(
                "DELETE FROM download_tasks WHERE id = ?", (task_id,)
            )
            self._conn.commit()
            return cur.rowcount > 0

    def list_task_events(self, task_id: str) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM task_events WHERE task_id = ? ORDER BY id", (task_id,)
            ).fetchall()
        return [
            {
                "id": int(row["id"]),
                "task_id": row["task_id"],
                "from_status": row["from_status"],
                "to_status": row["to_status"],
                "message": row["message"],
                "at_ms": int(row["at_ms"]),
            }
            for row in rows
        ]

    # ------------------------------------------------------------------ 交接导出记录

    def add_handoff_export(
        self, job_id: str, manifest_path: str, *, now_ms: int | None = None
    ) -> None:
        now = _now_ms() if now_ms is None else int(now_ms)
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO handoff_exports(job_id, manifest_path, exported_at_ms)
                VALUES (?,?,?)
                ON CONFLICT(job_id) DO UPDATE SET
                    manifest_path = excluded.manifest_path,
                    exported_at_ms = excluded.exported_at_ms
                """,
                (job_id, manifest_path, now),
            )
            self._conn.commit()

    def get_handoff_export(self, job_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM handoff_exports WHERE job_id = ?", (job_id,)
            ).fetchone()
        if row is None:
            return None
        return dict(row)

    def mark_handoff_imported(
        self,
        job_id: str,
        *,
        imported_at_ms: int | None = None,
        message: str = "",
    ) -> None:
        now = _now_ms() if imported_at_ms is None else int(imported_at_ms)
        with self._lock:
            cur = self._conn.execute(
                "UPDATE handoff_exports SET imported_at_ms = ?, import_message = ? WHERE job_id = ?",
                (now, message, job_id),
            )
            if cur.rowcount == 0:
                raise KeyError(f"交接导出记录不存在: {job_id}")
            self._conn.commit()

    def set_handoff_export_message(self, job_id: str, *, message: str = "") -> None:
        """只改 handoff_exports.import_message（失败回写/清理旧失败消息；不动 imported_at）。"""
        with self._lock:
            cur = self._conn.execute(
                "UPDATE handoff_exports SET import_message = ? WHERE job_id = ?",
                (str(message), str(job_id)),
            )
            if cur.rowcount == 0:
                raise KeyError(f"交接导出记录不存在: {job_id}")
            self._conn.commit()

    def list_handoff_exports(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM handoff_exports ORDER BY exported_at_ms DESC"
            ).fetchall()
        return [dict(row) for row in rows]

    # ------------------------------------------------------------------ 设置

    def set_setting(self, key: str, value: Any) -> None:
        if not str(key).strip():
            raise ValueError("设置 key 不能为空")
        with self._lock:
            self._conn.execute(
                "INSERT INTO settings(key, value_json) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json",
                (key, _dumps(value)),
            )
            self._conn.commit()

    def get_setting(self, key: str, default: Any = None) -> Any:
        with self._lock:
            row = self._conn.execute(
                "SELECT value_json FROM settings WHERE key = ?", (key,)
            ).fetchone()
        if row is None:
            return default
        return _loads(row["value_json"], default)

    def delete_setting(self, key: str) -> bool:
        with self._lock:
            cur = self._conn.execute("DELETE FROM settings WHERE key = ?", (key,))
            self._conn.commit()
            return cur.rowcount > 0

    def list_settings(self) -> dict[str, Any]:
        with self._lock:
            rows = self._conn.execute("SELECT key, value_json FROM settings").fetchall()
        return {row["key"]: _loads(row["value_json"], None) for row in rows}


__all__ = ["Database", "SCHEMA_VERSION"]
