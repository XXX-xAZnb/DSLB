"""回收站对话框：查看 .vault/trash 条目、恢复或清空；0.43.0 起显示保留策略与到期时间。"""
from __future__ import annotations

import time

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QMessageBox, QPushButton,
    QVBoxLayout, QWidget,
)

from ..core.kinds import KINDS
from .animations import install_fade_in
from .frameless_dialog import FramelessDialog
from .models import format_size

ROLE_TRASH_ID = Qt.ItemDataRole.UserRole + 61


class TrashDialog(FramelessDialog):
    changed = Signal()

    def __init__(self, manager, parent=None):
        super().__init__(parent)
        self.manager = manager
        self.retention_days = 0
        self.max_size_bytes = 0
        self.setObjectName("trashDialog")
        self.setWindowTitle("回收站")
        self.resize(680, 520)
        self.setMinimumSize(560, 400)
        self._build_ui()
        self.reload()
        install_fade_in(self, 130)

    def _build_ui(self) -> None:
        root = self.body_layout
        root.setContentsMargins(18, 14, 18, 12)
        root.setSpacing(10)
        self.intro_label = QLabel(
            "删除的条目保存在库内，可恢复；清空后永久删除。",
            self,
        )
        self.intro_label.setObjectName("hintLabel")
        self.intro_label.setWordWrap(True)
        root.addWidget(self.intro_label)
        self.policy_label = QLabel("", self)
        self.policy_label.setObjectName("hintLabel")
        self.policy_label.setWordWrap(True)
        root.addWidget(self.policy_label)
        self.list = QListWidget(self)
        self.list.setObjectName("trashList")
        self.list.setSelectionMode(QListWidget.SelectionMode.ExtendedSelection)
        self.list.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.list.itemSelectionChanged.connect(self._update_buttons)
        root.addWidget(self.list, 1)
        self.empty_label = QLabel("回收站是空的", self)
        self.empty_label.setObjectName("hintLabel")
        self.empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        root.addWidget(self.empty_label)
        bottom = QHBoxLayout()
        self.summary = QLabel("0 个条目", self)
        self.summary.setObjectName("hintLabel")
        bottom.addWidget(self.summary)
        bottom.addStretch(1)
        self.btn_close = QPushButton("关闭", self)
        self.btn_close.setAutoDefault(False)
        self.btn_close.clicked.connect(self.accept)
        bottom.addWidget(self.btn_close)
        self.btn_empty = QPushButton("清空回收站…", self)
        self.btn_empty.setAutoDefault(False)
        self.btn_empty.clicked.connect(self._empty_all)
        bottom.addWidget(self.btn_empty)
        self.btn_restore = QPushButton("恢复所选", self)
        self.btn_restore.setObjectName("primaryButton")
        self.btn_restore.setAutoDefault(False)
        self.btn_restore.clicked.connect(self._restore_selected)
        bottom.addWidget(self.btn_restore)
        root.addLayout(bottom)

    def set_retention_policy(self, retention_days: int = 0, max_size_bytes: int = 0) -> None:
        """由宿主传入当前配置的回收站保留策略；刷新策略说明与每行到期时间。"""
        try:
            self.retention_days = max(0, int(retention_days))
        except (TypeError, ValueError):
            self.retention_days = 0
        try:
            self.max_size_bytes = max(0, int(max_size_bytes))
        except (TypeError, ValueError):
            self.max_size_bytes = 0
        self.policy_label.setText(self._policy_text())
        if hasattr(self, "list"):
            self.reload()

    def _policy_text(self) -> str:
        days = int(self.retention_days or 0)
        max_mb = int(self.max_size_bytes or 0) // (1024 * 1024)
        parts: list[str] = []
        if days > 0:
            parts.append(f"保留 {days} 天，到期自动永久删除")
        else:
            parts.append("未启用按天自动清理")
        if max_mb > 0:
            parts.append(f"容量上限 {max_mb} MB，超出时先清理最早条目")
        else:
            parts.append("容量不限")
        return "回收站策略：" + "；".join(parts) + "（在 设置 → 库与存储 调整）"

    def _expiry_text(self, trashed_at_ms: int) -> str:
        days = int(self.retention_days or 0)
        if days <= 0 or trashed_at_ms <= 0:
            return ""
        day_ms = 24 * 60 * 60 * 1000
        expiry_ms = trashed_at_ms + days * day_ms
        remaining_ms = expiry_ms - int(time.time() * 1000)
        if remaining_ms <= 0:
            return "已到期"
        remaining_days = (remaining_ms + day_ms - 1) // day_ms
        date_text = time.strftime("%Y-%m-%d", time.localtime(expiry_ms / 1000))
        return f"{date_text} 到期（剩 {remaining_days} 天）"

    def reload(self) -> None:
        self.policy_label.setText(self._policy_text())
        self.list.clear()
        entries = []
        try:
            entries = self.manager.list_trash()
        except Exception:
            entries = []
        for e in entries:
            when = ""
            try:
                when = time.strftime("%Y-%m-%d %H:%M", time.localtime(int(e.get("trashed_at") or 0) / 1000))
            except Exception:
                when = ""
            label = KINDS.get(str(e.get("kind")), str(e.get("kind")))
            text = (
                f"{e.get('title', '未命名')}    [{label}] · {int(e.get('asset_count') or 0)} 个文件 · "
                f"{format_size(int(e.get('size') or 0))} · 删除于 {when}"
            )
            expiry = self._expiry_text(int(e.get("trashed_at") or 0))
            if expiry:
                text += f" · {expiry}"
            item = QListWidgetItem(text)
            item.setData(ROLE_TRASH_ID, str(e.get("trash_id") or ""))
            item.setToolTip(f"回收站 id：{e.get('trash_id', '')}")
            self.list.addItem(item)
        self.summary.setText(f"{len(entries)} 个条目")
        self.empty_label.setVisible(not entries)
        self.list.setVisible(bool(entries))
        self._update_buttons()

    def _selected_trash_ids(self) -> list[str]:
        out = []
        for item in self.list.selectedItems():
            tid = str(item.data(ROLE_TRASH_ID) or "")
            if tid:
                out.append(tid)
        return out

    def _update_buttons(self, *_args) -> None:
        has = bool(self.list.selectedItems())
        self.btn_restore.setEnabled(has)
        self.btn_empty.setEnabled(self.list.count() > 0)

    def _restore_selected(self) -> None:
        ids = self._selected_trash_ids()
        if not ids:
            return
        errors: list[str] = []
        restored = 0
        for tid in ids:
            try:
                self.manager.restore_trash(tid)
                restored += 1
            except Exception as exc:
                errors.append(f"• {tid}：{exc}")
        self.reload()
        self.changed.emit()
        if restored:
            self.parent().statusBar().showMessage(f"已从回收站恢复 {restored} 个条目", 8000) if self.parent() is not None and hasattr(self.parent(), "statusBar") else None
        if errors:
            QMessageBox.warning(self, "部分条目未恢复", "以下条目恢复失败：\n\n" + "\n".join(errors[:8]))

    def _empty_all(self) -> None:
        if self.list.count() <= 0:
            return
        answer = QMessageBox.question(
            self,
            "清空回收站",
            f"确定永久清空回收站中的 {self.list.count()} 个条目吗？\n\n"
            "将删除库内副本（.vault/trash 与手动封面副本）；原始来源文件从未在库内副本之外被修改。此操作不可恢复。",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        removed = self.manager.empty_trash()
        self.reload()
        self.changed.emit()
        if self.parent() is not None and hasattr(self.parent(), "statusBar"):
            self.parent().statusBar().showMessage(f"已清空回收站（{removed} 个条目）", 8000)
