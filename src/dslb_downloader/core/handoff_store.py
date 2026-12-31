"""整理与交接服务（批次 4 / 0.5.0）：导出 handoff v1 清单到 outbox，回写导入结果。

状态流（不改 DB schema；字段早已存在）：
- completed --export_task--> import_ready：清单原子写 <AppHome>/handoff/outbox/<task.id>.json，
  handoff_exports 记 exported_at；任务记 handoff_state=exported / handoff_job_id=task.id。
- import_ready --record_import_result(ok=True)--> imported：handoff_exports 记 imported_at/import_message，
  任务 handoff_state=imported（重复调用幂等）。
- record_import_result(ok=False) 只记录失败消息：imported_at 不动，任务保持 import_ready，
  可修正后重新导出或再次回写。

job_id 直接复用任务 id（形如 job_<12位十六进制>，满足 handoff JOB_ID_RE），一个任务一份清单。
本模块不直接改 DSLB 库；DSLB 侧真正的导入适配与回写调用留到批次 7。
"""
from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from .. import __version__
from .artifacts import ArtifactError, DownloadArtifactBuilder, collect_task_files
from .db import Database
from .handoff import HandoffError, build_manifest, verify_ready_files, write_manifest
from .models import DownloadTask, TaskStatus
from .paths import AppPaths
from .redact import redact_text

EXPORTABLE_STATUSES: tuple[str, ...] = (TaskStatus.COMPLETED, TaskStatus.IMPORT_READY)


def _now_ms() -> int:
    return int(time.time() * 1000)


class HandoffService:
    def __init__(
        self,
        db: Database,
        paths: AppPaths,
        *,
        builder: DownloadArtifactBuilder | None = None,
    ):
        self.db = db
        self.paths = paths
        self.builder = builder or DownloadArtifactBuilder()

    # ------------------------------------------------------------------ 内部

    def _task_dir(self, task: DownloadTask) -> Path:
        if not task.staging_dir:
            raise ArtifactError("任务缺少暂存目录，无法整理交接")
        root = self.paths.staging_dir.resolve()
        task_dir = Path(task.staging_dir).resolve()
        if task_dir == root or root not in task_dir.parents:
            raise ArtifactError("任务暂存目录不在 staging 内，拒绝导出")
        if not task_dir.is_dir():
            raise ArtifactError(f"任务暂存目录不存在：{task_dir}")
        return task_dir

    def _cleanup_torrent_cache(self, task_id: str) -> bool:
        cache_dir = self.paths.staging_dir / ".torrent-cache"
        target = cache_dir / f"{task_id}.torrent"
        try:
            if (
                cache_dir.is_dir()
                and target.is_file()
                and target.parent.resolve() == cache_dir.resolve()
            ):
                target.unlink()
                return True
        except OSError:
            return False
        return False

    # ------------------------------------------------------------------ 导出

    def export_task(self, task_id: str, *, now_ms: int | None = None) -> dict[str, Any]:
        """把一个已完成/待入库任务整理成 handoff 清单写入 outbox，并推进到 import_ready。"""
        now = _now_ms() if now_ms is None else int(now_ms)
        task = self.db.get_task(task_id)
        if task is None:
            raise KeyError(f"任务不存在：{task_id}")
        if task.status == TaskStatus.IMPORTED or task.handoff_state == "imported":
            raise ArtifactError("任务已标记为已导入，不能重复导出")
        if task.status not in EXPORTABLE_STATUSES:
            raise ArtifactError(f"只有已完成的任务才能导出交接（当前状态：{task.status}）")

        task_dir = self._task_dir(task)
        files = collect_task_files(task_dir)
        if not files:
            raise ArtifactError("暂存目录里没有可交接的产物文件")
        drafts = self.builder.build(task, [str(path) for path in files])
        if not drafts:
            raise ArtifactError("整理器没有产出 draft")

        job_id = task.id
        items = [
            {
                "job_id": job_id,
                "subscription_id": task.subscription_id,
                "backend": task.backend or "aria2",
                "status": "ready",
                "draft": draft,
            }
            for draft in drafts
        ]
        manifest = build_manifest(items, producer_version=__version__, generated_at_ms=now)
        problems = verify_ready_files(manifest)
        if problems:
            raise HandoffError("清单文件校验失败：" + "；".join(problems))
        manifest_path = write_manifest(self.paths.handoff_outbox, manifest)

        self.db.add_handoff_export(job_id, str(manifest_path), now_ms=now)
        if task.status == TaskStatus.COMPLETED:
            self.db.transition_task(
                task.id,
                TaskStatus.IMPORT_READY,
                message="已导出交接清单，待入库",
                now_ms=now,
                handoff_state="exported",
                handoff_job_id=job_id,
                handoff_message="",
            )
        else:  # import_ready：重复导出，不改状态，只刷新交接字段
            self.db.set_task_handoff(
                task.id,
                handoff_state="exported",
                handoff_job_id=job_id,
                handoff_message="",
                now_ms=now,
            )
        # 重新导出时清掉上一次导入失败的旧消息（导入成功会提前被拦截）
        record = self.db.get_handoff_export(job_id)
        if record is not None and record.get("import_message"):
            self.db.set_handoff_export_message(job_id, message="")
        cache_cleaned = self._cleanup_torrent_cache(task.id)

        updated = self.db.get_task(task.id)
        record = self.db.get_handoff_export(job_id) or {}
        return {
            "job_id": job_id,
            "task_id": task.id,
            "title": task.title,
            "manifest_path": str(manifest_path),
            "exported_at_ms": now,
            "imported_at_ms": record.get("imported_at_ms"),
            "item_count": len(items),
            "file_count": sum(len(item["draft"]["files"]) for item in items),
            "files": [rel for item in items for _abs, rel in item["draft"]["files"]],
            "task_status": updated.status if updated is not None else task.status,
            "handoff_state": updated.handoff_state if updated is not None else "exported",
            "torrent_cache_cleaned": cache_cleaned,
        }

    def export_all(self, *, now_ms: int | None = None) -> dict[str, Any]:
        """批量导出：所有 completed 与未导入的 import_ready 任务；其余跳过并记录原因。"""
        result: dict[str, Any] = {"exported": [], "skipped": [], "errors": []}
        for task in self.db.list_tasks(limit=100000):
            eligible = task.status == TaskStatus.COMPLETED or (
                task.status == TaskStatus.IMPORT_READY and task.handoff_state != "imported"
            )
            if not eligible:
                result["skipped"].append(
                    {
                        "task_id": task.id,
                        "title": task.title,
                        "status": task.status,
                        "handoff_state": task.handoff_state,
                    }
                )
                continue
            try:
                result["exported"].append(self.export_task(task.id, now_ms=now_ms))
            except (KeyError, ValueError, HandoffError) as exc:
                result["errors"].append(
                    {
                        "task_id": task.id,
                        "title": task.title,
                        "error": redact_text(str(exc)),
                    }
                )
        return result

    # ------------------------------------------------------------------ 导入结果回写

    def record_import_result(
        self,
        job_id: str,
        *,
        ok: bool = True,
        message: str = "",
        now_ms: int | None = None,
    ) -> dict[str, Any]:
        """回写 DSLB 侧导入结果。

        ok=True：handoff_exports.imported_at=now、import_message=message；任务 import_ready→imported
        （已 imported 时幂等更新消息）。ok=False：只记失败消息，imported_at 不变，任务保持待入库。
        """
        now = _now_ms() if now_ms is None else int(now_ms)
        record = self.db.get_handoff_export(job_id)
        if record is None:
            raise KeyError(f"交接导出记录不存在：{job_id}")
        text = redact_text(str(message or ""))[:1000]
        task = self.db.get_task_by_handoff_job(job_id)

        if ok:
            if task is not None:
                if task.status == TaskStatus.IMPORT_READY:
                    task = self.db.transition_task(
                        task.id,
                        TaskStatus.IMPORTED,
                        message=text or "DSLB 已导入",
                        now_ms=now,
                        handoff_state="imported",
                        handoff_message=text,
                    )
                elif task.status == TaskStatus.IMPORTED:
                    task = self.db.set_task_handoff(
                        task.id,
                        handoff_state="imported",
                        handoff_job_id=job_id,
                        handoff_message=text,
                        now_ms=now,
                    )
                else:
                    raise ArtifactError(
                        f"任务状态为 {task.status}，不在待入库/已导入，无法回写导入结果"
                    )
            self.db.mark_handoff_imported(job_id, imported_at_ms=now, message=text)
        else:
            self.db.set_handoff_export_message(job_id, message=text)
            if task is not None:
                task = self.db.set_task_handoff(
                    task.id,
                    handoff_state=(
                        "imported" if task.status == TaskStatus.IMPORTED else "exported"
                    ),
                    handoff_job_id=job_id,
                    handoff_message=text,
                    now_ms=now,
                )

        record = self.db.get_handoff_export(job_id) or {}
        return {
            "job_id": job_id,
            "task_id": task.id if task is not None else None,
            "ok": bool(ok),
            "task_status": task.status if task is not None else None,
            "handoff_state": task.handoff_state if task is not None else None,
            "exported_at_ms": record.get("exported_at_ms"),
            "imported_at_ms": record.get("imported_at_ms"),
            "message": text,
        }


__all__ = ["EXPORTABLE_STATUSES", "HandoffService"]
