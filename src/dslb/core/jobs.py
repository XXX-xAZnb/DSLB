"""任务处理函数（可脱离 Qt 运行，便于测试与将来 CLI 复用）。"""
from __future__ import annotations

from pathlib import Path
from typing import Callable

from .catalog import Catalog
from .drafts import ItemDraft
from .importer import ImportService


def run_import_job(
    db_path: str | Path,
    vault_root: str | Path,
    job_id: int,
    payload: dict,
    *,
    progress: Callable[[dict], None] | None = None,
) -> dict:
    """执行 import 任务；payload = {"drafts": [ItemDraft.to_dict(), ...]}。

    progress: 可选回调（后台线程里调用），接收 {percent,message,files_done,files_total,bytes_done,bytes_total}。
    """
    catalog = Catalog(db_path)
    try:
        catalog.mark_job_running(job_id)
        service = ImportService(catalog, vault_root, progress=progress)
        raw_drafts = payload.get("drafts")
        if not isinstance(raw_drafts, list):
            raise ValueError("导入任务缺少 drafts 列表")
        drafts = [ItemDraft.from_dict(d) for d in raw_drafts]
        report = service.import_drafts(drafts)
        data = report.to_dict()
        catalog.finish_job(job_id, "done", result=data)
        return data
    except Exception as exc:
        try:
            catalog.finish_job(job_id, "failed", error=str(exc))
        except Exception:
            pass
        raise
    finally:
        catalog.close()
