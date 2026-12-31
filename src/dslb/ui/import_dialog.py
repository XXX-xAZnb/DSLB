"""导入弹窗：确认每个条目的标题、内容分类与标签（基础标签预设 + 自定义标签）。"""
from __future__ import annotations

import re

from PySide6.QtCore import QSize, Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QCompleter,
    QDialog,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from ..core.drafts import ItemDraft
from ..core.kinds import FAMILY_LABELS, kind_accepts
from ..core.tag_presets import (
    groups_for_kind,
    match_preset,
    normalize_tag,
    normalize_tag_list,
    preset_names_for,
    preset_name_set,
)
from .animations import install_fade_in
from .flow_layout import FlowLayout
from .frameless_dialog import FramelessDialog
from .import_tag_dialog import ImportTagBatchDialog, apply_import_tag_plan
from .models import format_size


class ImportDialog(FramelessDialog):
    """模态导入确认弹窗；不点「导入」不会复制任何文件。"""

    def __init__(
        self,
        candidates: list[ItemDraft],
        categories: list[dict],
        known_tags: list[str] | None = None,
        parent=None,
    ):
        super().__init__(parent)
        self.setObjectName("importDialog")
        self.setWindowTitle("导入到 DSLB")
        self.resize(1000, 680)
        self.setMinimumSize(900, 600)

        self._drafts: list[ItemDraft] = [
            ItemDraft(
                title=d.title,
                kind=d.kind,
                tags=normalize_tag_list(d.tags),
                files=list(d.files),
                creator=d.creator,
                description=d.description,
                meta=dict(d.meta),
                detected_summary=d.detected_summary,
                detected_family=d.detected_family,
                warning=d.warning,
                is_folder=d.is_folder,
            )
            for d in candidates
        ]
        self._categories = list(categories)
        self._cat_by_key = {c["key"]: c for c in self._categories}
        self._category_labels = {c["key"]: c["label"] for c in self._categories}
        self._known_tags = list(known_tags or [])
        self._loading = False
        self._preset_buttons: dict[str, QPushButton] = {}
        self._file_sizes: dict[str, int] = {}
        for d in self._drafts:
            for p, _rel in d.files:
                key = str(p)
                if key not in self._file_sizes:
                    try:
                        self._file_sizes[key] = p.stat().st_size
                    except OSError:
                        self._file_sizes[key] = 0

        self._build_ui()
        self._rebuild_list(0)
        install_fade_in(self, 130)

    # ------------------------------------------------------------------ build
    def _build_ui(self) -> None:
        root = self.body_layout
        root.setContentsMargins(18, 16, 18, 14)
        root.setSpacing(12)

        body = QHBoxLayout()
        body.setSpacing(12)

        # ---- 左侧：待导入条目列表
        left_card = QFrame(self)
        left_card.setObjectName("card")
        left_card.setFixedWidth(330)
        left_layout = QVBoxLayout(left_card)
        left_layout.setContentsMargins(12, 12, 12, 12)
        left_layout.setSpacing(8)
        left_title = QLabel("待导入条目", left_card)
        left_title.setObjectName("sectionTitle")
        left_layout.addWidget(left_title)
        self.list_widget = QListWidget(left_card)
        self.list_widget.setObjectName("importList")
        self.list_widget.setSelectionMode(QListWidget.SelectionMode.ExtendedSelection)
        self.list_widget.setWordWrap(False)
        self.list_widget.currentRowChanged.connect(self._on_current_changed)
        left_layout.addWidget(self.list_widget, 1)

        list_btns = QHBoxLayout()
        self.btn_merge = QPushButton("合并所选为同一作品", left_card)
        self.btn_merge.setToolTip("选择至少两个单文件条目")
        self.btn_merge.clicked.connect(self._merge_selected)
        list_btns.addWidget(self.btn_merge, 1)
        self.btn_remove = QPushButton("移除所选", left_card)
        self.btn_remove.clicked.connect(self._remove_selected)
        list_btns.addWidget(self.btn_remove)
        left_layout.addLayout(list_btns)
        self.btn_bulk_tags = QPushButton("批量分类 / 标签…", left_card)
        self.btn_bulk_tags.setToolTip("先在左侧多选文件，再统一设置它们的分类与标签；未多选则默认全部草稿")
        self.btn_bulk_tags.clicked.connect(self._open_bulk_tags_dialog)
        left_layout.addWidget(self.btn_bulk_tags)
        self.bulk_feedback = QLabel("", left_card)
        self.bulk_feedback.setObjectName("hintLabel")
        self.bulk_feedback.setWordWrap(True)
        self.bulk_feedback.hide()
        left_layout.addWidget(self.bulk_feedback)
        body.addWidget(left_card)

        # ---- 右侧：选中条目的编辑面板
        self.right_card = QFrame(self)
        self.right_card.setObjectName("card")
        right_layout = QVBoxLayout(self.right_card)
        right_layout.setContentsMargins(16, 12, 16, 12)
        right_layout.setSpacing(6)

        right_layout.addWidget(self._label("标题"))
        self.title_edit = QLineEdit(self.right_card)
        self.title_edit.setPlaceholderText("条目标题")
        self.title_edit.textEdited.connect(self._on_title_changed)
        right_layout.addWidget(self.title_edit)

        right_layout.addWidget(self._label("识别结果"))
        self.detect_label = QLabel("—", self.right_card)
        self.detect_label.setObjectName("detectInfo")
        self.detect_label.setWordWrap(True)
        right_layout.addWidget(self.detect_label)
        self.warning_label = QLabel("", self.right_card)
        self.warning_label.setObjectName("warnLabel")
        self.warning_label.setWordWrap(True)
        self.warning_label.hide()
        right_layout.addWidget(self.warning_label)

        kind_row = QHBoxLayout()
        kind_row.setSpacing(10)
        kind_label = self._label("内容分类")
        kind_label.setFixedWidth(64)
        kind_row.addWidget(kind_label)
        self.kind_combo = QComboBox(self.right_card)
        for c in self._categories:
            self.kind_combo.addItem(c["label"], c["key"])
        self.kind_combo.currentIndexChanged.connect(self._on_kind_changed)
        kind_row.addWidget(self.kind_combo, 1)
        right_layout.addLayout(kind_row)
        self.kind_hint = QLabel("", self.right_card)
        self.kind_hint.setObjectName("warnLabel")
        self.kind_hint.setWordWrap(True)
        self.kind_hint.hide()
        right_layout.addWidget(self.kind_hint)

        right_layout.addWidget(self._label("基础标签（点击选择）"))

        self.tag_scroll = QScrollArea(self.right_card)
        self.tag_scroll.setObjectName("tagScroll")
        self.tag_scroll.setWidgetResizable(True)
        self.tag_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.tag_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.tag_scroll.setStyleSheet(
            "QScrollArea#tagScroll { background: transparent; border: none; }"
            "QScrollArea#tagScroll > QWidget > QWidget { background: transparent; }"
        )
        self._tag_panel = QWidget()
        self._tag_layout = QVBoxLayout(self._tag_panel)
        self._tag_layout.setContentsMargins(0, 2, 4, 2)
        self._tag_layout.setSpacing(8)
        self.tag_scroll.setWidget(self._tag_panel)
        right_layout.addWidget(self.tag_scroll, 1)

        self._extra_wrap = QWidget(self.right_card)
        extra_wrap_layout = QVBoxLayout(self._extra_wrap)
        extra_wrap_layout.setContentsMargins(0, 2, 0, 0)
        extra_wrap_layout.setSpacing(4)
        extra_title = self._label("其他 / 自定义标签（点击移除）")
        extra_wrap_layout.addWidget(extra_title)
        self._extra_flow = FlowLayout(h_spacing=6, v_spacing=6)
        extra_wrap_layout.addLayout(self._extra_flow)
        self._extra_wrap.hide()
        right_layout.addWidget(self._extra_wrap)

        custom_row = QHBoxLayout()
        custom_row.setSpacing(8)
        self.custom_edit = QLineEdit(self.right_card)
        self.custom_edit.setPlaceholderText("输入自定义标签，回车或逗号添加")
        self.custom_edit.returnPressed.connect(self._commit_custom_edit)
        self.custom_edit.textEdited.connect(self._on_custom_text_edited)
        if self._known_tags:
            completer = QCompleter(self._known_tags, self)
            completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
            completer.setFilterMode(Qt.MatchFlag.MatchContains)
            completer.setCompletionMode(QCompleter.CompletionMode.PopupCompletion)
            self.custom_edit.setCompleter(completer)
        custom_row.addWidget(self.custom_edit, 1)
        self.btn_add_tag = QPushButton("添加", self.right_card)
        self.btn_add_tag.clicked.connect(self._commit_custom_edit)
        custom_row.addWidget(self.btn_add_tag)
        right_layout.addLayout(custom_row)

        body.addWidget(self.right_card, 1)
        root.addLayout(body, 1)

        bottom = QHBoxLayout()
        self.summary_label = QLabel("", self)
        self.summary_label.setObjectName("hintLabel")
        bottom.addWidget(self.summary_label)
        self.chk_scrape_after_import = QCheckBox("导入后刮削元数据与封面", self)
        self.chk_scrape_after_import.setToolTip(
            "导入完成后自动打开「元数据与封面刮削」窗口，带入本次新导入的条目并开始自动匹配；"
            "可预览候选、应用匹配项或手动填写。"
        )
        bottom.addWidget(self.chk_scrape_after_import)
        bottom.addStretch(1)
        self.btn_cancel = QPushButton("取消", self)
        self.btn_cancel.setAutoDefault(False)
        self.btn_cancel.clicked.connect(self.reject)
        bottom.addWidget(self.btn_cancel)
        self.btn_ok = QPushButton("导入", self)
        self.btn_ok.setObjectName("primaryButton")
        self.btn_ok.setAutoDefault(False)
        self.btn_ok.setToolTip("复制入库，原件不动")
        self.btn_ok.clicked.connect(self._on_accept)
        bottom.addWidget(self.btn_ok)
        root.addLayout(bottom)

    def _label(self, text: str) -> QLabel:
        label = QLabel(text)
        label.setObjectName("fieldLabel")
        return label

    # --------------------------------------------------------------- list ops
    def _item_text(self, draft: ItemDraft) -> str:
        label = self._category_labels.get(draft.kind, draft.kind)
        return f"{draft.title}   ·   {label}   ·   {len(draft.files)} 个文件"

    def _item_tooltip(self, draft: ItemDraft) -> str:
        parts = [draft.detected_summary or "未探测到详情"]
        if draft.warning:
            parts.append("⚠ " + draft.warning)
        tags = normalize_tag_list(draft.tags or [])
        parts.append("标签：" + ("、".join(tags) if tags else "无"))
        for p, _rel in draft.files[:8]:
            parts.append(str(p))
        if len(draft.files) > 8:
            parts.append(f"… 另 {len(draft.files) - 8} 个文件")
        return "\n".join(parts)

    def _rebuild_list(self, select_row: int = 0) -> None:
        self._loading = True
        self.list_widget.clear()
        for idx, draft in enumerate(self._drafts):
            item = QListWidgetItem(self._item_text(draft))
            item.setToolTip(self._item_tooltip(draft))
            item.setData(Qt.ItemDataRole.UserRole, idx)
            item.setSizeHint(QSize(0, 38))
            self.list_widget.addItem(item)
        self._loading = False
        if self._drafts:
            row = max(0, min(select_row, len(self._drafts) - 1))
            self.list_widget.setCurrentRow(row)
            self._load_current()
        else:
            self._load_current()
        self._update_summary()

    def _current_draft(self) -> ItemDraft | None:
        row = self.list_widget.currentRow()
        if 0 <= row < len(self._drafts):
            return self._drafts[row]
        return None

    def _update_summary(self) -> None:
        drafts = self._drafts
        n_files = sum(len(d.files) for d in drafts)
        total = sum(self._file_sizes.get(str(p), 0) for d in drafts for p, _rel in d.files)
        self.summary_label.setText(
            f"{len(drafts)} 个条目 · {n_files} 个文件 · {format_size(total)}"
        )
        self.btn_ok.setText(f"导入 {len(drafts)} 个条目")
        self.btn_ok.setEnabled(bool(drafts))
        self.btn_merge.setEnabled(len(drafts) >= 2)
        self.btn_remove.setEnabled(bool(drafts))
        self.btn_bulk_tags.setEnabled(bool(drafts))
        self.right_card.setEnabled(bool(drafts))

    # ------------------------------------------------------------- bulk tags
    def _open_bulk_tags_dialog(self) -> None:
        """集中给待导入草稿打标签；只改内存草稿，不写库、不动原件。"""
        if not self._drafts:
            return
        dialog = ImportTagBatchDialog(self._drafts, self._known_tags, self)
        if hasattr(dialog, "set_categories"):
            dialog.set_categories(self._categories)
        selected_rows = sorted({
            self.list_widget.row(item)
            for item in self.list_widget.selectedItems()
            if self.list_widget.row(item) >= 0
        })
        if len(selected_rows) >= 2 and hasattr(dialog, "set_checked_indices"):
            dialog.set_checked_indices(selected_rows)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        plan = dialog.values()
        changed = apply_import_tag_plan(self._drafts, plan)
        row = max(0, self.list_widget.currentRow())
        self._rebuild_list(row)
        if changed:
            parts: list[str] = []
            category = str(plan.get("category") or "")
            if category:
                label = self._category_labels.get(category, category)
                parts.append(f"设置分类为「{label}」")
            mode_label = {"add": "添加", "replace": "替换", "remove": "移除"}.get(plan.get("mode"), "添加")
            tags = "、".join(plan.get("tags") or [])
            if tags:
                parts.append(f"{mode_label}标签：{tags}")
            self.bulk_feedback.setText(f"已为 {changed} 个草稿" + "；".join(parts))
            self.bulk_feedback.show()
        else:
            self.bulk_feedback.setText("没有变化")
            self.bulk_feedback.show()

    def _on_current_changed(self, _row: int) -> None:
        if self._loading:
            return
        self._load_current()

    def _load_current(self) -> None:
        draft = self._current_draft()
        self._loading = True
        try:
            if draft is None:
                self.title_edit.setText("")
                self.detect_label.setText("暂无待导入条目")
                self.warning_label.hide()
                self.kind_combo.setCurrentIndex(-1)
                self.kind_hint.hide()
                self._clear_presets()
                self._clear_extra()
                return
            self.title_edit.setText(draft.title)
            self.detect_label.setText(draft.detected_summary or "未探测到基础信息")
            if draft.warning:
                self.warning_label.setText(draft.warning)
                self.warning_label.show()
            else:
                self.warning_label.hide()
            idx = self.kind_combo.findData(draft.kind)
            self.kind_combo.setCurrentIndex(idx if idx >= 0 else 0)
            self._rebuild_presets()
            self._refresh_extra()
            self._update_kind_hint()
        finally:
            self._loading = False

    def _update_kind_hint(self) -> None:
        draft = self._current_draft()
        if draft is None or not draft.detected_family:
            self.kind_hint.hide()
            return
        category_family = (self._cat_by_key.get(draft.kind) or {}).get("family")
        if not kind_accepts(draft.kind, draft.detected_family, category_family=category_family):
            fam_label = FAMILY_LABELS.get(draft.detected_family, draft.detected_family)
            label = self._category_labels.get(draft.kind, draft.kind)
            self.kind_hint.setText(f"识别为「{fam_label}」，当前分类为「{label}」")
            self.kind_hint.show()
        else:
            self.kind_hint.hide()

    # ------------------------------------------------------------------ tags
    def _clear_layout_widgets(self, layout: QLayout) -> None:
        while layout.count():
            item = layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()

    def _clear_presets(self) -> None:
        self._preset_buttons = {}
        self._clear_layout_widgets(self._tag_layout)

    def _clear_extra(self) -> None:
        self._clear_layout_widgets(self._extra_flow)

    def _rebuild_presets(self) -> None:
        draft = self._current_draft()
        self._clear_presets()
        if draft is None:
            return
        selected_keys = {t.casefold() for t in draft.tags}
        for group_name, tags in groups_for_kind(draft.kind):
            group_widget = QWidget(self._tag_panel)
            glayout = QVBoxLayout(group_widget)
            glayout.setContentsMargins(0, 0, 0, 0)
            glayout.setSpacing(4)
            title = QLabel(group_name)
            title.setObjectName("fieldLabel")
            glayout.addWidget(title)
            flow = FlowLayout(h_spacing=6, v_spacing=6)
            for tag in tags:
                btn = QPushButton(tag, group_widget)
                btn.setObjectName("tagChip")
                btn.setCheckable(True)
                btn.setChecked(tag.casefold() in selected_keys)
                btn.toggled.connect(lambda checked, name=tag: self._on_preset_toggled(name, checked))
                self._preset_buttons[tag.casefold()] = btn
                flow.addWidget(btn)
            glayout.addLayout(flow)
            self._tag_layout.addWidget(group_widget)
        self._tag_layout.addStretch(1)

    def _refresh_extra(self) -> None:
        draft = self._current_draft()
        self._clear_extra()
        if draft is None:
            self._extra_wrap.hide()
            return
        preset_keys = preset_name_set(draft.kind)
        extras = [t for t in draft.tags if t.casefold() not in preset_keys]
        if not extras:
            self._extra_wrap.hide()
            return
        for name in extras:
            btn = QPushButton(f"{name}  ×")
            btn.setObjectName("customChip")
            btn.setToolTip("点击移除该标签")
            btn.clicked.connect(lambda _checked=False, n=name: self._remove_extra_tag(n))
            self._extra_flow.addWidget(btn)
        self._extra_wrap.show()
        # 触发布局刷新
        self._extra_wrap.adjustSize()

    def _on_preset_toggled(self, name: str, checked: bool) -> None:
        if self._loading:
            return
        draft = self._current_draft()
        if draft is None:
            return
        key = name.casefold()
        if checked:
            if all(t.casefold() != key for t in draft.tags):
                draft.tags.append(name)
        else:
            draft.tags = [t for t in draft.tags if t.casefold() != key]

    def _add_custom_token(self, raw: str) -> None:
        draft = self._current_draft()
        name = normalize_tag(raw)
        if draft is None or not name:
            return
        key = name.casefold()
        if any(t.casefold() == key for t in draft.tags):
            return
        preset_names = preset_names_for(draft.kind)
        matched = match_preset(name, preset_names)
        if matched:
            btn = self._preset_buttons.get(matched.casefold())
            if btn is not None and not btn.isChecked():
                btn.setChecked(True)
            return
        draft.tags.append(name)
        self._refresh_extra()

    def _commit_custom_edit(self) -> None:
        text = self.custom_edit.text()
        if not text.strip():
            return
        for part in re.split(r"[,，]", text):
            self._add_custom_token(part)
        self.custom_edit.clear()

    def _on_custom_text_edited(self, text: str) -> None:
        if not any(sep in text for sep in (",", "，")):
            return
        parts = re.split(r"[,，]", text)
        for part in parts[:-1]:
            self._add_custom_token(part)
        tail = parts[-1]
        self.custom_edit.blockSignals(True)
        self.custom_edit.setText(tail)
        self.custom_edit.blockSignals(False)

    def _remove_extra_tag(self, name: str) -> None:
        draft = self._current_draft()
        if draft is None:
            return
        draft.tags = [t for t in draft.tags if t.casefold() != name.casefold()]
        self._refresh_extra()

    # -------------------------------------------------------------- edit slots
    def _on_title_changed(self, text: str) -> None:
        if self._loading:
            return
        draft = self._current_draft()
        if draft is None:
            return
        draft.title = text
        item = self.list_widget.currentItem()
        if item is not None:
            item.setText(self._item_text(draft))

    def _on_kind_changed(self, _index: int) -> None:
        if self._loading:
            return
        draft = self._current_draft()
        if draft is None:
            return
        key = self.kind_combo.currentData()
        if not key:
            return
        draft.kind = str(key)
        self._loading = True
        try:
            self._rebuild_presets()
            self._refresh_extra()
            self._update_kind_hint()
        finally:
            self._loading = False
        item = self.list_widget.currentItem()
        if item is not None:
            item.setText(self._item_text(draft))

    # ------------------------------------------------------------ list actions
    def _remove_selected(self) -> None:
        rows = sorted({self.list_widget.row(i) for i in self.list_widget.selectedItems()})
        if not rows:
            QMessageBox.information(self, "移除所选", "请先在左侧选中要移除的条目。")
            return
        current = self.list_widget.currentRow()
        for row in reversed(rows):
            if 0 <= row < len(self._drafts):
                self._drafts.pop(row)
        next_row = min([r for r in range(len(self._drafts)) if r <= current], default=0)
        self._rebuild_list(next_row)

    def _merge_selected(self) -> None:
        items = self.list_widget.selectedItems()
        rows = sorted({self.list_widget.row(i) for i in items})
        if len(rows) < 2:
            QMessageBox.information(self, "合并为同一作品", "请先在左侧选中至少两个条目再合并。")
            return
        selected = [self._drafts[r] for r in rows]
        if any(not d.files for d in selected) or any(len(d.files) != 1 for d in selected):
            QMessageBox.information(
                self, "合并为同一作品", "只能合并单文件条目；文件夹条目或已合并的条目不能再次合并。"
            )
            return
        default_title = selected[0].title or "未命名作品"
        title, ok = QInputDialog.getText(
            self, "合并为同一作品", "同一作品条目的标题：", text=default_title
        )
        if not ok:
            return
        title = title.strip() or default_title
        kinds: dict[str, int] = {}
        for d in selected:
            kinds[d.kind] = kinds.get(d.kind, 0) + 1
        kind = max(kinds, key=lambda k: (kinds[k], -list(kinds).index(k)))
        merged_tags: list[str] = []
        for d in selected:
            merged_tags.extend(d.tags)
        merged_files = [(p, rel) for d in selected for p, rel in d.files]
        first = selected[0]
        summary = first.detected_summary or ""
        if summary:
            summary = f"{summary} · 共 {len(merged_files)} 个文件"
        merged = ItemDraft(
            title=title,
            kind=kind,
            tags=normalize_tag_list(merged_tags),
            files=merged_files,
            creator=first.creator,
            description=first.description,
            meta={},
            detected_summary=summary,
            detected_family=first.detected_family,
            warning="",
            is_folder=False,
        )
        selected_rows = set(rows)
        min_row = rows[0]
        new_drafts: list[ItemDraft] = []
        inserted = False
        for idx, draft in enumerate(self._drafts):
            if idx in selected_rows:
                if idx == min_row:
                    new_drafts.append(merged)
                    inserted = True
                continue
            new_drafts.append(draft)
        if not inserted:
            new_drafts.append(merged)
        self._drafts = new_drafts
        self._rebuild_list(min_row)

    # ------------------------------------------------------------------ accept
    def _on_accept(self) -> None:
        if not self._drafts:
            return
        for draft in self._drafts:
            draft.title = (draft.title or "").strip() or "未命名"
            draft.kind = draft.kind if self._cat_by_key.get(draft.kind) else "docs"
            draft.tags = normalize_tag_list(draft.tags)
        self.accept()

    def selected_drafts(self) -> list[ItemDraft]:
        """当前列表中的全部条目（已移除的不在列表中）。"""
        return list(self._drafts)

    def scrape_after_import(self) -> bool:
        """是否在导入完成后打开刮削窗口（默认关闭，由用户显式勾选）。"""
        return bool(self.chk_scrape_after_import.isChecked())
