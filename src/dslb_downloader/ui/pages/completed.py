"""已完成页：已下载任务的产物、暂存位置与删除。"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from PySide6.QtCore import QUrl, Qt, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QCheckBox,
    QFrame,
    QHBoxLayout,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from ...core.models import DownloadTask, TaskStatus
from ...core.queue import QueueError
from ..format import (
    fmt_duration,
    fmt_size,
    fmt_time,
    list_task_files,
    media_label,
    status_label,
    status_tone,
)
from ..icons import make_icon
from ..runtime import Runtime, classify_files
from ..theme import tokens
from ..widgets import (
    ElidedLabel,
    EmptyState,
    PageHeader,
    StatCard,
    StatusBadge,
    make_label,
)

DONE_STATUSES = {TaskStatus.COMPLETED, TaskStatus.IMPORT_READY, TaskStatus.IMPORTED}


class CompletedCard(QFrame):
    def __init__(
        self,
        task: DownloadTask,
        *,
        files: list[dict[str, Any]],
        on_delete: Callable[[DownloadTask], None],
        on_open: Callable[[DownloadTask], None],
        on_import: Callable[[DownloadTask], None] | None = None,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.setObjectName("TaskCard")
        self.task = task
        handoff_state = task.handoff_state or "none"
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 10)
        layout.setSpacing(6)

        top = QHBoxLayout()
        top.setSpacing(8)
        top.addWidget(StatusBadge(status_label(task.status), status_tone(task.status)))
        if handoff_state == "imported" or task.status == TaskStatus.IMPORTED:
            pass  # 状态徽标已显示「已入库」
        elif task.handoff_message:
            top.addWidget(StatusBadge("入库失败 · 可重试", "danger"))
        elif task.status == TaskStatus.IMPORT_READY:
            top.addWidget(StatusBadge("待入库", "info"))
        elif task.status == TaskStatus.COMPLETED:
            top.addWidget(StatusBadge("等待自动入库", "info"))
        title = make_label(task.title or "（无标题）", "CardTitle", wrap=True)
        top.addWidget(title, 1)
        if task.finished_at_ms:
            top.addWidget(make_label(fmt_time(task.finished_at_ms), "MonoMuted"))
        layout.addLayout(top)

        meta_bits = [
            f"#{task.id}",
            media_label(task.media_type),
            f"任务类型 {task.target_kind or '—'}",
        ]
        task_meta = task.meta if isinstance(task.meta, dict) else {}
        video_info = task_meta.get("video_info") if isinstance(task_meta.get("video_info"), dict) else {}
        if video_info:
            for piece in (
                video_info.get("season_title"),
                video_info.get("episode_title") if video_info.get("season_title") else "",
                video_info.get("author"),
                video_info.get("bvid"),
            ):
                text = str(piece or "").strip()
                if text and text not in meta_bits:
                    meta_bits.append(text)
            duration_text = fmt_duration(
                video_info.get("episode_duration_seconds") or video_info.get("duration_seconds")
            )
            if duration_text:
                meta_bits.append(duration_text)
            download_result = (
                task_meta.get("download_result")
                if isinstance(task_meta.get("download_result"), dict)
                else {}
            )
            if download_result.get("video_quality"):
                meta_bits.append(f"画质 {download_result['video_quality']}")
        if task.subscription_id:
            meta_bits.append(f"订阅 {task.subscription_id}")
        layout.addWidget(make_label("  ·  ".join(meta_bits), "CardMeta", wrap=True))
        if task.handoff_message and handoff_state != "imported" and task.status != TaskStatus.IMPORTED:
            layout.addWidget(make_label(f"入库失败：{task.handoff_message}", "DangerText", wrap=True))

        primary, sidecar = classify_files(files)
        if primary:
            for row in primary:
                file_row = QHBoxLayout()
                file_row.setSpacing(8)
                name_label = ElidedLabel(row["name"], mode=Qt.TextElideMode.ElideMiddle)
                file_row.addWidget(name_label, 1)
                size_label = make_label(fmt_size(row.get("size_bytes")), "MonoMuted")
                file_row.addWidget(size_label)
                layout.addLayout(file_row)
            total = sum(int(row.get("size_bytes") or 0) for row in primary)
            summary = f"主产物 {len(primary)} 个 · {fmt_size(total)}"
            if sidecar:
                summary += f" · 另有 {len(sidecar)} 个辅助文件（.torrent / .part 等）"
            layout.addWidget(make_label(summary, "MonoMuted"))
        else:
            layout.addWidget(make_label("暂存目录里没有找到产物文件。", "DangerText"))
            if sidecar:
                layout.addWidget(
                    make_label(f"仅有 {len(sidecar)} 个辅助文件（.torrent / .part 等）", "MonoMuted")
                )

        path_label = ElidedLabel(task.staging_dir or "（无暂存路径）", mode=Qt.TextElideMode.ElideMiddle)
        path_label.setObjectName("MonoMuted")
        path_label.setToolTip(task.staging_dir or "")
        layout.addWidget(path_label)

        actions = QHBoxLayout()
        actions.setSpacing(6)
        actions.addStretch(1)
        if task.status != TaskStatus.IMPORTED and handoff_state != "imported":
            import_button = QPushButton("重试入库" if task.handoff_message else "立即入库")
            import_button.setObjectName("Secondary")
            import_button.clicked.connect(
                lambda _checked=False, t=task: on_import(t) if on_import is not None else None
            )
            actions.addWidget(import_button)
        open_button = QPushButton("打开文件夹")
        open_button.setObjectName("Secondary")
        open_button.clicked.connect(lambda _checked=False, t=task: on_open(t))
        actions.addWidget(open_button)
        delete_button = QPushButton("删除…")
        delete_button.setObjectName("Danger")
        delete_button.clicked.connect(lambda _checked=False, t=task: on_delete(t))
        actions.addWidget(delete_button)
        layout.addLayout(actions)


class CompletedPage(QWidget):
    open_downloads = Signal()
    toast_requested = Signal(str, str)
    import_requested = Signal(str)

    def __init__(self, runtime: Runtime, parent: QWidget | None = None):
        super().__init__(parent)
        self.runtime = runtime
        self._signature: tuple | None = None
        self._build_ui()
        self.runtime.state_changed.connect(self.refresh)
        self.refresh()

    def _t(self, key: str) -> str:
        return str(tokens(self.runtime.theme)[key])

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        content = QWidget()
        self.content_layout = QVBoxLayout(content)
        self.content_layout.setContentsMargins(32, 24, 32, 28)
        self.content_layout.setSpacing(16)
        scroll.setWidget(content)
        outer.addWidget(scroll)

        header = PageHeader(
            "已完成",
            "已完成",
            "下载完成后自动复制入库 DSLB 资料库；暂存原件保留，入库失败可重试。",
        )
        self.open_dir_button = QPushButton("打开暂存目录")
        self.open_dir_button.setObjectName("Secondary")
        self.open_dir_button.setIcon(make_icon("folder", self._t("accent"), 14))
        self.open_dir_button.clicked.connect(self._open_staging_root)
        header.add_action(self.open_dir_button)
        refresh = QPushButton("刷新")
        refresh.setObjectName("Ghost")
        refresh.clicked.connect(self._manual_refresh)
        header.add_action(refresh)
        self.content_layout.addWidget(header)

        stats_row = QHBoxLayout()
        stats_row.setSpacing(10)
        self.stat_count = StatCard("0", "已完成任务")
        self.stat_size = StatCard("0 B", "主产物总体积", "accent")
        self.stat_recent = StatCard("—", "最近完成")
        stats_row.addWidget(self.stat_count)
        stats_row.addWidget(self.stat_size)
        stats_row.addWidget(self.stat_recent)
        self.content_layout.addLayout(stats_row)

        self.list_container = QWidget()
        self.list_layout = QVBoxLayout(self.list_container)
        self.list_layout.setContentsMargins(0, 0, 0, 0)
        self.list_layout.setSpacing(10)
        self.content_layout.addWidget(self.list_container)
        self.content_layout.addStretch(1)

    def _manual_refresh(self) -> None:
        self._signature = None
        self.refresh()

    def _task_files(self, task: DownloadTask) -> list[dict[str, Any]]:
        return list_task_files(task.staging_dir)

    def refresh(self) -> None:
        try:
            tasks = [
                task
                for task in self.runtime.db.list_tasks(limit=100000)
                if task.status in DONE_STATUSES
            ]
        except Exception:
            return
        tasks.sort(key=lambda t: (t.finished_at_ms or 0, t.created_at_ms or 0), reverse=True)
        files_by_task = {task.id: self._task_files(task) for task in tasks}
        primary_total = 0
        for task in tasks:
            primary, _ = classify_files(files_by_task[task.id])
            primary_total += sum(int(row.get("size_bytes") or 0) for row in primary)
        self.stat_count.set_value(len(tasks))
        self.stat_size.set_value(fmt_size(primary_total), "accent" if primary_total else "")
        newest = tasks[0].finished_at_ms if tasks else None
        self.stat_recent.set_value(fmt_time(newest) if newest else "—")

        signature = (
            self.runtime.theme,
            tuple(
                (
                    task.id,
                    task.status,
                    task.title,
                    task.finished_at_ms,
                    task.staging_dir,
                    task.handoff_state,
                    task.handoff_job_id,
                    task.handoff_message,
                )
                for task in tasks
            ),
            tuple(tuple((f["name"], f["size_bytes"]) for f in files_by_task[task.id]) for task in tasks),
        )
        if signature == self._signature:
            return
        self._signature = signature
        self._rebuild(tasks, files_by_task)

    def _clear_list(self) -> None:
        while self.list_layout.count():
            item = self.list_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()

    def _rebuild(self, tasks: list[DownloadTask], files_by_task: dict[str, list[dict[str, Any]]]) -> None:
        self._clear_list()
        if not tasks:
            go_downloads = QPushButton("去下载页")
            go_downloads.setObjectName("Secondary")
            go_downloads.clicked.connect(self.open_downloads.emit)
            self.list_layout.addWidget(
                EmptyState(
                    "还没有完成的下载",
                    "下载完成的任务和产物会出现在这里。",
                    [go_downloads],
                    glyph="◎",
                )
            )
            return
        for task in tasks:
            card = CompletedCard(
                task,
                files=files_by_task[task.id],
                on_delete=self._delete_task,
                on_open=self._open_folder,
                on_import=self._request_import,
            )
            self.list_layout.addWidget(card)

    def _request_import(self, task: DownloadTask) -> None:
        self.import_requested.emit(task.id)

    def _open_folder(self, task: DownloadTask) -> None:
        target = task.staging_dir or str(self.runtime.paths.staging_dir)
        path = Path(target)
        if not path.exists():
            path = self.runtime.paths.staging_dir
        if not path.exists():
            self.toast_requested.emit(f"目录不存在：{target}", "danger")
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))

    def _open_staging_root(self) -> None:
        root = self.runtime.paths.staging_dir
        root.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(root)))

    def _delete_task(self, task: DownloadTask) -> None:
        box = QMessageBox(self)
        box.setWindowTitle("删除已完成任务")
        box.setIcon(QMessageBox.Icon.Warning)
        box.setText(f"删除任务「{task.title}」的记录？")
        box.setInformativeText("删除记录后无法在「已完成」里看到它。")
        checkbox = QCheckBox("同时删除本地文件（暂存目录内的产物）")
        box.setCheckBox(checkbox)
        cancel_button = box.addButton("取消", QMessageBox.ButtonRole.RejectRole)
        delete_button = box.addButton("删除任务", QMessageBox.ButtonRole.DestructiveRole)
        box.setDefaultButton(cancel_button)
        box.exec()
        if box.clickedButton() is not delete_button:
            return
        try:
            self.runtime.delete_task(task.id, delete_files=checkbox.isChecked())
        except Exception as exc:
            self.toast_requested.emit(f"删除失败：{exc}", "danger")
            return
        self.toast_requested.emit(
            "已删除任务与本地文件" if checkbox.isChecked() else "已删除任务记录（文件保留）",
            "info",
        )
        self._signature = None
        self.refresh()
