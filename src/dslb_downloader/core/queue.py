"""下载任务队列：入队、并发派发、轮询状态映射、暂停/继续/取消/重试/删除、启动恢复。

只依赖统一模型与后端 Protocol；本批不接真实后端（批次 3 接 qBittorrent / aria2 / yt-dlp）。
"""
from __future__ import annotations

import functools
import shutil
import threading
import time
from pathlib import Path
from typing import Any, Callable, Mapping

from .db import Database
from .models import (
    BackendHealth,
    DownloadBackend,
    DownloadTask,
    QueueError,
    RecoverReport,
    RemoteStatus,
    TaskStatus,
)
from .redact import redact_text

ACTIVE_STATUSES = (TaskStatus.QUEUED, TaskStatus.DOWNLOADING)
CANCELABLE_STATUSES = (
    TaskStatus.PENDING,
    TaskStatus.QUEUED,
    TaskStatus.DOWNLOADING,
    TaskStatus.PAUSED,
    TaskStatus.FAILED,
)
RETRYABLE_STATUSES = (TaskStatus.FAILED, TaskStatus.CANCELLED)

_QUEUE_LOCK = threading.RLock()


def _synchronized(fn):
    """串行化同进程内的队列状态转换（UI 定时器与 QThreadPool worker 共用）。

    UI 的 800ms 定时器与 QThreadPool 里的下载/删除 worker 会同时调用队列；
    没有锁时两次 dispatch_ready 都能读到同一批 queued 并重复 backend.add。
    注意：只在单进程内有效；若将来多进程共享 downloader.db，还需要 DB 条件认领。
    """

    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        with _QUEUE_LOCK:
            return fn(*args, **kwargs)

    return wrapper


class TaskQueue:
    def __init__(
        self,
        db: Database,
        backends: Mapping[str, DownloadBackend] | None = None,
        *,
        staging_root: str | Path,
        max_concurrent: int = 2,
        now_ms: Callable[[], int] | None = None,
    ):
        self.db = db
        self.backends: dict[str, DownloadBackend] = dict(backends or {})
        self.staging_root = Path(staging_root)
        self.max_concurrent = max(1, int(max_concurrent))
        self._now = now_ms or (lambda: int(time.time() * 1000))

    # ------------------------------------------------------------------ 内部工具

    def _now_ms(self) -> int:
        return int(self._now())

    def _get_task(self, task_id: str) -> DownloadTask:
        task = self.db.get_task(task_id)
        if task is None:
            raise QueueError(f"任务不存在: {task_id}")
        return task

    def _backend(self, name: str) -> DownloadBackend | None:
        return self.backends.get(name)

    def _require_backend(self, task: DownloadTask) -> DownloadBackend:
        backend = self.backends.get(task.backend)
        if backend is None:
            raise QueueError(f"后端未注册: {task.backend}")
        return backend

    # ------------------------------------------------------------------ 入队与派发

    @_synchronized
    def enqueue(self, task_id: str) -> DownloadTask:
        """pending → queued。"""
        task = self._get_task(task_id)
        if task.status != TaskStatus.PENDING:
            raise QueueError(f"只有 pending 任务可以入队，当前状态: {task.status}")
        return self.db.transition_task(
            task_id, TaskStatus.QUEUED, message="进入队列", now_ms=self._now_ms()
        )

    @_synchronized
    def dispatch_ready(self) -> int:
        """把 queued 任务在并发上限内提交给后端；返回本次成功派发数。"""
        now = self._now_ms()
        active = self.db.count_tasks(status=TaskStatus.DOWNLOADING)
        slots = self.max_concurrent - active
        if slots <= 0:
            return 0
        queued = self.db.list_tasks(status=TaskStatus.QUEUED, limit=1000)
        dispatched = 0
        for task in queued:
            if slots <= 0:
                break
            backend = self.backends.get(task.backend)
            if backend is None:
                message = f"后端未注册: {task.backend}"
                self.db.transition_task(
                    task.id,
                    TaskStatus.FAILED,
                    message=message,
                    error=message,
                    now_ms=now,
                    speed_bps=0,
                )
                continue
            try:
                health = backend.health()
            except Exception as exc:  # 后端健康检查本身抛错也按不可用处理
                health = BackendHealth(
                    backend=task.backend, available=False, message=str(exc)
                )
            if not health.available:
                message = f"后端不可用: {health.message or '未启动或认证失败'}"
                self.db.transition_task(
                    task.id,
                    TaskStatus.FAILED,
                    message=message,
                    error=message,
                    now_ms=now,
                    speed_bps=0,
                )
                continue
            try:
                remote = backend.add(task, None)
                remote_id = str(getattr(remote, "remote_id", "") or "").strip()
                if not remote_id:
                    raise RuntimeError("后端未返回远端任务 id")
            except Exception as exc:
                message = f"添加任务失败: {exc}"
                self.db.transition_task(
                    task.id,
                    TaskStatus.FAILED,
                    message=message,
                    error=message,
                    now_ms=now,
                    speed_bps=0,
                )
                continue
            self.db.transition_task(
                task.id,
                TaskStatus.DOWNLOADING,
                message=f"已提交到 {task.backend}",
                now_ms=now,
                remote_id=remote_id,
                attempts=task.attempts + 1,
                started_at_ms=task.started_at_ms or now,
                error="",
            )
            dispatched += 1
            slots -= 1
        return dispatched

    # ------------------------------------------------------------------ 轮询

    def poll_active(self) -> int:
        """轮询所有 downloading 任务并把远端状态映射回任务；返回有更新的任务数。"""
        now = self._now_ms()
        tasks = self.db.list_tasks(status=TaskStatus.DOWNLOADING, limit=2000)
        if not tasks:
            return 0
        groups: dict[str, list[DownloadTask]] = {}
        for task in tasks:
            groups.setdefault(task.backend, []).append(task)
        updated = 0
        for backend_name, group in groups.items():
            backend = self.backends.get(backend_name)
            if backend is None:
                for task in group:
                    self.db.update_task_progress(
                        task.id, error=f"后端未注册: {backend_name}", now_ms=now
                    )
                    updated += 1
                continue
            by_id: dict[str, RemoteStatus] = {}
            ids = [task.remote_id for task in group if task.remote_id]
            for task in group:
                if not task.remote_id:
                    self.db.update_task_progress(
                        task.id, error="远端任务 id 缺失，无法轮询", now_ms=now
                    )
                    updated += 1
            if ids:
                try:
                    statuses = backend.poll(ids) or []
                    by_id = {str(item.remote_id): item for item in statuses}
                except Exception as exc:
                    for task in group:
                        if task.remote_id:
                            self.db.update_task_progress(
                                task.id, error=f"轮询失败: {exc}", now_ms=now
                            )
                            updated += 1
                    continue
            for task in group:
                if not task.remote_id:
                    continue
                status = by_id.get(task.remote_id)
                if status is None:
                    self.db.update_task_progress(
                        task.id, error="后端未返回该任务状态", now_ms=now
                    )
                    updated += 1
                    continue
                updated += self._apply_remote_status(task, status, now)
        return updated

    def _apply_remote_status(
        self, task: DownloadTask, status: RemoteStatus, now: int
    ) -> int:
        state = str(status.state or "unknown").lower()
        progress = min(max(float(status.progress or 0.0), 0.0), 1.0)
        speed = max(int(status.speed_bps or 0), 0)
        if state in ("queued", "downloading"):
            detail = dict(status.detail) if isinstance(status.detail, dict) else {}
            meta_updates: dict[str, Any] = {}
            if detail:
                meta_updates["bt_status"] = detail
                progress_message = redact_text(str(status.message or "").strip())[:160]
                if progress_message:
                    meta_updates["progress_message"] = progress_message
            elif task.meta.get("bt_status") or task.meta.get("progress_message"):
                meta_updates = {"bt_status": {}, "progress_message": ""}
            changed_meta = {
                key: value
                for key, value in meta_updates.items()
                if task.meta.get(key) != value
            }
            if changed_meta:
                self.db.merge_task_meta(task.id, changed_meta, now_ms=now)
            self.db.update_task_progress(
                task.id,
                progress=progress,
                speed_bps=speed,
                remaining_ms=status.remaining_ms,
                error="",
                now_ms=now,
            )
            return 1
        if state == "paused":
            self.db.transition_task(
                task.id,
                TaskStatus.PAUSED,
                message=status.message or "后端报告暂停",
                now_ms=now,
                progress=progress,
                speed_bps=0,
                remaining_ms=status.remaining_ms,
                error="",
            )
            return 1
        if state == "completed":
            if status.extra:
                self.db.merge_task_meta(
                    task.id, {"download_result": dict(status.extra)}, now_ms=now
                )
            self.db.transition_task(
                task.id,
                TaskStatus.COMPLETED,
                message=status.message or "下载完成",
                now_ms=now,
                progress=1.0,
                speed_bps=0,
                remaining_ms=0,
                staging_dir=status.save_path or task.staging_dir,
                error="",
                finished_at_ms=now,
            )
            return 1
        if state == "failed":
            message = status.error or status.message or "下载失败"
            self.db.transition_task(
                task.id,
                TaskStatus.FAILED,
                message=message,
                now_ms=now,
                error=message,
                speed_bps=0,
                remaining_ms=status.remaining_ms,
            )
            return 1
        if state == "cancelled":
            self.db.transition_task(
                task.id,
                TaskStatus.CANCELLED,
                message=status.message or "后端取消",
                now_ms=now,
                speed_bps=0,
                finished_at_ms=now,
            )
            return 1
        # unknown 等未知状态：不误判为完成，只记录信息。
        self.db.update_task_progress(
            task.id,
            error=status.message or f"后端状态未知: {status.state}",
            now_ms=now,
        )
        return 1

    # ------------------------------------------------------------------ 暂停 / 继续

    @_synchronized
    def pause(self, task_id: str) -> DownloadTask:
        task = self._get_task(task_id)
        if task.status == TaskStatus.PAUSED:
            return task
        if task.status not in (
            TaskStatus.PENDING,
            TaskStatus.QUEUED,
            TaskStatus.DOWNLOADING,
        ):
            raise QueueError(f"当前状态不可暂停: {task.status}")
        now = self._now_ms()
        if task.status == TaskStatus.DOWNLOADING and task.remote_id:
            backend = self._require_backend(task)
            try:
                backend.pause(task.remote_id)
            except Exception as exc:
                raise QueueError(f"暂停失败: {exc}") from exc
        return self.db.transition_task(
            task_id, TaskStatus.PAUSED, message="用户暂停", now_ms=now, speed_bps=0
        )

    @_synchronized
    def resume(self, task_id: str) -> DownloadTask:
        task = self._get_task(task_id)
        if task.status != TaskStatus.PAUSED:
            raise QueueError(f"只有 paused 任务可以继续，当前状态: {task.status}")
        now = self._now_ms()
        if task.remote_id:
            backend = self.backends.get(task.backend)
            if backend is None:
                raise QueueError(f"后端未注册，无法继续远端任务: {task.backend}")
            try:
                backend.resume(task.remote_id)
            except Exception as exc:
                raise QueueError(f"继续失败: {exc}") from exc
            return self.db.transition_task(
                task_id, TaskStatus.DOWNLOADING, message="用户继续", now_ms=now, error=""
            )
        # 还没有远端任务（排队时暂停）：重新排队。
        return self.db.transition_task(
            task_id, TaskStatus.QUEUED, message="用户继续（重新排队）", now_ms=now
        )

    # ------------------------------------------------------------------ 取消 / 重试 / 删除

    @_synchronized
    def cancel(self, task_id: str) -> DownloadTask:
        task = self._get_task(task_id)
        if task.status not in CANCELABLE_STATUSES:
            raise QueueError(f"当前状态不可取消: {task.status}")
        now = self._now_ms()
        if task.remote_id:
            backend = self.backends.get(task.backend)
            if backend is not None:
                try:
                    backend.remove(task.remote_id, delete_files=False)
                except Exception as exc:
                    raise QueueError(f"取消远端任务失败: {exc}") from exc
        return self.db.transition_task(
            task_id,
            TaskStatus.CANCELLED,
            message="用户取消",
            now_ms=now,
            speed_bps=0,
            finished_at_ms=now,
        )

    @_synchronized
    def retry(self, task_id: str) -> DownloadTask:
        task = self._get_task(task_id)
        if task.status not in RETRYABLE_STATUSES:
            raise QueueError(f"只有 failed / cancelled 任务可以重试，当前状态: {task.status}")
        now = self._now_ms()
        self.db.transition_task(
            task_id,
            TaskStatus.PENDING,
            message="重试",
            now_ms=now,
            error="",
            remote_id="",
            progress=0.0,
            speed_bps=0,
            remaining_ms=None,
            started_at_ms=None,
            finished_at_ms=None,
        )
        return self.db.transition_task(
            task_id, TaskStatus.QUEUED, message="重新排队", now_ms=now
        )

    @_synchronized
    def delete(self, task_id: str, *, delete_files: bool = False) -> None:
        """删除任务。delete_files=False 仅移除记录；True 同时删除 staging 内的产物。"""
        task = self._get_task(task_id)
        deferred_delete = False
        if task.remote_id:
            backend = self.backends.get(task.backend)
            if backend is not None:
                try:
                    deferred_delete = bool(
                        backend.remove(task.remote_id, delete_files=delete_files)
                    )
                except Exception as exc:
                    raise QueueError(f"删除远端任务失败: {exc}") from exc
        if delete_files and not deferred_delete:
            # 下载中的任务尚未写 staging_dir（完成时才有），目录按 staging/<task_id> 约定计算。
            target = (
                Path(task.staging_dir)
                if task.staging_dir
                else self.staging_root / str(task.id)
            )
            if target.exists():
                self._delete_staging_path(target)
        self.db.delete_task(task_id)

    def _delete_staging_path(self, target: Path) -> None:
        root = self.staging_root.resolve()
        try:
            resolved = target.resolve()
        except OSError as exc:
            raise QueueError(f"无法解析暂存路径: {target}") from exc
        if resolved == root or root not in resolved.parents:
            raise QueueError(f"拒绝删除 staging 之外的路径: {target}")
        if resolved.is_dir():
            shutil.rmtree(resolved)
        elif resolved.exists():
            resolved.unlink()

    # ------------------------------------------------------------------ 下载会话准备

    @_synchronized
    def prepare_session(
        self,
        *,
        now_ms: int | None = None,
        reset_downloading: bool = True,
        retry_failed: bool = False,
    ) -> dict[str, int]:
        """开始新的下载会话前整理任务：

        - reset_downloading=True（本地托管的新 aria2c 会话）：旧会话的 downloading 任务已不可能继续，
          置 failed（可配合 retry_failed=True 重新排队）；
        - 所有 pending 任务入队；
        - retry_failed=True 时，failed/cancelled 任务重试（pending→queued）。
        返回计数：failed_stale / enqueued_pending / retried。
        """
        now = self._now_ms() if now_ms is None else int(now_ms)
        stats = {"failed_stale": 0, "enqueued_pending": 0, "retried": 0}
        tasks = self.db.list_tasks(
            status=[
                TaskStatus.DOWNLOADING,
                TaskStatus.PENDING,
                TaskStatus.FAILED,
                TaskStatus.CANCELLED,
            ],
            limit=100000,
        )
        for task in tasks:
            if task.status == TaskStatus.DOWNLOADING:
                if not reset_downloading:
                    continue
                self.db.transition_task(
                    task.id,
                    TaskStatus.FAILED,
                    message="上次下载会话已结束",
                    error="上次 aria2 会话已结束；如需重试请用 run --retry-failed 或重新下载",
                    now_ms=now,
                    speed_bps=0,
                )
                stats["failed_stale"] += 1
                if retry_failed:
                    self.retry(task.id)
                    stats["retried"] += 1
            elif task.status == TaskStatus.PENDING:
                self.enqueue(task.id)
                stats["enqueued_pending"] += 1
            elif retry_failed and task.status in RETRYABLE_STATUSES:
                self.retry(task.id)
                stats["retried"] += 1
        return stats

    # ------------------------------------------------------------------ 启动恢复

    @_synchronized
    def recover(self) -> RecoverReport:
        """启动时恢复未完成任务：保留状态；下载中但缺远端 id 的孤儿任务置为失败。"""
        now = self._now_ms()
        report = RecoverReport()
        tasks = self.db.list_tasks(limit=100000)
        for task in tasks:
            report.total += 1
            report.counts[task.status] = report.counts.get(task.status, 0) + 1
            if task.status == TaskStatus.DOWNLOADING and not task.remote_id:
                message = "远端任务 id 缺失，无法恢复"
                self.db.transition_task(
                    task.id,
                    TaskStatus.FAILED,
                    message=message,
                    error=message,
                    now_ms=now,
                    speed_bps=0,
                )
                report.failed_orphans += 1
                report.counts[TaskStatus.DOWNLOADING] = (
                    report.counts.get(TaskStatus.DOWNLOADING, 0) - 1
                )
                report.counts[TaskStatus.FAILED] = report.counts.get(TaskStatus.FAILED, 0) + 1
        return report


__all__ = ["TaskQueue", "ACTIVE_STATUSES", "CANCELABLE_STATUSES", "RETRYABLE_STATUSES"]
