"""订阅预览（dry-run）对话框：显示规则命中候选与跳过原因，不写库。"""
from __future__ import annotations

from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QVBoxLayout,
)

from ...core.models import CheckReport
from ..format import (
    first_run_label,
    fmt_relative,
    fmt_size,
    format_reasons,
    format_report_line,
)
from ..runtime import Runtime
from ..widgets import NoticeBar, make_label
from ..workers import run_async


class PreviewDialog(QDialog):
    def __init__(self, runtime: Runtime, subscription_id: str, parent=None):
        super().__init__(parent)
        self.runtime = runtime
        self.subscription_id = subscription_id
        sub = runtime.get_subscription(subscription_id)
        self.setWindowTitle("订阅预览 · " + (sub.name if sub else subscription_id))
        self.setModal(True)
        self.resize(760, 600)
        self.setMinimumSize(640, 500)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 20, 22, 18)
        layout.setSpacing(10)
        layout.addWidget(make_label("预览", "Eyebrow"))
        title = make_label("预览订阅", "PageTitle")
        layout.addWidget(title)
        subtitle_text = "不保存、不写入抓取记录、不创建任务、不改动订阅状态。"
        if sub is not None:
            subtitle_text = f"{sub.name} · {sub.source_type} · 首次范围：{first_run_label(sub.extra)}。{subtitle_text}"
        layout.addWidget(make_label(subtitle_text, "PageSubtitle", wrap=True))
        self.status_bar = NoticeBar("正在抓取并评估候选…", "info")
        layout.addWidget(self.status_bar)
        self.summary = make_label("", "CardMeta", wrap=True)
        layout.addWidget(self.summary)
        self.reasons_label = make_label("", "CardMeta", wrap=True)
        layout.addWidget(self.reasons_label)
        self.items = QListWidget()
        self.items.setAlternatingRowColors(False)
        self.items.setWordWrap(True)
        layout.addWidget(self.items, 1)
        footer = QHBoxLayout()
        footer.addStretch(1)
        close = QPushButton("关闭")
        close.setObjectName("Secondary")
        close.clicked.connect(self.accept)
        footer.addWidget(close)
        layout.addLayout(footer)
        self._load()

    def _load(self) -> None:
        run_async(
            self.runtime.preview_subscription,
            args=(self.subscription_id,),
            on_success=self._on_report,
            on_error=self._on_error,
        )

    def _on_error(self, message: str) -> None:
        self.status_bar.set_state(f"预览失败：{message}", "danger")
        self.summary.setText("")
        self.reasons_label.setText("")

    def _on_report(self, report: CheckReport) -> None:
        if report.status != "ok":
            self.status_bar.set_state(report.error or "预览失败", "danger")
            self.summary.setText(format_report_line(report))
            return
        if report.accepted:
            self.status_bar.set_state(
                f"规则命中 {report.accepted} 条候选（正式检查时会按订阅当前状态与首次范围处理）",
                "info",
            )
        else:
            self.status_bar.set_state("当前没有新的规则命中候选", "info")
        self.summary.setText(format_report_line(report))
        reasons = format_reasons(report.reasons)
        self.reasons_label.setText("跳过原因：" + reasons if reasons else "")
        self.items.clear()
        for item in report.preview_items:
            meta: list[str] = []
            if item.get("size_bytes") is not None:
                meta.append(fmt_size(item.get("size_bytes")))
            if item.get("quality"):
                meta.append(str(item.get("quality")))
            if item.get("episode") is not None:
                try:
                    meta.append(f"第{float(item['episode']):g}话")
                except (TypeError, ValueError):
                    pass
            if item.get("author"):
                meta.append(str(item.get("author")))
            title = str(item.get("title") or "")
            source_url = str(item.get("source_url") or "")
            text = title + ("\n" + " · ".join(meta) if meta else "") + ("\n" + source_url if source_url else "")
            row = QListWidgetItem(text)
            row.setToolTip(source_url)
            self.items.addItem(row)
        if not report.preview_items:
            self.items.addItem(QListWidgetItem("（无预览候选）"))
        _ = (Qt, QLabel)
