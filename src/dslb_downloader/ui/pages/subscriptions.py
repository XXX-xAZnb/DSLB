"""订阅页：列表、立即检查、预览、编辑、启停、删除。"""
from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from ...core.models import CheckReport, Subscription
from ..dialogs.preview_dialog import PreviewDialog
from ..dialogs.subscription_wizard import SubscriptionWizard
from ..format import (
    fmt_relative,
    fmt_time,
    first_run_label,
    media_label,
    rules_summary,
    source_label,
)
from ..icons import make_icon
from ..runtime import Runtime
from ..theme import tokens
from ..widgets import (
    EmptyState,
    PageHeader,
    StatCard,
    StatusBadge,
    confirm_action,
    make_label,
    set_property,
)
from ..workers import run_async


class SubscriptionsPage(QWidget):
    search_requested = Signal()
    open_downloads = Signal()
    toast_requested = Signal(str, str)

    def __init__(self, runtime: Runtime, parent: QWidget | None = None):
        super().__init__(parent)
        self.runtime = runtime
        self._signature: tuple = ()
        self._checking: set[str] = set()
        self._build_ui()
        self.runtime.state_changed.connect(self.refresh)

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
        "索引订阅",
            "索引/订阅",
            "管理索引订阅与筛选规则；启用中的订阅按「抓取间隔」自动检查新内容并加入下载队列，也可随时点「立即检查」。",
        )
        self.search_button = QPushButton("搜索作品")
        self.search_button.setObjectName("Secondary")
        self.search_button.setIcon(make_icon("search", self._t("accent"), 15))
        self.search_button.clicked.connect(self.search_requested.emit)
        header.add_action(self.search_button)
        self.new_button = QPushButton("新建订阅")
        self.new_button.setObjectName("Primary")
        self.new_button.setIcon(make_icon("plus", self._t("accent_ink"), 15))
        self.new_button.clicked.connect(lambda: self._open_wizard())
        header.add_action(self.new_button)
        self.content_layout.addWidget(header)

        stats_row = QHBoxLayout()
        stats_row.setSpacing(10)
        self.stat_enabled = StatCard("0", "启用中")
        self.stat_disabled = StatCard("0", "已停用")
        self.stat_error = StatCard("0", "上次检查异常")
        stats_row.addWidget(self.stat_enabled)
        stats_row.addWidget(self.stat_disabled)
        stats_row.addWidget(self.stat_error)
        self.content_layout.addLayout(stats_row)

        self.list_container = QWidget()
        self.list_layout = QVBoxLayout(self.list_container)
        self.list_layout.setContentsMargins(0, 0, 0, 0)
        self.list_layout.setSpacing(10)
        self.content_layout.addWidget(self.list_container)
        self.content_layout.addStretch(1)

    # ------------------------------------------------------------------ 数据刷新

    def _sub_signature(self, subs: list[Subscription]) -> tuple:
        return (self.runtime.theme, tuple(
            (
                s.id,
                s.name,
                s.enabled,
                s.source_type,
                s.source_url,
                s.interval_min,
                s.updated_at_ms,
                s.last_status,
                s.last_checked_at_ms,
                s.last_error,
                tuple(s.tags),
                tuple(sorted((s.extra or {}).items())),
                tuple(sorted((s.rules or {}).items())),
                s.title_template,
            )
            for s in subs
        ))

    def refresh(self) -> None:
        try:
            subs = self.runtime.list_subscriptions()
        except Exception:
            return
        self.stat_enabled.set_value(sum(1 for s in subs if s.enabled), "accent")
        self.stat_disabled.set_value(sum(1 for s in subs if not s.enabled))
        self.stat_error.set_value(
            sum(1 for s in subs if s.last_status == "error"),
            "danger" if any(s.last_status == "error" for s in subs) else "",
        )
        signature = self._sub_signature(subs)
        if signature == self._signature:
            return
        self._signature = signature
        self._rebuild_list(subs)

    def _clear_list(self) -> None:
        while self.list_layout.count():
            item = self.list_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()

    def _rebuild_list(self, subs: list[Subscription]) -> None:
        self._clear_list()
        if not subs:
            empty = EmptyState(
                "还没有订阅",
                "搜索一部作品，或手动新建一个订阅。",
                [self._make_empty_button("搜索作品", "Secondary", self.search_requested.emit),
                 self._make_empty_button("新建订阅", "Primary", lambda: self._open_wizard())],
            )
            self.list_layout.addWidget(empty)
            return
        for sub in subs:
            self.list_layout.addWidget(self._make_card(sub))

    def _make_empty_button(self, text: str, object_name: str, slot) -> QPushButton:
        button = QPushButton(text)
        button.setObjectName(object_name)
        button.clicked.connect(slot)
        return button

    # ------------------------------------------------------------------ 卡片

    def _make_card(self, sub: Subscription) -> QFrame:
        card = QFrame()
        card.setObjectName("SubCard")
        set_property(card, "enabledState", "true" if sub.enabled else "false")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(16, 13, 14, 12)
        layout.setSpacing(6)

        top = QHBoxLayout()
        top.setSpacing(8)
        name = make_label(sub.name, "CardTitle")
        top.addWidget(name)
        source_badge = StatusBadge(source_label(sub.source_type), "info")
        top.addWidget(source_badge)
        top.addWidget(StatusBadge(media_label(sub.media_type), ""))
        if sub.enabled:
            top.addWidget(StatusBadge("启用中", "success"))
        else:
            top.addWidget(StatusBadge("已停用", ""))
        if sub.last_status == "error":
            error_badge = StatusBadge("上次检查失败", "danger")
            error_badge.setToolTip(sub.last_error)
            top.addWidget(error_badge)
        top.addStretch(1)
        if sub.last_checked_at_ms:
            top.addWidget(
                make_label(
                    f"最近检查 {fmt_relative(sub.last_checked_at_ms)}", "MonoMuted"
                )
            )
        else:
            top.addWidget(make_label("尚未检查", "MonoMuted"))
        layout.addLayout(top)

        if sub.last_error and sub.last_status == "error":
            layout.addWidget(make_label(sub.last_error, "DangerText", wrap=True))

        meta_line = (
            f"{source_label(sub.source_type)} · {sub.source_url}"
            f"　｜　每 {sub.interval_min} 分钟　｜　首次范围：{first_run_label(sub.extra)}"
        )
        meta = make_label(meta_line, "CardMeta", wrap=True)
        meta.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(meta)
        rules_line = rules_summary(sub.rules)
        if sub.tags:
            rules_line += " · 标签 " + " / ".join(sub.tags[:5])
        layout.addWidget(make_label(rules_line, "CardMeta", wrap=True))

        actions = QHBoxLayout()
        actions.setSpacing(6)
        if sub.last_checked_at_ms:
            actions.addWidget(
                make_label(f"上次检查：{fmt_time(sub.last_checked_at_ms)}", "MonoMuted")
            )
        actions.addStretch(1)
        check_button = QPushButton("检查中…" if sub.id in self._checking else "立即检查")
        check_button.setObjectName("Secondary")
        check_button.setIcon(make_icon("refresh", self._t("accent"), 14))
        check_button.setEnabled(sub.id not in self._checking)
        check_button.clicked.connect(lambda _checked=False, s=sub: self._check(s))
        actions.addWidget(check_button)
        preview_button = QPushButton("预览")
        preview_button.setObjectName("Ghost")
        preview_button.setIcon(make_icon("eye", self._t("accent"), 14))
        preview_button.clicked.connect(lambda _checked=False, s=sub: self._preview(s))
        actions.addWidget(preview_button)
        edit_button = QPushButton("编辑")
        edit_button.setObjectName("Ghost")
        edit_button.setIcon(make_icon("edit", self._t("accent"), 14))
        edit_button.clicked.connect(lambda _checked=False, s=sub: self._open_wizard(s))
        actions.addWidget(edit_button)
        toggle_button = QPushButton("停用" if sub.enabled else "启用")
        toggle_button.setObjectName("Ghost")
        toggle_button.clicked.connect(lambda _checked=False, s=sub: self._toggle(s))
        actions.addWidget(toggle_button)
        delete_button = QPushButton("删除")
        delete_button.setObjectName("Danger")
        delete_button.clicked.connect(lambda _checked=False, s=sub: self._delete(s))
        actions.addWidget(delete_button)
        layout.addLayout(actions)
        return card

    # ------------------------------------------------------------------ 操作

    def _open_wizard(self, sub: Subscription | None = None) -> None:
        wizard = SubscriptionWizard(self.runtime, self, subscription=sub)
        if wizard.exec() and wizard.saved_subscription is not None:
            self.refresh()
            saved = wizard.saved_subscription
            self.toast_requested.emit(
                f"已保存订阅「{saved.name}」" + ("" if saved.enabled else "（已停用）"), "success"
            )

    def _preview(self, sub: Subscription) -> None:
        dialog = PreviewDialog(self.runtime, sub.id, self)
        dialog.exec()
        self.refresh()

    def _toggle(self, sub: Subscription) -> None:
        try:
            self.runtime.toggle_subscription(sub.id, not sub.enabled)
        except Exception as exc:
            self.toast_requested.emit(f"操作失败：{exc}", "danger")
            return
        self.toast_requested.emit(
            f"已{'启用' if not sub.enabled else '停用'}订阅「{sub.name}」", "success"
        )
        self.refresh()

    def _delete(self, sub: Subscription) -> None:
        if not confirm_action(
            self,
            "删除订阅",
            f"删除订阅「{sub.name}」？\n已有下载任务与已完成文件不会被删除。",
            "删除订阅",
            destructive=True,
        ):
            return
        try:
            self.runtime.delete_subscription(sub.id)
        except Exception as exc:
            self.toast_requested.emit(f"删除失败：{exc}", "danger")
            return
        self.toast_requested.emit(f"已删除订阅「{sub.name}」", "info")
        self.refresh()

    def _check(self, sub: Subscription) -> None:
        if sub.id in self._checking:
            return
        self._checking.add(sub.id)
        self.toast_requested.emit(f"正在检查「{sub.name}」…", "info")
        self.refresh()

        def on_success(report: CheckReport) -> None:
            self._checking.discard(sub.id)
            if report.status == "ok":
                if report.accepted:
                    message = (
                        f"「{sub.name}」检查完成：新增 {report.accepted} 个任务，"
                        f"抓取 {report.fetched} 条"
                    )
                    tone = "success"
                elif report.skipped_baseline:
                    message = (
                        f"「{sub.name}」首次基线已完成：记录 {report.skipped_baseline} 条已见，"
                        "暂不下载"
                    )
                    tone = "info"
                else:
                    message = (
                        f"「{sub.name}」没有新内容（抓取 {report.fetched}，"
                        f"已见 {report.skipped_duplicate}，规则跳过 {report.skipped_rule}）"
                    )
                    tone = "info"
                self.toast_requested.emit(message, tone)
                if report.accepted:
                    try:
                        self.runtime.start_queue()
                    except Exception as exc:
                        self.toast_requested.emit(
                    f"任务已入队，但内置引擎启动失败：{exc}", "danger"
                        )
                    else:
                        self.open_downloads.emit()
            else:
                self.toast_requested.emit(f"「{sub.name}」检查失败：{report.error}", "danger")
            self.refresh()

        def on_error(message: str) -> None:
            self._checking.discard(sub.id)
            self.toast_requested.emit(f"「{sub.name}」检查失败：{message}", "danger")
            self.refresh()

        run_async(
            self.runtime.check_subscription,
            args=(sub.id,),
            on_success=on_success,
            on_error=on_error,
        )
