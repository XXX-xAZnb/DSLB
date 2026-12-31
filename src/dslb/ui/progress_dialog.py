"""模态读条窗口：扫描、导入（及可复用后台任务）期间占用主程序，完成自动关闭。"""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog, QHBoxLayout, QLabel, QProgressBar, QVBoxLayout

from .frameless_dialog import FramelessDialog


class ProgressDialog(FramelessDialog):
    """不可手动关闭的模态进度框（完成后由调用方 finish()）。

    update_progress 接受：
      {"percent": 0..100, "message": "...", "files_done": n, "files_total": N}
    或扫描进度 {"percent", "message", "done", "total"}。
    """

    def __init__(
        self,
        parent=None,
        *,
        title: str = "正在处理",
        eyebrow: str = "// WORKING 处理中",
        heading: str = "正在处理",
        summary: str = "",
        hint: str = "请保持程序开启；完成后窗口会自动关闭。",
    ):
        super().__init__(parent, title=title, minimizable=False, maximizable=False, resizable=False, closable=False)
        self._finished = False
        self.setObjectName("progressDialog")
        self.setModal(True)
        self.setWindowModality(Qt.WindowModality.ApplicationModal)
        self.setFixedWidth(580)

        root = self.body_layout
        root.setContentsMargins(24, 20, 24, 22)
        root.setSpacing(10)

        self._eyebrow = QLabel(eyebrow, self)
        self._eyebrow.setObjectName("eyebrowLabel")
        self._eyebrow.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        root.addWidget(self._eyebrow)

        self._heading = QLabel(heading, self)
        self._heading.setObjectName("progressHeading")
        self._heading.setWordWrap(True)
        root.addWidget(self._heading)

        self._summary = QLabel(summary, self)
        self._summary.setObjectName("progressSummary")
        self._summary.setWordWrap(True)
        root.addWidget(self._summary)

        row = QHBoxLayout()
        row.setContentsMargins(0, 4, 0, 0)
        row.setSpacing(12)
        self.bar = QProgressBar(self)
        self.bar.setObjectName("importProgressBar")
        self.bar.setRange(0, 100)
        self.bar.setValue(0)
        self.bar.setTextVisible(False)
        self.bar.setFixedHeight(14)
        row.addWidget(self.bar, 1)
        self.percent_label = QLabel("0%", self)
        self.percent_label.setObjectName("progressPercent")
        self.percent_label.setMinimumWidth(54)
        self.percent_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        row.addWidget(self.percent_label)
        root.addLayout(row)

        self.status_label = QLabel("准备中…", self)
        self.status_label.setObjectName("progressStatus")
        self.status_label.setWordWrap(True)
        self.status_label.setMinimumHeight(36)
        root.addWidget(self.status_label)

        self.detail_label = QLabel("", self)
        self.detail_label.setObjectName("hintLabel")
        root.addWidget(self.detail_label)

        hint_label = QLabel(hint, self)
        hint_label.setObjectName("hintLabel")
        hint_label.setWordWrap(True)
        root.addWidget(hint_label)

    def update_progress(self, data: dict) -> None:
        if not isinstance(data, dict):
            return
        percent = max(0, min(100, int(data.get("percent") or 0)))
        self.bar.setValue(percent)
        self.percent_label.setText(f"{percent}%")
        message = str(data.get("message") or "")
        if message:
            self.status_label.setText(message)
        total = int(data.get("files_total") or data.get("total") or 0)
        done = int(data.get("files_done") or data.get("done") or 0)
        if total > 0:
            self.detail_label.setText(f"已处理 {done} / {total} 个文件")
        elif data.get("done") and data.get("total"):
            self.detail_label.setText(f"已处理 {data['done']} / {data['total']}")

    def finish(self) -> None:
        """任务完成/失败：允许关闭并隐藏（由调用方接着展示结果或提示）。"""
        self._finished = True
        self.bar.setValue(100)
        self.percent_label.setText("100%")
        self.accept()

    def reject(self) -> None:
        if not self._finished:
            return
        super().reject()

    def closeEvent(self, event) -> None:  # noqa: N802
        if not self._finished:
            event.ignore()
            return
        super().closeEvent(event)
