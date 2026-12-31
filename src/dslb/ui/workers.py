"""后台线程：导入（带进度信号）、扫描草稿、缩略图后台生成。"""
from __future__ import annotations

from PySide6.QtCore import QSize, Qt, QThread, Signal
from PySide6.QtGui import QImage, QImageReader

from ..core.jobs import run_import_job
from ..core.planning import plan_candidates

_ICON_MAX = QSize(264, 198)


def _scaled_icon_image(path) -> QImage | None:
    """在后台线程解码缩放缩略图，返回可跨线程传递的 QImage（UI 线程不再解码大图）。

    用 QImageReader 直接按目标尺寸解码（等比缩放），比整图解码后再 SmoothTransformation 更省时。
    """
    reader = QImageReader(str(path))
    reader.setAutoTransform(True)
    src_size = reader.size()
    if src_size.isValid() and (
        src_size.width() > _ICON_MAX.width() or src_size.height() > _ICON_MAX.height()
    ):
        reader.setScaledSize(src_size.scaled(_ICON_MAX, Qt.AspectRatioMode.KeepAspectRatio))
    img = reader.read()
    return None if img.isNull() else img


class ImportWorker(QThread):
    succeeded = Signal(int, dict)
    failed = Signal(int, str)
    progress = Signal(dict)

    def __init__(self, db_path: str, vault_root: str, job_id: int, payload: dict, parent=None):
        super().__init__(parent)
        self._db_path = db_path
        self._vault_root = vault_root
        self._job_id = job_id
        self._payload = payload

    def run(self) -> None:  # noqa: D401
        try:
            data = run_import_job(
                self._db_path,
                self._vault_root,
                self._job_id,
                self._payload,
                progress=self.progress.emit,
            )
            self.succeeded.emit(self._job_id, data)
        except Exception as exc:  # 线程内兜底，错误交给 UI 显示
            self.failed.emit(self._job_id, f"{type(exc).__name__}: {exc}")


class ScanWorker(QThread):
    """后台扫描所选路径并生成导入草稿（大文件夹/相机照片批次不冻结 UI）。"""

    succeeded = Signal(object, object)  # drafts(list[ItemDraft]), errors(list[str])
    failed = Signal(str)
    progress = Signal(dict)

    def __init__(self, paths: list, parent=None):
        super().__init__(parent)
        self._paths = list(paths)

    def run(self) -> None:  # noqa: D401
        try:
            drafts, errors = plan_candidates(self._paths, progress=self.progress.emit)
            self.succeeded.emit(drafts, errors)
        except Exception as exc:
            self.failed.emit(f"{type(exc).__name__}: {exc}")


class ThumbnailWorker(QThread):
    """后台补齐/解码缩略图：独立 SQLite 连接；每个条目发回缩放后的 QImage 供 UI 直接转图标。

    - 条目 cover_rel 缺失：调 ThumbnailService.ensure_thumbnail 生成（RAW/视频抽帧等重活在本线程）；
    - 条目已有 cover_rel 缓存：直接在本线程读图并缩到图标尺寸，切换分类时 UI 线程零磁盘解码。
    """

    ready = Signal(object)  # 批量 [(item_id, rel_path), ...]；图像经 image_sink 字典交接
    progress = Signal(int, int)

    def __init__(
        self,
        db_path: str,
        vault_root: str,
        item_ids: list[str],
        parent=None,
        *,
        image_sink: dict | None = None,
    ):
        super().__init__(parent)
        self._db_path = db_path
        self._vault_root = vault_root
        self._item_ids = list(item_ids)
        self.item_ids = tuple(self._item_ids)  # 供 UI 判断当前窗口是否已被在跑批次覆盖
        # QImage 不直接塞进跨线程 Qt 信号（PySide 逐对象转换极慢）；改为 GIL 字典交接 + 轻量信号
        self._image_sink = image_sink if image_sink is not None else {}

    def stop(self) -> None:
        self.requestInterruption()

    def run(self) -> None:  # noqa: D401
        from pathlib import Path

        from ..core.catalog import Catalog
        from ..core.thumbnails import ThumbnailService

        total = len(self._item_ids)
        if not total:
            return
        root = Path(self._vault_root)
        catalog = None
        try:
            catalog = Catalog(self._db_path)
            service = ThumbnailService(catalog, root)
            batch: list[tuple[str, str]] = []
            for idx, item_id in enumerate(self._item_ids):
                if self.isInterruptionRequested():
                    break
                rel = ""
                img = None
                try:
                    item = catalog.get_item(item_id) or {}
                    rel = str(item.get("cover_rel") or "")
                    if rel == "-":
                        rel = ""
                    path = root.joinpath(*rel.split("/")) if rel else None
                    if rel and path is not None and path.exists():
                        img = _scaled_icon_image(path)
                    elif not rel or path is None or not path.exists():
                        # 未生成或缓存文件丢失：重活在本线程生成，再解码缩放
                        rel = service.ensure_thumbnail(item_id) or ""
                        if rel:
                            path = root.joinpath(*rel.split("/"))
                            img = _scaled_icon_image(path) if path.exists() else None
                except Exception:
                    rel, img = "", None
                if img is not None and rel:
                    # 背压：UI 未消费的待交接图像过多时稍等，避免一次性堆出大量 RGB 缓冲
                    while len(self._image_sink) > 64 and not self.isInterruptionRequested():
                        self.msleep(4)
                    self._image_sink[item_id] = img
                batch.append((item_id, rel))
                # 跨线程信号按批发送（逐条 PySide 队列信号在 Windows 上开销很大）
                if len(batch) >= 48 or idx == total - 1:
                    self.ready.emit(batch)
                    batch = []
            if batch:
                self.ready.emit(batch)
        finally:
            if catalog is not None:
                try:
                    catalog.close()
                except Exception:
                    pass


class LibraryTransferWorker(QThread):
    """后台执行整库导出/转移，进度信号交给 ProgressDialog。"""

    progress = Signal(dict)
    succeeded = Signal(str, dict)
    failed = Signal(str, str)

    def __init__(self, mode: str, vault_root: str, dest_root: str, parent=None):
        super().__init__(parent)
        self._mode = str(mode)
        self._vault_root = str(vault_root)
        self._dest_root = str(dest_root)

    def run(self) -> None:  # noqa: D401
        from ..core.library_transfer import export_library, transfer_library

        try:
            fn = transfer_library if self._mode == "transfer" else export_library
            result = fn(self._vault_root, self._dest_root, progress=self.progress.emit)
            self.succeeded.emit(self._mode, result)
        except Exception as exc:  # 线程内兜底，错误交给 UI 显示
            self.failed.emit(self._mode, f"{type(exc).__name__}: {exc}")
