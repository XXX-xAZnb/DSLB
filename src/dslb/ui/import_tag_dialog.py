"""导入确认阶段的集中分类/打标签：为多个待导入草稿批量设置分类与添加/替换/移除标签。

只改本次导入草稿的 kind/tags，不写库、不复制/移动原件；最终仍在 ImportDialog 点「导入」后由导入服务入库。
复用 TagEditorWidget 的自动补全/自定义 chips，并隐藏分类预设面板以免混淆多分类草稿。
"""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QFrame, QHBoxLayout, QLabel, QLineEdit, QListWidget,
    QListWidgetItem, QPushButton, QVBoxLayout, QWidget,
)

from ..core.tag_presets import apply_batch_tags, normalize_tag_list
from ..core.kinds import KINDS
from .animations import install_fade_in
from .frameless_dialog import FramelessDialog
from .tag_editor import TagEditorWidget

MODES: tuple[tuple[str, str, str], ...] = (
    ("add", "添加标签", "保留各自原有标签，已含的不重复"),
    ("replace", "替换为所选标签", "覆盖所选条目原有标签"),
    ("remove", "移除所选标签", "保留其它标签"),
)


def apply_import_tag_plan(drafts: list, plan: dict) -> int:
    """把批量分类/标签计划应用到草稿列表，返回实际改变的草稿数（不修改未勾选/无变化的草稿）。"""
    mode = str(plan.get("mode") or "add")
    tags = normalize_tag_list(plan.get("tags") or [])
    category = str(plan.get("category") or "").strip()
    tags_ok = mode in ("add", "replace", "remove") and bool(tags)
    if not tags_ok and not category:
        return 0
    raw_indices = plan.get("indices")
    indices = list(range(len(drafts))) if raw_indices is None else list(raw_indices)
    changed = 0
    seen: set[int] = set()
    for raw in indices:
        try:
            idx = int(raw)
        except (TypeError, ValueError):
            continue
        if idx in seen or not (0 <= idx < len(drafts)):
            continue
        seen.add(idx)
        draft = drafts[idx]
        before = normalize_tag_list(getattr(draft, "tags", []) or [])
        after = before
        if tags_ok:
            if mode == "add":
                after = apply_batch_tags(before, tags, [])
            elif mode == "replace":
                after = normalize_tag_list(tags)
            else:
                after = apply_batch_tags(before, [], tags)
        did_change = False
        if tags_ok and [t.casefold() for t in before] != [t.casefold() for t in after]:
            draft.tags = after
            did_change = True
        if category and str(getattr(draft, "kind", "") or "") != category:
            draft.kind = category
            did_change = True
        if did_change:
            changed += 1
    return changed


class ImportTagBatchDialog(FramelessDialog):
    """导入草稿集中打标签对话框（非写库；返回计划由 ImportDialog 应用）。"""

    def __init__(self, drafts: list, known_tags: list[str] | None = None, parent=None):
        super().__init__(parent)
        self.drafts = list(drafts)
        self._category_labels = dict(KINDS)
        self._known_tags = list(dict.fromkeys(str(t) for t in (known_tags or []) if str(t)))
        self._items: list[QListWidgetItem] = []
        self._plan: dict = {"indices": [], "mode": "add", "tags": []}
        self._categories: list[dict] = []
        self._affected = 0
        self.setObjectName("importTagBatchDialog")
        self.setWindowTitle(f"批量分类 / 标签 · {len(self.drafts)} 个待导入条目")
        self.resize(700, 680)
        self.setMinimumSize(600, 540)
        self._build_ui()
        self._populate()
        install_fade_in(self, 130)

    def _build_ui(self) -> None:
        root = self.body_layout
        root.setContentsMargins(18, 14, 18, 12)
        root.setSpacing(10)
        # ---- 选择条目
        scope_card = QFrame(self)
        scope_card.setObjectName("card")
        sl = QVBoxLayout(scope_card)
        sl.setContentsMargins(14, 12, 14, 12)
        sl.setSpacing(6)
        head = QHBoxLayout()
        head.setSpacing(8)
        title = QLabel("选择要应用分类/标签的条目", scope_card)
        title.setObjectName("fieldLabel")
        head.addWidget(title)
        head.addStretch(1)
        self.scope_label = QLabel("", scope_card)
        self.scope_label.setObjectName("hintLabel")
        head.addWidget(self.scope_label)
        sl.addLayout(head)
        filter_row = QHBoxLayout()
        filter_row.setSpacing(6)
        self.filter_edit = QLineEdit(scope_card)
        self.filter_edit.setObjectName("importTagSearch")
        self.filter_edit.setPlaceholderText("筛选条目…")
        self.filter_edit.setClearButtonEnabled(True)
        self.filter_edit.textChanged.connect(self._apply_filter)
        filter_row.addWidget(self.filter_edit, 1)
        self.btn_check_all = QPushButton("全选", scope_card)
        self.btn_check_all.setAutoDefault(False)
        self.btn_check_all.clicked.connect(lambda: self._set_all_checked(True))
        filter_row.addWidget(self.btn_check_all)
        self.btn_uncheck_all = QPushButton("全不选", scope_card)
        self.btn_uncheck_all.setAutoDefault(False)
        self.btn_uncheck_all.clicked.connect(lambda: self._set_all_checked(False))
        filter_row.addWidget(self.btn_uncheck_all)
        sl.addLayout(filter_row)

        self.list_widget = QListWidget(scope_card)
        self.list_widget.setObjectName("importTagItems")
        self.list_widget.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.list_widget.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.list_widget.setUniformItemSizes(False)
        self.list_widget.setFixedHeight(220)
        self.list_widget.itemChanged.connect(self._on_item_changed)
        self.list_widget.itemDoubleClicked.connect(self._toggle_item_checked)
        sl.addWidget(self.list_widget)
        root.addWidget(scope_card)

        # ---- 操作与标签
        tag_card = QFrame(self)
        tag_card.setObjectName("card")
        tl = QVBoxLayout(tag_card)
        tl.setContentsMargins(14, 12, 14, 12)
        tl.setSpacing(6)
        category_row = QHBoxLayout()
        category_row.setSpacing(8)
        category_label = QLabel("内容分类", tag_card)
        category_label.setObjectName("fieldLabel")
        category_row.addWidget(category_label)
        self.category_combo = QComboBox(tag_card)
        self.category_combo.setObjectName("bulkCategoryCombo")
        self.category_combo.addItem("不改变分类", None)
        self.category_combo.setToolTip("多选文件后可统一设为同一个内容分类；不改时仅处理标签")
        self.category_combo.currentIndexChanged.connect(self._update_preview)
        category_row.addWidget(self.category_combo, 1)
        tl.addLayout(category_row)
        mode_row = QHBoxLayout()
        mode_row.setSpacing(8)
        mode_label = QLabel("标签操作方式", tag_card)
        mode_label.setObjectName("fieldLabel")
        mode_row.addWidget(mode_label)
        self.mode_combo = QComboBox(tag_card)
        self.mode_combo.setObjectName("bulkTagMode")
        for key, label, tip in MODES:
            self.mode_combo.addItem(label, key)
            self.mode_combo.setItemData(self.mode_combo.count() - 1, tip, Qt.ItemDataRole.ToolTipRole)
        self.mode_combo.currentIndexChanged.connect(self._update_preview)
        mode_row.addWidget(self.mode_combo, 1)
        tl.addLayout(mode_row)
        self.tag_editor = TagEditorWidget(self._known_tags, tag_card)
        self.tag_editor.tag_scroll.hide()  # 多个分类草稿：只保留输入/补全/自定义 chips
        self.tag_editor.custom_edit.setPlaceholderText("输入标签，回车或逗号添加")
        self.tag_editor.changed.connect(self._update_preview)
        self.tag_input = self.tag_editor.custom_edit
        tl.addWidget(self.tag_editor)
        root.addWidget(tag_card)

        preview_card = QFrame(self)
        preview_card.setObjectName("card")
        pl = QVBoxLayout(preview_card)
        pl.setContentsMargins(14, 12, 14, 12)
        pl.setSpacing(6)
        ptitle = QLabel("预览", preview_card)
        ptitle.setObjectName("fieldLabel")
        pl.addWidget(ptitle)
        self.preview_label = QLabel(preview_card)
        self.preview_label.setObjectName("importTagPreview")
        self.preview_label.setWordWrap(True)
        pl.addWidget(self.preview_label)
        root.addWidget(preview_card)
        root.addStretch(1)

        bottom = QHBoxLayout()
        self.btn_cancel = QPushButton("取消", self)
        self.btn_cancel.setAutoDefault(False)
        self.btn_cancel.clicked.connect(self.reject)
        bottom.addWidget(self.btn_cancel)
        bottom.addStretch(1)
        self.btn_apply = QPushButton("应用标签", self)
        self.btn_apply.setObjectName("primaryButton")
        self.btn_apply.setAutoDefault(False)
        self.btn_apply.clicked.connect(self._on_apply)
        bottom.addWidget(self.btn_apply)
        root.addLayout(bottom)

    # ------------------------------------------------------------------ items
    @staticmethod
    def _draft_text(draft, labels: dict[str, str] | None = None) -> str:
        kind = str(getattr(draft, "kind", "") or "")
        title = str(getattr(draft, "title", "") or "未命名")
        tags = normalize_tag_list(getattr(draft, "tags", []) or [])
        tag_text = "标签：" + "、".join(tags) if tags else "无标签"
        files = len(getattr(draft, "files", []) or [])
        label = (labels or KINDS).get(kind, kind)
        return f"{title}  ·  {label}  ·  {files} 个文件  ·  {tag_text}"

    def set_categories(self, categories: list[dict]) -> None:
        """由 ImportDialog 注入数据库中的启用分类（含自定义）；独立实例仍回退内置 KINDS。"""
        self._categories = list(categories or [])
        self._category_labels = {
            str(c.get("key") or ""): str(c.get("label") or c.get("key") or "")
            for c in self._categories if str(c.get("key") or "")
        }
        current = self.category_combo.currentData()
        self.category_combo.blockSignals(True)
        try:
            self.category_combo.clear()
            self.category_combo.addItem("不改变分类", None)
            for cat in self._categories:
                self.category_combo.addItem(str(cat.get("label") or cat.get("key") or ""), str(cat.get("key") or ""))
            idx = self.category_combo.findData(current) if current else 0
            self.category_combo.setCurrentIndex(idx if idx >= 0 else 0)
        finally:
            self.category_combo.blockSignals(False)
        if self._items:
            for item, draft in zip(self._items, self.drafts):
                item.setText(self._draft_text(draft, self._category_labels))
        self._update_preview()

    def set_checked_indices(self, indices: list[int]) -> None:
        """按主导入列表的多选行预勾选（仍可在本窗口继续全选/全不选）。"""
        wanted = {int(i) for i in indices if isinstance(i, int) and 0 <= int(i) < len(self.drafts)}
        if not wanted:
            return
        self.list_widget.blockSignals(True)
        try:
            for idx, item in enumerate(self._items):
                item.setCheckState(Qt.CheckState.Checked if idx in wanted else Qt.CheckState.Unchecked)
        finally:
            self.list_widget.blockSignals(False)
        self._update_scope_label()
        self._update_preview()

    def _populate(self) -> None:
        self.list_widget.blockSignals(True)
        try:
            self.list_widget.clear()
            self._items = []
            for idx, draft in enumerate(self.drafts):
                item = QListWidgetItem(self._draft_text(draft, self._category_labels))
                item.setFlags(
                    Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsUserCheckable
                )
                item.setCheckState(Qt.CheckState.Checked)
                item.setData(Qt.ItemDataRole.UserRole, idx)
                item.setToolTip("取消勾选则不改该条目分类/标签")
                self.list_widget.addItem(item)
                self._items.append(item)
        finally:
            self.list_widget.blockSignals(False)
        self._update_scope_label()
        self._apply_filter()
        self._update_preview()

    def _apply_filter(self, *_args) -> None:
        q = self.filter_edit.text().strip().casefold()
        for item in self._items:
            item.setHidden(bool(q) and q not in item.text().casefold())

    def _selected_indexes(self) -> list[int]:
        out = []
        for item in self._items:
            if item.checkState() == Qt.CheckState.Checked:
                idx = item.data(Qt.ItemDataRole.UserRole)
                if isinstance(idx, int) and 0 <= idx < len(self.drafts):
                    out.append(idx)
        return out

    def _set_all_checked(self, checked: bool) -> None:
        self.list_widget.blockSignals(True)
        try:
            for item in self._items:
                item.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
        finally:
            self.list_widget.blockSignals(False)
        self._update_scope_label()
        self._update_preview()

    def _on_item_changed(self, _item) -> None:
        self._update_scope_label()
        self._update_preview()

    def _toggle_item_checked(self, item: QListWidgetItem) -> None:
        """双击整行切换勾选，与网盘分享/音乐歌单列表的交互保持一致。"""
        if item is None or not (item.flags() & Qt.ItemFlag.ItemIsUserCheckable):
            return
        checked = item.checkState() == Qt.CheckState.Checked
        item.setCheckState(Qt.CheckState.Unchecked if checked else Qt.CheckState.Checked)

    def _update_scope_label(self) -> None:
        selected = len(self._selected_indexes())
        self.scope_label.setText(f"已选 {selected} / {len(self.drafts)} 项")

    # --------------------------------------------------------------- preview
    def _tags(self) -> list[str]:
        return normalize_tag_list(self.tag_editor.tags())

    def _update_preview(self, *_args) -> None:
        selected = self._selected_indexes()
        tags = self._tags()
        mode = str(self.mode_combo.currentData() or "add")
        category = str(self.category_combo.currentData() or "").strip()
        touched = 0
        links = 0
        changed_indices: set[int] = set()
        if mode == "add":
            for idx in selected:
                cur = {t.casefold() for t in normalize_tag_list(getattr(self.drafts[idx], "tags", []) or [])}
                missing = [t for t in tags if t.casefold() not in cur]
                if missing:
                    touched += 1
                    links += len(missing)
                    changed_indices.add(idx)
        elif mode == "replace":
            target = {t.casefold() for t in tags}
            for idx in selected:
                cur = {t.casefold() for t in normalize_tag_list(getattr(self.drafts[idx], "tags", []) or [])}
                if target and cur != target:
                    touched += 1
                    changed_indices.add(idx)
        else:
            for idx in selected:
                cur = {t.casefold() for t in normalize_tag_list(getattr(self.drafts[idx], "tags", []) or [])}
                hit = [t for t in tags if t.casefold() in cur]
                if hit:
                    touched += 1
                    links += len(hit)
                    changed_indices.add(idx)
        cat_changed = 0
        if category:
            for idx in selected:
                if str(getattr(self.drafts[idx], "kind", "") or "") != category:
                    cat_changed += 1
                    changed_indices.add(idx)
        lines: list[str] = []
        if not selected:
            lines.append("请选择条目")
        elif not tags and not category:
            lines.append("请添加标签")
        elif not changed_indices:
            lines.append("没有变化")
        else:
            if tags and touched > 0:
                if mode == "add":
                    lines.append(f"向 {touched}/{len(selected)} 项添加：{'、'.join(tags)}（新增 {links} 条关联）")
                elif mode == "replace":
                    lines.append(f"替换 {touched}/{len(selected)} 项的标签：{'、'.join(tags)}")
                else:
                    lines.append(f"从 {touched}/{len(selected)} 项移除：{'、'.join(tags)}（移除 {links} 条关联）")
            if category and cat_changed > 0:
                label = self._category_labels.get(category, category)
                lines.append(f"将 {cat_changed}/{len(selected)} 项的分类设为：{label}")
        self.preview_label.setText("\n".join(lines))
        self._plan = {"indices": selected, "mode": mode, "tags": tags}
        if category:
            self._plan["category"] = category
        self._affected = len(changed_indices)
        self.btn_apply.setEnabled(bool(selected and changed_indices))
        if changed_indices:
            if category:
                self.btn_apply.setText(f"应用分类/标签到 {len(changed_indices)} 项")
            else:
                self.btn_apply.setText(f"应用标签到 {touched} 项")
        else:
            self.btn_apply.setText("应用标签")

    def _on_apply(self) -> None:
        self._update_preview()
        if self.btn_apply.isEnabled():
            self.accept()

    def values(self) -> dict:
        self._update_preview()
        out = {
            "indices": list(self._plan.get("indices") or []),
            "mode": str(self._plan.get("mode") or "add"),
            "tags": list(self._plan.get("tags") or []),
        }
        if self._plan.get("category"):
            out["category"] = str(self._plan["category"])
        return out

    def affected_count(self) -> int:
        return int(self._affected)
