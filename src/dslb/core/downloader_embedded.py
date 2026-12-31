"""内置 DSLB-Downloader 的完成任务自动入库（不经 outbox/外部 CLI）。"""
from __future__ import annotations

import time
import shutil
from pathlib import Path
from typing import Any, Callable

from dslb_downloader.core.artifacts import (
    ArtifactError,
    DownloadArtifactBuilder,
    collect_task_files,
)
from dslb_downloader.core.db import Database as DownloaderDatabase
from dslb_downloader.core.models import TaskStatus
from dslb_downloader.core.redact import redact_text

from .catalog import Catalog
from .importer import ImportService


def _now_ms() -> int:
    return int(time.time() * 1000)


def auto_importable_task_ids(db: DownloaderDatabase) -> list[str]:
    """可自动入库的 Downloader 任务：已完成，或待入库且没有失败消息。"""
    out: list[str] = []
    try:
        # 只查候选状态（idx_tasks_status 覆盖），避免每 1.5s 全表读取并反序列化全部历史任务。
        tasks = db.list_tasks(
            status=[TaskStatus.COMPLETED, TaskStatus.IMPORT_READY], limit=1000
        )
    except Exception:
        return out
    for task in tasks:
        try:
            if task.status == TaskStatus.COMPLETED:
                out.append(task.id)
            elif (
                task.status == TaskStatus.IMPORT_READY
                and task.handoff_state != "imported"
                and not str(task.handoff_message or "").strip()
            ):
                out.append(task.id)
        except Exception:
            continue
    return out


def _mark_failed(dl_db: DownloaderDatabase, task_id: str, message: str) -> None:
    try:
        task = dl_db.get_task(task_id)
    except Exception:
        return
    if task is None or task.status == TaskStatus.IMPORTED:
        return
    text = message[:900]
    try:
        if task.status == TaskStatus.COMPLETED:
            dl_db.transition_task(
                task.id,
                TaskStatus.IMPORT_READY,
                message="入库失败，等待重试",
                now_ms=_now_ms(),
                handoff_state="exported",
                handoff_job_id=task.id,
                handoff_message=text,
            )
        elif task.status == TaskStatus.IMPORT_READY and task.handoff_state != "imported":
            dl_db.set_task_handoff(
                task.id,
                handoff_state="exported",
                handoff_job_id=task.id,
                handoff_message=text,
                now_ms=_now_ms(),
            )
    except Exception:
        pass


def import_task_to_library(
    downloader_db_path: str | Path,
    downloader_staging_root: str | Path,
    task_id: str,
    vault_db_path: str | Path,
    vault_root: str | Path,
    *,
    progress: Callable[[dict], None] | None = None,
    cleanup_staging: bool = False,
) -> dict[str, Any]:
    """把一个已完成/待入库的 Downloader 任务整理成 draft 并复制入库 DSLB。

    成功：任务 COMPLETED/IMPORT_READY → IMPORTED，handoff_state=imported；
    失败：停在 IMPORT_READY，handoff_state=exported，handoff_message=原因，可重试；
    默认保留 staging 原件与产物；cleanup_staging=True 时仅在入库成功后删除该任务暂存目录
    （入库失败保留暂存供重试）。
    """
    dl_db: DownloaderDatabase | None = None
    title = ""
    result: dict[str, Any] = {
        "task_id": str(task_id),
        "title": "",
        "success": False,
        "copied": 0,
        "duplicates": 0,
        "errors": 0,
        "item_ids": [],
        "new_item_ids": [],
        "message": "",
    }
    try:
        dl_db = DownloaderDatabase(downloader_db_path)
        task = dl_db.get_task(str(task_id))
        if task is None:
            raise ValueError(f"下载任务不存在：{task_id}")
        title = str(task.title or task.id)
        result["title"] = title
        if task.status == TaskStatus.IMPORTED or task.handoff_state == "imported":
            result["success"] = True
            result["message"] = "任务此前已入库 DSLB"
            return result
        if task.status not in (TaskStatus.COMPLETED, TaskStatus.IMPORT_READY):
            raise ValueError(f"任务状态 {task.status} 不是已完成/待入库，不能入库")
        if not str(task.staging_dir or "").strip():
            raise ArtifactError("任务缺少暂存目录，无法入库")
        root = Path(downloader_staging_root).resolve()
        task_dir = Path(str(task.staging_dir)).resolve()
        if task_dir == root or root not in task_dir.parents:
            raise ArtifactError("任务暂存目录不在 Downloader staging 内，拒绝入库")
        if not task_dir.is_dir():
            raise ArtifactError(f"任务暂存目录不存在：{task_dir}")
        files = collect_task_files(task_dir)
        if not files:
            raise ArtifactError("暂存目录里没有可入库的主产物文件")
        drafts = DownloadArtifactBuilder().build(task, [str(p) for p in files])
        if not drafts:
            raise ArtifactError("整理器没有产出可入库的 draft")

        catalog = Catalog(vault_db_path)
        try:
            service = ImportService(catalog, vault_root, progress=progress)
            report = service.import_drafts(drafts)
        finally:
            catalog.close()
        data = report.to_dict()
        outcomes = [o for o in (data.get("outcomes") or []) if isinstance(o, dict)]
        errors = int(data.get("errors", 0) or 0)
        copied = int(data.get("copied", 0) or 0)
        duplicates = int(data.get("duplicates", 0) or 0)
        item_ids: list[str] = []
        new_item_ids: list[str] = []
        for outcome in outcomes:
            iid = str(outcome.get("item_id") or "")
            if iid and iid not in item_ids:
                item_ids.append(iid)
            if outcome.get("status") == "copied" and iid and iid not in new_item_ids:
                new_item_ids.append(iid)
        success = bool(outcomes) and errors == 0
        result.update(
            {
                "success": success,
                "copied": copied,
                "duplicates": duplicates,
                "errors": errors,
                "item_ids": item_ids,
                "new_item_ids": new_item_ids,
            }
        )
        now = _now_ms()
        if success:
            # 记录本任务实际新建的库条目，供「删除记录时同时删除库中文件」精确判断归属；
            # 重复（duplicates）条目属于既有资料，绝不随任务记录一起删除。
            try:
                dl_db.merge_task_meta(
                    task.id,
                    {
                        "imported_item_ids": list(item_ids),
                        "imported_new_item_ids": list(new_item_ids),
                    },
                    now_ms=now,
                )
            except Exception:
                pass
            if copied:
                message = (
                    f"已自动入库 DSLB：新增 {copied} 个文件，重复 {duplicates} 个；"
                    f"条目 {', '.join(item_ids) or '—'}"
                )
            else:
                message = (
                    f"DSLB 已存在：重复 {duplicates} 个文件；"
                    f"条目 {', '.join(item_ids) or '—'}"
                )
            if task.status == TaskStatus.COMPLETED:
                task = dl_db.transition_task(
                    task.id,
                    TaskStatus.IMPORT_READY,
                    message="整理完成，准备入库 DSLB",
                    now_ms=now,
                    handoff_state="exported",
                    handoff_job_id=task.id,
                    handoff_message="",
                )
            dl_db.transition_task(
                task.id,
                TaskStatus.IMPORTED,
                message=message[:200],
                now_ms=now + 1,
                handoff_state="imported",
                handoff_job_id=task.id,
                handoff_message=message[:1000],
            )
            result["message"] = message
            if cleanup_staging:
                try:
                    if task_dir.is_dir():
                        shutil.rmtree(task_dir)
                except OSError:
                    pass  # 清理失败不影响已成功入库，残留可由任务删除选项处理
            return result
        details = [
            f"{Path(str(o.get('source') or '')).name or '文件'}：{o.get('message') or o.get('status')}"
            for o in outcomes
            if o.get("status") == "error"
        ]
        if not details:
            details = ["导入未产生有效结果"]
        message = "入库失败：" + "；".join(details)
        result["message"] = message[:800]
        _mark_failed(dl_db, task.id, message)
        return result
    except Exception as exc:  # noqa: BLE001 - 单任务失败不崩溃，保留重试
        message = f"入库失败：{redact_text(str(exc))[:700]}"
        result["message"] = message
        result["title"] = title or str(task_id)
        if dl_db is not None:
            _mark_failed(dl_db, str(task_id), message)
        return result
    finally:
        if dl_db is not None:
            try:
                dl_db.close()
            except Exception:
                pass


__all__ = ["auto_importable_task_ids", "import_task_to_library"]
