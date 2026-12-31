"""删除下载任务时的文件清理选项对话框（0.58.0）。

默认只删除任务记录；用户可勾选同时删除暂存文件、同时删除库中文件（移入回收站）。
"""
from __future__ import annotations

from PySide6.QtWidgets import QCheckBox, QDialog, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from dslb_downloader.ui.format import fmt_size
from dslb_downloader.ui.theme import tokens


def _dialog_qss(theme: str) -> str:
    t = tokens("dark" if str(theme) == "dark" else "light")
    return f"""
QDialog {{ background: {t['card']}; }}
QLabel#PageTitle {{ color: {t['ink']}; font-size: 20px; font-weight: 700; background: transparent; }}
QLabel#CardMeta {{ color: {t['ink_2']}; font-size: 13px; background: transparent; }}
QLabel#Hint {{ color: {t['muted']}; font-size: 12px; background: transparent; }}
QCheckBox {{ color: {t['ink']}; font-size: 13px; spacing: 8px; background: transparent; }}
QCheckBox::indicator {{ width: 16px; height: 16px; border-radius: 4px;
    border: 1px solid {t['hair']}; background: {t['input_bg']}; }}
QCheckBox::indicator:hover {{ border-color: {t['accent']}; }}
QCheckBox::indicator:checked {{ background: {t['accent']}; border-color: {t['accent']}; }}
QPushButton {{ border-radius: 9px; padding: 7px 18px; font-size: 13px; }}
QPushButton#Secondary {{ background: {t['panel_soft']}; color: {t['ink_2']}; border: none; }}
QPushButton#Secondary:hover {{ background: {t['hover_bg']}; }}
QPushButton#Danger {{ background: {t['danger']}; color: #FFFFFF; border: none; font-weight: 600; }}
QPushButton#Danger:hover {{ background: {t['danger_hover']}; }}
"""


class DeleteTaskDialog(QDialog):
    def __init__(
        self,
        title: str,
        *,
        staging_available: bool = False,
        staging_size: int = 0,
        library_available: bool = False,
        library_count: int = 0,
        theme: str = "light",
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self._staging_available = bool(staging_available)
        self._library_available = bool(library_available)
        self.setWindowTitle("删除任务")
        self.setModal(True)
        self.setMinimumWidth(400)
        self.setMaximumWidth(480)
        self.setStyleSheet(_dialog_qss(theme))

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 18)
        root.setSpacing(10)

        heading = QLabel("删除任务", self)
        heading.setObjectName("PageTitle")
        root.addWidget(heading)
        name_label = QLabel(str(title or "未命名任务"), self)
        name_label.setObjectName("CardMeta")
        name_label.setWordWrap(True)
        root.addWidget(name_label)

        self.staging_check = QCheckBox(self)
        if int(staging_size or 0) > 0:
            self.staging_check.setText(f"同时删除暂存文件（{fmt_size(int(staging_size))}，不可恢复）")
        else:
            self.staging_check.setText("同时删除暂存文件（不可恢复）")
        self.staging_check.setToolTip("从下载暂存目录永久删除该任务的产物文件")
        self.staging_check.setVisible(self._staging_available)
        root.addWidget(self.staging_check)

        self.library_check = QCheckBox(self)
        count_text = f"{int(library_count)} 项，" if int(library_count or 0) > 0 else ""
        self.library_check.setText(f"同时删除库中文件（{count_text}移入回收站，可恢复）")
        self.library_check.setToolTip("把该任务新入库的条目从资料库移入回收站；可在回收站恢复")
        self.library_check.setVisible(self._library_available)
        root.addWidget(self.library_check)

        hint = QLabel(
            "不勾选则只删除任务记录。"
            if (self._staging_available or self._library_available)
            else "只删除任务记录，暂存文件和库中文件不受影响。",
            self,
        )
        hint.setObjectName("Hint")
        hint.setWordWrap(True)
        root.addWidget(hint)
        root.addSpacing(4)

        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        buttons.addStretch(1)
        cancel = QPushButton("取消", self)
        cancel.setObjectName("Secondary")
        cancel.setAutoDefault(False)
        cancel.clicked.connect(self.reject)
        buttons.addWidget(cancel)
        self.delete_button = QPushButton("删除", self)
        self.delete_button.setObjectName("Danger")
        self.delete_button.setAutoDefault(False)
        self.delete_button.clicked.connect(self.accept)
        buttons.addWidget(self.delete_button)
        root.addLayout(buttons)

    def selection(self) -> tuple[bool, bool]:
        """返回 (删除暂存文件, 删除库中文件)；不可用项始终为 False。"""
        return (
            bool(self._staging_available and self.staging_check.isChecked()),
            bool(self._library_available and self.library_check.isChecked()),
        )


__all__ = ["DeleteTaskDialog"]
