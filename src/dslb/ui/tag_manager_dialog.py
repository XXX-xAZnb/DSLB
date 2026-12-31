"""0.32.0 标签整理：重命名/合并标签、删除标签、清理未使用标签。

入库后已有库的批量打标签仍由多选「批量编辑…」（BatchEditDialog 的增量标签区）承担；
这里处理标签实体本身：把某个标签改名、把旧名合并到已有标签、删除并从所有条目剥离、
清理没有任何条目使用的空标签。不修改条目文件/标题/作者等其它字段。
"""
from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView, QDialog, QHBoxLayout, QLabel, QLineEdit, QMessageBox, QPushButton,
    QTreeWidget, QTreeWidgetItem, QVBoxLayout,
)

from ..core.tag_presets import normalize_tag
from .animations import install_fade_in
from .frameless_dialog import FramelessDialog


class TagNameDialog(FramelessDialog):
    """轻量文本输入对话框（重命名标签/合并目标），替代系统 QInputDialog。"""

    def __init__(self, parent=None, *, title: str = "重命名标签", initial: str = "", hint: str = ""):
        super().__init__(parent)
        self.setObjectName("tagNameDialog")
        self.setWindowTitle(title)
        self.resize(460, 230)
        self.setMinimumSize(380, 200)
        root = self.body_layout
        root.setContentsMargins(18, 16, 18, 14)
        root.setSpacing(10)
        if hint:
            lbl = QLabel(hint, self)
            lbl.setObjectName("hintLabel")
            lbl.setWordWrap(True)
            root.addWidget(lbl)
        self.name_edit = QLineEdit(self)
        self.name_edit.setPlaceholderText("输入标签名")
        self.name_edit.setText(initial)
        self.name_edit.returnPressed.connect(self._on_ok)
        root.addWidget(self.name_edit)
        root.addStretch(1)
        bottom = QHBoxLayout()
        self.btn_cancel = QPushButton("取消", self)
        self.btn_cancel.setAutoDefault(False)
        self.btn_cancel.clicked.connect(self.reject)
        bottom.addWidget(self.btn_cancel)
        bottom.addStretch(1)
        self.btn_ok = QPushButton("确定", self)
        self.btn_ok.setObjectName("primaryButton")
        self.btn_ok.setAutoDefault(False)
        self.btn_ok.clicked.connect(self._on_ok)
        bottom.addWidget(self.btn_ok)
        root.addLayout(bottom)
        self.name_edit.selectAll()
        self.name_edit.setFocus()
        install_fade_in(self, 120)

    def _on_ok(self) -> None:
        if normalize_tag(self.name_edit.text()):
            self.accept()

    def value(self) -> str:
        return normalize_tag(self.name_edit.text())


class TagManagerDialog(FramelessDialog):
    changed = Signal()

    def __init__(self, catalog, parent=None):
        super().__init__(parent)
        self.catalog = catalog
        self._all_tag_rows: list[dict] = []
        self._rows_by_name: dict[str, QTreeWidgetItem] = {}
        self.setObjectName("tagManagerDialog")
        self.setWindowTitle("标签整理")
        self.resize(620, 600)
        self.setMinimumSize(520, 440)
        self._build_ui()
        self.reload()
        install_fade_in(self, 130)

    def _build_ui(self) -> None:
        root = self.body_layout
        root.setContentsMargins(18, 16, 18, 14)
        root.setSpacing(10)
        self.search_edit = QLineEdit(self)
        self.search_edit.setObjectName("tagManagerSearch")
        self.search_edit.setPlaceholderText("搜索标签…")
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.textChanged.connect(self._apply_search)
        root.addWidget(self.search_edit)

        self.tree = QTreeWidget(self)
        self.tree.setObjectName("tagManagerList")
        self.tree.setColumnCount(2)
        self.tree.setHeaderLabels(["标签", "条目数"])
        self.tree.setRootIsDecorated(False)
        self.tree.setIndentation(0)
        self.tree.setUniformRowHeights(True)
        self.tree.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.tree.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.tree.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        header = self.tree.header()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(0, header.ResizeMode.Stretch)
        header.setSectionResizeMode(1, header.ResizeMode.Fixed)
        self.tree.setColumnWidth(1, 90)
        self.tree.itemSelectionChanged.connect(self._update_buttons)
        self.tree.itemDoubleClicked.connect(lambda *_: self._rename_selected())
        root.addWidget(self.tree, 1)

        self.summary_label = QLabel("", self)
        self.summary_label.setObjectName("hintLabel")
        root.addWidget(self.summary_label)
        self.status_label = QLabel("", self)
        self.status_label.setObjectName("hintLabel")
        self.status_label.setWordWrap(True)
        root.addWidget(self.status_label)

        bottom = QHBoxLayout()
        bottom.setSpacing(8)
        self.btn_cleanup = QPushButton("清理未使用", self)
        self.btn_cleanup.setAutoDefault(False)
        self.btn_cleanup.clicked.connect(self._cleanup_unused)
        bottom.addWidget(self.btn_cleanup)
        self.btn_delete = QPushButton("删除标签…", self)
        self.btn_delete.setAutoDefault(False)
        self.btn_delete.setToolTip("从所有条目移除该标签并删除标签")
        self.btn_delete.clicked.connect(self._delete_selected)
        bottom.addWidget(self.btn_delete)
        self.btn_rename = QPushButton("重命名 / 合并…", self)
        self.btn_rename.setAutoDefault(False)
        self.btn_rename.setToolTip("改成新名字；若新名字已是现有标签则合并关联条目（双击行也可）")
        self.btn_rename.clicked.connect(self._rename_selected)
        bottom.addWidget(self.btn_rename)
        bottom.addStretch(1)
        self.btn_close = QPushButton("关闭", self)
        self.btn_close.setObjectName("primaryButton")
        self.btn_close.setAutoDefault(False)
        self.btn_close.clicked.connect(self.accept)
        bottom.addWidget(self.btn_close)
        root.addLayout(bottom)

    # ------------------------------------------------------------------ data
    def reload(self, preserve: str | None = None) -> None:
        selected = preserve if preserve is not None else self._selected_tag()
        self._all_tag_rows = list(self.catalog.all_tags())
        self.tree.blockSignals(True)
        try:
            self.tree.clear()
            self._rows_by_name = {}
            for tag in self._all_tag_rows:
                name = str(tag.get("name") or "")
                uses = int(tag.get("uses") or 0)
                item = QTreeWidgetItem([name, str(uses)])
                item.setData(0, Qt.ItemDataRole.UserRole, name)
                item.setTextAlignment(1, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                item.setToolTip(0, f"标签「{name}」· {uses} 个条目使用" + ("（未使用）" if uses == 0 else ""))
                item.setToolTip(1, f"{uses} 个条目")
                self.tree.addTopLevelItem(item)
                self._rows_by_name[name.casefold()] = item
            self._apply_search()
            if selected and selected.casefold() in self._rows_by_name:
                row = self._rows_by_name[selected.casefold()]
                if not row.isHidden():
                    self.tree.setCurrentItem(row)
                    self.tree.scrollToItem(row)
        finally:
            self.tree.blockSignals(False)
        used = sum(1 for t in self._all_tag_rows if int(t.get("uses") or 0) > 0)
        unused = len(self._all_tag_rows) - used
        self.summary_label.setText(
            f"共 {len(self._all_tag_rows)} 个标签 · 使用中 {used} 个 · 未使用 {unused} 个"
        )
        self._update_buttons()

    def _apply_search(self, *_args) -> None:
        q = self.search_edit.text().strip().casefold()
        for name, item in self._rows_by_name.items():
            tag = item.text(0).casefold()
            item.setHidden(bool(q) and q not in tag)

    def _selected_tag(self) -> str:
        item = self.tree.currentItem()
        if item is None or item.isHidden() or item not in self._rows_by_name.values():
            return ""
        return str(item.data(0, Qt.ItemDataRole.UserRole) or "")

    def select_tag(self, name: str) -> bool:
        row = self._rows_by_name.get(str(name).casefold())
        if row is None or row.isHidden():
            return False
        self.tree.setCurrentItem(row)
        self.tree.scrollToItem(row)
        return True

    def _update_buttons(self) -> None:
        if not hasattr(self, "btn_rename"):
            return
        selected = self._selected_tag()
        self.btn_rename.setEnabled(bool(selected))
        self.btn_delete.setEnabled(bool(selected))
        unused = sum(1 for t in self._all_tag_rows if int(t.get("uses") or 0) == 0)
        self.btn_cleanup.setEnabled(unused > 0)
        self.btn_cleanup.setText(f"清理未使用 ({unused})" if unused else "清理未使用")

    # --------------------------------------------------------------- actions
    def _rename_selected(self) -> None:
        old = self._selected_tag()
        if not old:
            return
        dialog = TagNameDialog(
            self,
            title="重命名 / 合并标签",
            initial=old,
            hint=f"「{old}」的新名字（已存在时将合并）",
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        new = dialog.value()
        if not new:
            return
        try:
            result = self.catalog.rename_tag(old, new)
        except Exception as exc:
            QMessageBox.warning(self, "重命名标签失败", f"无法修改标签：\n{exc}")
            return
        to_name = str(result.get("to") or new)
        affected = int(result.get("affected") or 0)
        if result.get("merged"):
            self.status_label.setText(
                f"已将「{result.get('from', old)}」合并到「{to_name}」，影响 {affected} 个条目。"
            )
        else:
            self.status_label.setText(f"已将「{result.get('from', old)}」重命名为「{to_name}」，影响 {affected} 个条目。")
        self.reload(to_name)
        self.changed.emit()

    def _delete_selected(self) -> None:
        name = self._selected_tag()
        if not name:
            return
        uses = 0
        for tag in self._all_tag_rows:
            if str(tag.get("name") or "").casefold() == name.casefold():
                uses = int(tag.get("uses") or 0)
                break
        answer = QMessageBox.question(
            self,
            "删除标签",
            f"确定删除标签「{name}」吗？\n\n"
            f"将从 {uses} 个条目中移除该标签并删除标签记录；条目本身、文件、收藏与进度不受影响。",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            affected = self.catalog.delete_tag(name)
        except Exception as exc:
            QMessageBox.warning(self, "删除标签失败", f"无法删除标签：\n{exc}")
            return
        self.status_label.setText(f"已删除标签「{name}」，从 {affected} 个条目移除关联。")
        self.reload("")
        self.changed.emit()

    def _cleanup_unused(self) -> None:
        unused = [str(t.get("name") or "") for t in self._all_tag_rows if int(t.get("uses") or 0) == 0]
        if not unused:
            return
        answer = QMessageBox.question(
            self,
            "清理未使用标签",
            f"将删除 {len(unused)} 个没有任何条目使用的标签记录：\n" + "、".join(unused[:12])
            + ("…" if len(unused) > 12 else "")
            + "\n\n不会影响任何条目或文件。",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            removed = self.catalog.remove_unused_tags()
        except Exception as exc:
            QMessageBox.warning(self, "清理标签失败", f"无法清理未使用标签：\n{exc}")
            return
        self.status_label.setText(f"已清理 {removed} 个未使用标签。")
        self.reload("")
        self.changed.emit()
