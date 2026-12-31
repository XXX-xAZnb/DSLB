"""管理用对话框：合并已入库的多个条目为一个作品；把文件加入另一个已有作品。"""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
)

from .animations import install_fade_in
from .frameless_dialog import FramelessDialog
from .models import format_size


class MergeItemsDialog(FramelessDialog):
    """合并所选条目：第一条保留为宿主条目，可改标题与合并后的分类；标签取并集。"""

    def __init__(self, rows: list[dict], categories: list[dict], parent=None):
        super().__init__(parent)
        self._rows = list(rows)
        self._categories = list(categories)
        self._labels = {c["key"]: c["label"] for c in categories}
        self.setObjectName("mergeDialog")
        self.setWindowTitle("合并所选为一个作品")
        self.resize(640, 440)
        self.setMinimumSize(560, 380)
        self._build_ui()
        install_fade_in(self, 130)

    def _build_ui(self) -> None:
        root = self.body_layout
        root.setContentsMargins(18, 16, 18, 14)
        root.setSpacing(12)

        card = QFrame(self)
        card.setObjectName("card")
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(16, 14, 16, 14)
        card_layout.setSpacing(8)

        row1 = QHBoxLayout()
        row1.setSpacing(10)
        lbl_title = QLabel("合并后标题", card)
        lbl_title.setObjectName("fieldLabel")
        self.title_edit = QLineEdit(card)
        self.title_edit.setText(str(self._rows[0].get("title") or "") if self._rows else "")
        self.title_edit.setPlaceholderText("作品标题")
        row1.addWidget(lbl_title)
        row1.addWidget(self.title_edit, 1)
        card_layout.addLayout(row1)

        row2 = QHBoxLayout()
        row2.setSpacing(10)
        lbl_kind = QLabel("合并后分类", card)
        lbl_kind.setObjectName("fieldLabel")
        self.kind_combo = QComboBox(card)
        for c in self._categories:
            self.kind_combo.addItem(c["label"], c["key"])
        first_kind = str(self._rows[0].get("kind") or "") if self._rows else ""
        idx = self.kind_combo.findData(first_kind)
        if idx >= 0:
            self.kind_combo.setCurrentIndex(idx)
        row2.addWidget(lbl_kind)
        row2.addWidget(self.kind_combo, 1)
        card_layout.addLayout(row2)

        list_label = QLabel("将合并的条目（第一条保留）", card)
        list_label.setObjectName("fieldLabel")
        card_layout.addWidget(list_label)

        self.list_widget = QListWidget(card)
        self.list_widget.setObjectName("importList")
        self.list_widget.setSelectionMode(QListWidget.SelectionMode.NoSelection)
        self.list_widget.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        for i, row in enumerate(self._rows):
            label = self._labels.get(str(row.get("kind")), str(row.get("kind")))
            count = int(row.get("asset_count") or 0)
            mark = "保留" if i == 0 else "并入"
            li = QListWidgetItem(
                f"[{mark}] {row.get('title', '')}    {label} · {count} 个文件 · {format_size(row.get('total_size') or 0)}"
            )
            li.setToolTip(str(row.get("id", "")))
            self.list_widget.addItem(li)
        card_layout.addWidget(self.list_widget, 1)

        root.addWidget(card, 1)

        bottom = QHBoxLayout()
        bottom.addStretch(1)
        btn_cancel = QPushButton("取消", self)
        btn_cancel.clicked.connect(self.reject)
        bottom.addWidget(btn_cancel)
        self.btn_ok = QPushButton("合并为一个作品", self)
        self.btn_ok.setObjectName("primaryButton")
        self.btn_ok.setAutoDefault(False)
        self.btn_ok.setDefault(False)
        self.btn_ok.clicked.connect(self.accept)
        bottom.addWidget(self.btn_ok)
        root.addLayout(bottom)

    def values(self) -> tuple[str, str]:
        title = self.title_edit.text().strip() or "未命名"
        kind = str(self.kind_combo.currentData() or "docs")
        return title, kind


class MoveTargetDialog(FramelessDialog):
    """把当前条目选中的文件移入另一个已有作品。"""

    def __init__(
        self,
        candidates: list[dict],
        categories: list[dict],
        *,
        default_merge_tags: bool = False,
        parent=None,
    ):
        super().__init__(parent)
        self._candidates = [c for c in candidates]
        self._labels = {c["key"]: c["label"] for c in categories}
        self._default_merge_tags = bool(default_merge_tags)
        self.setObjectName("moveDialog")
        self.setWindowTitle("加入其他作品")
        self.resize(640, 480)
        self.setMinimumSize(560, 400)
        self._build_ui()
        self._filter("")
        install_fade_in(self, 130)

    def _build_ui(self) -> None:
        root = self.body_layout
        root.setContentsMargins(18, 16, 18, 14)
        root.setSpacing(10)

        card = QFrame(self)
        card.setObjectName("card")
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(16, 14, 16, 14)
        card_layout.setSpacing(8)

        self.search_box = QLineEdit(card)
        self.search_box.setPlaceholderText("筛选目标作品…")
        self.search_box.setClearButtonEnabled(True)
        self.search_box.textChanged.connect(self._filter)
        card_layout.addWidget(self.search_box)

        self.list_widget = QListWidget(card)
        self.list_widget.setObjectName("importList")
        self.list_widget.setSelectionMode(QListWidget.SelectionMode.SingleSelection)
        self.list_widget.itemSelectionChanged.connect(self._on_selection_changed)
        self.list_widget.itemDoubleClicked.connect(lambda _item: self._on_accept())
        card_layout.addWidget(self.list_widget, 1)

        self.merge_tags_check = QCheckBox("同时把原条目标签合并到目标作品", card)
        card_layout.addWidget(self.merge_tags_check)
        root.addWidget(card, 1)

        bottom = QHBoxLayout()
        bottom.addStretch(1)
        btn_cancel = QPushButton("取消", self)
        btn_cancel.clicked.connect(self.reject)
        bottom.addWidget(btn_cancel)
        self.btn_ok = QPushButton("加入该作品", self)
        self.btn_ok.setObjectName("primaryButton")
        self.btn_ok.setAutoDefault(False)
        self.btn_ok.setDefault(False)
        self.btn_ok.setEnabled(False)
        self.btn_ok.clicked.connect(self._on_accept)
        bottom.addWidget(self.btn_ok)
        root.addLayout(bottom)
        self.merge_tags_check.setChecked(self._default_merge_tags)

    def _filter(self, text: str) -> None:
        q = (text or "").strip().casefold()
        self.list_widget.clear()
        for row in self._candidates:
            title = str(row.get("title") or "")
            label = self._labels.get(str(row.get("kind")), str(row.get("kind")))
            if q and q not in title.casefold() and q not in label.casefold():
                continue
            count = int(row.get("asset_count") or 0)
            li = QListWidgetItem(f"{title}    {label} · {count} 个文件")
            li.setData(Qt.ItemDataRole.UserRole, str(row.get("id") or ""))
            li.setToolTip(
                f"{title}\n{label} · {count} 个文件 · {format_size(row.get('total_size') or 0)}"
            )
            self.list_widget.addItem(li)
        self._on_selection_changed()

    def _on_selection_changed(self) -> None:
        self.btn_ok.setEnabled(self.selected_target_id() != "")

    def selected_target_id(self) -> str:
        item = self.list_widget.currentItem()
        if item is None or not item.isSelected():
            return ""
        return str(item.data(Qt.ItemDataRole.UserRole) or "")

    def merge_tags(self) -> bool:
        return self.merge_tags_check.isChecked()

    def _on_accept(self) -> None:
        if not self.selected_target_id():
            QMessageBox.information(self, "未选择目标作品", "请先在列表中选择一个目标作品。")
            return
        self.accept()
