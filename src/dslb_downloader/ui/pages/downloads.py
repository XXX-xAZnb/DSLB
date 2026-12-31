"""下载页：进行中 / 排队 / 失败任务与队列控制。"""
from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QButtonGroup,
    QDialog,
    QFrame,
    QHBoxLayout,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from ...core.models import DownloadTask, TaskStatus
from ...core.redact import redact_text, redact_url
from ..dialogs.manual_download import ManualDownloadDialog
from ..dialogs.netdisk_dialog import NetdiskDialog
from ..format import (
    fmt_remaining,
    fmt_size,
    fmt_speed,
    status_label,
    status_tone,
)
from ..icons import make_icon
from ..runtime import Runtime
from ..theme import tokens
from ..widgets import (
    ElidedLabel,
    EmptyState,
    PageHeader,
    StatCard,
    StatusBadge,
    confirm_action,
    make_label,
)
from ..workers import run_async

COMPLETED_STATUSES = (TaskStatus.COMPLETED, TaskStatus.IMPORT_READY, TaskStatus.IMPORTED)
FILTERS: tuple[tuple[str, str], ...] = (
    ("all", "全部"),
    ("active", "进行中"),
    ("queued", "排队"),
    ("failed", "失败"),
)

FILTER_STATUSES: dict[str, set[str]] = {
    "all": {
        TaskStatus.PENDING,
        TaskStatus.QUEUED,
        TaskStatus.DOWNLOADING,
        TaskStatus.PAUSED,
        TaskStatus.FAILED,
        TaskStatus.CANCELLED,
    },
    "active": {TaskStatus.DOWNLOADING, TaskStatus.PAUSED},
    "queued": {TaskStatus.PENDING, TaskStatus.QUEUED},
    "failed": {TaskStatus.FAILED, TaskStatus.CANCELLED},
}


class TaskCard(QFrame):
    def __init__(self, task: DownloadTask, on_action, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("TaskCard")
        self.task_id = task.id
        self._on_action = on_action
        self._built_status = ""
        self._progress_visible = True
        self.layout_root = QVBoxLayout(self)
        self.layout_root.setContentsMargins(14, 12, 14, 10)
        self.layout_root.setSpacing(6)

        top = QHBoxLayout()
        top.setSpacing(8)
        self.badge = StatusBadge("", "")
        top.addWidget(self.badge)
        self.title_label = make_label("", "CardTitle", wrap=True)
        top.addWidget(self.title_label, 1)
        self.layout_root.addLayout(top)

        self.progress = QProgressBar()
        self.progress.setObjectName("TaskProgress")
        self.progress.setRange(0, 1000)
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(6)
        self.layout_root.addWidget(self.progress)

        self.meta_label = make_label("", "CardMeta", wrap=True)
        self.layout_root.addWidget(self.meta_label)
        self.url_label = ElidedLabel("", mode=Qt.TextElideMode.ElideMiddle)
        self.url_label.setObjectName("MonoMuted")
        self.layout_root.addWidget(self.url_label)
        self.error_label = make_label("", "DangerText", wrap=True)
        self.layout_root.addWidget(self.error_label)

        self.buttons_row = QHBoxLayout()
        self.buttons_row.setSpacing(6)
        self.buttons_row.addStretch(1)
        self.layout_root.addLayout(self.buttons_row)
        self.update_task(task)

    def _clear_buttons(self) -> None:
        while self.buttons_row.count():
            item = self.buttons_row.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()

    def _accent(self) -> str:
        # 图标在浅/深主题都用当前强调色；主题切换时页面会重建卡片。
        runtime = getattr(self.window(), "runtime", None)
        mode = getattr(runtime, "theme", "light")
        return str(tokens(mode)["accent"])

    def _add_button(self, text: str, object_name: str, action: str, *, icon: str = "") -> None:
        button = QPushButton(text)
        button.setObjectName(object_name)
        if icon:
            button.setIcon(make_icon(icon, self._accent(), 13))
        button.clicked.connect(lambda _checked=False, a=action, t=self.task_id: self._on_action(a, t))
        self.buttons_row.addWidget(button)

    def _build_buttons(self, status: str) -> None:
        self._clear_buttons()
        self.buttons_row.addStretch(1)
        if status == TaskStatus.PENDING:
            self._add_button("开始", "Secondary", "start", icon="play")
            self._add_button("暂停", "Ghost", "pause")
        elif status == TaskStatus.QUEUED:
            self._add_button("暂停", "Ghost", "pause")
            self._add_button("取消", "Danger", "cancel")
        elif status == TaskStatus.DOWNLOADING:
            self._add_button("暂停", "Ghost", "pause", icon="pause")
            self._add_button("取消", "Danger", "cancel")
        elif status == TaskStatus.PAUSED:
            self._add_button("继续", "Primary", "resume", icon="play")
            self._add_button("取消", "Danger", "cancel")
        elif status in (TaskStatus.FAILED, TaskStatus.CANCELLED):
            self._add_button("重试", "Secondary", "retry", icon="refresh")
            self._add_button("删除", "Danger", "delete")
        self._built_status = status

    def update_task(self, task: DownloadTask) -> None:
        status = task.status
        self.title_label.setText(task.title or "（无标题）")
        self.badge.set_state(status_label(status), status_tone(status))
        self.url_label.setFullText(redact_url(task.source_url))
        self.url_label.setToolTip(task.source_url)
        progress_text = f"{task.progress * 100:.1f}%"
        if status == TaskStatus.DOWNLOADING:
            parts = [progress_text]
            if task.speed_bps:
                parts.append(fmt_speed(task.speed_bps))
            remaining = fmt_remaining(task.remaining_ms)
            if remaining:
                parts.append(f"剩余 {remaining}")
            elif task.remaining_ms is not None:
                parts.append("剩余 —")
            bt = task.meta.get("bt_status") if isinstance(task.meta, dict) else None
            progress_message = (
                str(task.meta.get("progress_message") or "").strip()
                if isinstance(task.meta, dict)
                else ""
            )
            if isinstance(bt, dict) and bt:
                if progress_message:
                    parts.append(progress_message)
                if bt.get("protocol") == "bt" or "seeders" in bt:
                    try:
                        seeders = max(0, int(bt.get("seeders") or 0))
                        peers = max(0, int(bt.get("peers") or 0))
                    except (TypeError, ValueError):
                        seeders, peers = 0, 0
                    parts.append(f"做种 {seeders} · 对端 {peers}")
                    if bt.get("waiting"):
                        try:
                            waited = max(0, int(bt.get("waited_seconds") or 0))
                        except (TypeError, ValueError):
                            waited = 0
                        parts.append(f"已等待 {waited}s")
            elif progress_message:
                parts.append(progress_message)
            self.meta_label.setText("  ·  ".join(parts))
        elif status == TaskStatus.PAUSED:
            self.meta_label.setText(f"已暂停  ·  {progress_text}")
        elif status == TaskStatus.QUEUED:
            self.meta_label.setText("排队中，等待派发")
        elif status == TaskStatus.PENDING:
            self.meta_label.setText("等待开始")
        elif status == TaskStatus.CANCELLED:
            self.meta_label.setText("已取消")
        else:
            self.meta_label.setText(status_label(status))
        self.progress.setValue(int(max(0.0, min(1.0, task.progress)) * 1000))
        visible_progress = status in (TaskStatus.DOWNLOADING, TaskStatus.PAUSED)
        self.progress.setVisible(visible_progress)
        self.error_label.setText(task.error or "")
        self.error_label.setVisible(bool(task.error))
        if self._built_status != status:
            self._build_buttons(status)


class DownloadsPage(QWidget):
    search_requested = Signal()
    open_completed = Signal()
    toast_requested = Signal(str, str)

    def __init__(self, runtime: Runtime, parent: QWidget | None = None):
        super().__init__(parent)
        self.runtime = runtime
        self._filter = "all"
        self._cards: dict[str, TaskCard] = {}
        self._list_sig: tuple | None = None
        self._build_ui()
        self.runtime.state_changed.connect(self.refresh)
        self.runtime.backend_changed.connect(self.refresh)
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
        "下载队列",
            "下载",
            "进行中的下载、排队任务与失败任务；内置引擎会在需要时自动启动。",
        )
        self.netdisk_button = QPushButton("网盘下载")
        self.netdisk_button.setObjectName("Secondary")
        self.netdisk_button.setIcon(make_icon("download", self._t("accent"), 14))
        self.netdisk_button.clicked.connect(self._open_netdisk_download)
        header.add_action(self.netdisk_button)
        self.add_button = QPushButton("添加下载")
        self.add_button.setObjectName("Secondary")
        self.add_button.setIcon(make_icon("plus", self._t("accent"), 14))
        self.add_button.clicked.connect(self._open_add_download)
        header.add_action(self.add_button)
        self.start_all_button = QPushButton("开始全部")
        self.start_all_button.setObjectName("Primary")
        self.start_all_button.setIcon(make_icon("play", self._t("accent_ink"), 14))
        self.start_all_button.clicked.connect(self._start_all)
        header.add_action(self.start_all_button)
        self.refresh_button = QPushButton("刷新")
        self.refresh_button.setObjectName("Secondary")
        self.refresh_button.setIcon(make_icon("refresh", self._t("accent"), 14))
        self.refresh_button.clicked.connect(self._manual_refresh)
        header.add_action(self.refresh_button)
        self.content_layout.addWidget(header)

        backend_card = QFrame()
        backend_card.setObjectName("Card")
        backend_row = QHBoxLayout(backend_card)
        backend_row.setContentsMargins(14, 10, 14, 10)
        backend_row.setSpacing(8)
        self.backend_badge = StatusBadge("内置引擎未启动", "")
        backend_row.addWidget(self.backend_badge)
        self.backend_label = make_label("", "CardMeta")
        backend_row.addWidget(self.backend_label, 1)
        self.backend_error = make_label("", "DangerText", wrap=True)
        backend_row.addWidget(self.backend_error)
        self.content_layout.addWidget(backend_card)

        stats_row = QHBoxLayout()
        stats_row.setSpacing(10)
        self.stat_downloading = StatCard("0", "下载中", "accent")
        self.stat_queued = StatCard("0", "排队 / 待开始")
        self.stat_paused = StatCard("0", "已暂停")
        self.stat_failed = StatCard("0", "失败 / 已取消")
        for card in (
            self.stat_downloading,
            self.stat_queued,
            self.stat_paused,
            self.stat_failed,
        ):
            stats_row.addWidget(card)
        self.content_layout.addLayout(stats_row)

        filter_row = QHBoxLayout()
        filter_row.setSpacing(6)
        self.filter_group = QButtonGroup(self)
        self.filter_group.setExclusive(True)
        self.filter_buttons: dict[str, QPushButton] = {}
        for key, label in FILTERS:
            button = QPushButton(label)
            button.setObjectName("Chip")
            button.setCheckable(True)
            button.clicked.connect(lambda _checked=False, k=key: self._set_filter(k))
            self.filter_group.addButton(button)
            self.filter_buttons[key] = button
            filter_row.addWidget(button)
        self.filter_buttons["all"].setChecked(True)
        filter_row.addStretch(1)
        self.content_layout.addLayout(filter_row)

        self.list_container = QWidget()
        self.list_layout = QVBoxLayout(self.list_container)
        self.list_layout.setContentsMargins(0, 0, 0, 0)
        self.list_layout.setSpacing(10)
        self.content_layout.addWidget(self.list_container)
        self.content_layout.addStretch(1)

    def _set_filter(self, key: str) -> None:
        self._filter = key
        self._list_sig = None
        self.refresh()

    def _manual_refresh(self) -> None:
        self._list_sig = None
        self.refresh()

    # ------------------------------------------------------------------ 刷新

    def refresh(self) -> None:
        try:
            all_tasks = self.runtime.db.list_tasks(limit=100000)
        except Exception:
            return
        active = [t for t in all_tasks if t.status not in COMPLETED_STATUSES]
        self.stat_downloading.set_value(
            sum(1 for t in active if t.status == TaskStatus.DOWNLOADING),
            "accent" if any(t.status == TaskStatus.DOWNLOADING for t in active) else "",
        )
        self.stat_queued.set_value(
            sum(1 for t in active if t.status in (TaskStatus.PENDING, TaskStatus.QUEUED))
        )
        self.stat_paused.set_value(sum(1 for t in active if t.status == TaskStatus.PAUSED))
        failed_count = sum(1 for t in active if t.status in (TaskStatus.FAILED, TaskStatus.CANCELLED))
        self.stat_failed.set_value(failed_count, "danger" if failed_count else "")

        if self.runtime.backend_active:
            self.backend_badge.set_state("内置引擎就绪", "success")
            self.backend_label.setText(self.runtime.backend_message)
        else:
            self.backend_badge.set_state("内置引擎未启动", "")
            self.backend_label.setText("点击「开始全部」或下载/检查订阅时自动启动")
        self.backend_error.setText(self.runtime._last_tick_error or "")

        allowed = FILTER_STATUSES[self._filter]
        visible = [t for t in active if t.status in allowed]
        sig = (self.runtime.theme, self._filter, tuple(t.id for t in visible))
        if sig != self._list_sig:
            self._list_sig = sig
            self._rebuild(visible)
        else:
            for task in visible:
                card = self._cards.get(task.id)
                if card is not None:
                    card.update_task(task)

    def _clear_list(self) -> None:
        self._cards.clear()
        while self.list_layout.count():
            item = self.list_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()

    def _rebuild(self, tasks: list[DownloadTask]) -> None:
        self._clear_list()
        if not tasks:
            title = "没有待处理任务" if self._filter == "all" else "该状态下没有任务"
            if self._filter == "all":
                subtitle = "搜索作品下载一条，或在索引/订阅页检查订阅。"
            else:
                subtitle = "切换到「全部」查看其他任务。"
            actions = []
            if self._filter == "all":
                add_btn = QPushButton("添加下载")
                add_btn.setObjectName("Primary")
                add_btn.setIcon(make_icon("plus", self._t("accent_ink"), 14))
                add_btn.clicked.connect(self._open_add_download)
                search_btn = QPushButton("搜索作品")
                search_btn.setObjectName("Secondary")
                search_btn.clicked.connect(self.search_requested.emit)
                completed_btn = QPushButton("查看已完成")
                completed_btn.setObjectName("Ghost")
                completed_btn.clicked.connect(self.open_completed.emit)
                actions = [add_btn, search_btn, completed_btn]
            self.list_layout.addWidget(
                EmptyState(title, subtitle, actions, glyph="⌁")
            )
            return
        for task in tasks:
            card = TaskCard(task, self._on_action)
            self._cards[task.id] = card
            self.list_layout.addWidget(card)

    # ------------------------------------------------------------------ 操作

    def _open_netdisk_download(self) -> None:
        dialog = NetdiskDialog(self.runtime, self)
        if dialog.exec() != QDialog.DialogCode.Accepted or not dialog.payloads:
            return
        payloads = [dict(item) for item in dialog.payloads]
        self.start_netdisk_payloads(payloads)

    def start_netdisk_payloads(self, payloads: list[dict]) -> None:
        payloads = [dict(item) for item in (payloads or [])]
        if not payloads:
            return
        self._toast(f"正在添加 {len(payloads)} 个网盘下载任务…", "info")

        def launch() -> None:
            def worker() -> tuple[list[str], list[str]]:
                created: list[str] = []
                failed: list[str] = []
                for item in payloads:
                    try:
                        task = self.runtime.download_url(
                            item["url"],
                            title=str(item.get("title") or ""),
                            media_type=str(item.get("media_type") or "movie"),
                            extra_meta={"netdisk_provider": str(item.get("provider") or "")},
                        )
                        created.append(str(getattr(task, "title", "") or item.get("title") or ""))
                    except Exception as exc:  # noqa: BLE001
                        failed.append(redact_text(str(exc))[:120])
                return created, failed

            run_async(
                worker,
                on_success=self._after_netdisk_downloads,
                on_error=lambda message: self._toast(f"添加网盘下载失败：{message}", "danger"),
            )

        request_refresh = getattr(self.runtime, "request_network_refresh", None)
        if callable(request_refresh):
            request_refresh(launch)
        else:
            launch()

    def _after_netdisk_downloads(self, result: object) -> None:
        created: list[str] = []
        failed: list[str] = []
        if isinstance(result, tuple) and len(result) == 2:
            created = list(result[0] or [])
            failed = list(result[1] or [])
        self._manual_refresh()
        if created:
            message = f"已添加 {len(created)} 个网盘下载任务"
            tone = "success"
            if failed:
                message += f"，{len(failed)} 个失败：{failed[0]}"
                tone = "warning"
            self._toast(message, tone)
        elif failed:
            self._toast(f"网盘下载任务添加失败：{failed[0]}", "danger")

    def _open_add_download(self) -> None:
        dialog = ManualDownloadDialog(self.runtime, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        payload = dict(dialog.payload or {})
        source = str(payload.get("source") or "").strip()
        if not source:
            return
        self._toast("正在添加下载任务…", "info")

        def launch() -> None:
            run_async(
                self.runtime.download_url,
                args=(source,),
                kwargs={
                    "title": str(payload.get("title") or ""),
                    "media_type": str(payload.get("media_type") or "anime"),
                },
                on_success=self._after_manual_download,
                on_error=lambda message: self._toast(f"添加下载失败：{message}", "danger"),
            )

        request_refresh = getattr(self.runtime, "request_network_refresh", None)
        if callable(request_refresh):
            request_refresh(launch)
        else:
            launch()

    def _after_manual_download(self, task: object) -> None:
        title = str(getattr(task, "title", "") or "")
        self._manual_refresh()
        self._toast(f"已添加下载任务：{title}" if title else "已添加下载任务", "success")

    def _start_all(self) -> None:
        self.toast_requested.emit("正在启动内置引擎并派发队列…", "info")

        def launch() -> None:
            run_async(
                self.runtime.start_queue,
                on_success=self._after_start,
                on_error=lambda message: self._toast(f"启动失败：{message}", "danger"),
            )

        request_refresh = getattr(self.runtime, "request_network_refresh", None)
        if callable(request_refresh):
            request_refresh(launch)
        else:
            launch()

    def _after_start(self, _result: object) -> None:
        active = [
            t
            for t in self.runtime.db.list_tasks(limit=100000)
            if t.status in (TaskStatus.QUEUED, TaskStatus.DOWNLOADING)
        ]
        if active:
            self._toast(f"队列已启动 · {len(active)} 个任务等待或正在下载", "success")
        else:
            self._toast("队列已启动", "success")
        self._manual_refresh()

    def _toast(self, text: str, tone: str) -> None:
        self.toast_requested.emit(text, tone)

    def _on_action(self, action: str, task_id: str, *, network_ready: bool = False) -> None:
        task = self.runtime.db.get_task(task_id)
        if task is None:
            self.refresh()
            return
        if action in ("resume", "retry") and not network_ready:
            request_refresh = getattr(self.runtime, "request_network_refresh", None)
            if callable(request_refresh):
                request_refresh(lambda: self._on_action(action, task_id, network_ready=True))
                return
        try:
            if action == "start":
                self._start_all()
                return
            if action == "pause":
                self.runtime.pause_task(task_id)
                self._toast("已暂停下载", "info")
            elif action == "resume":
                self.runtime.resume_task(task_id)
                self._toast("已继续下载", "info")
            elif action == "cancel":
                if not confirm_action(
                    self, "取消下载", f"取消任务「{task.title}」？\n已下载的临时文件会保留在暂存区。", "取消任务", destructive=True
                ):
                    return
                self.runtime.cancel_task(task_id)
                self._toast("已取消任务", "info")
            elif action == "retry":
                self.runtime.retry_task(task_id)
                self._toast("已重新加入下载队列", "success")
            elif action == "delete":
                if not confirm_action(
                    self,
                    "删除任务",
                    f"删除任务「{task.title}」的记录？\n暂存区内的文件不会被删除。",
                    "删除记录",
                    destructive=True,
                ):
                    return
                self.runtime.delete_task(task_id, delete_files=False)
                self._toast("已删除任务记录", "info")
        except Exception as exc:
            self._toast(f"操作失败：{exc}", "danger")
        self.refresh()
