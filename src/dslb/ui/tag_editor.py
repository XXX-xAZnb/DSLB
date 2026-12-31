"""可复用的标签编辑器：按分类显示基础标签 chips + 自定义标签（回车/逗号添加、自动补全、可移除）。"""
from __future__ import annotations

import re

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCompleter,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from ..core.tag_presets import (
    groups_for_kind,
    match_preset,
    normalize_tag,
    normalize_tag_list,
    preset_names_for,
    preset_name_set,
)
from .flow_layout import FlowLayout


class TagEditorWidget(QWidget):
    changed = Signal()

    def __init__(self, known_tags: list[str] | None = None, parent=None):
        super().__init__(parent)
        self._known_tags = list(known_tags or [])
        self._kind = "docs"
        self._tags: list[str] = []
        self._preset_buttons: dict[str, QPushButton] = {}
        self._loading = False
        self._build_ui()
        self.set_kind("docs")
        self.set_tags([])

    # ------------------------------------------------------------------ build
    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)

        self.tag_scroll = QScrollArea(self)
        self.tag_scroll.setObjectName("tagScroll")
        self.tag_scroll.setWidgetResizable(True)
        self.tag_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.tag_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.tag_scroll.setStyleSheet(
            "QScrollArea#tagScroll { background: transparent; border: none; }"
            "QScrollArea#tagScroll > QWidget > QWidget { background: transparent; }"
        )
        self.tag_scroll.setMinimumHeight(170)
        self._tag_panel = QWidget()
        self._tag_layout = QVBoxLayout(self._tag_panel)
        self._tag_layout.setContentsMargins(0, 2, 4, 2)
        self._tag_layout.setSpacing(8)
        self.tag_scroll.setWidget(self._tag_panel)
        layout.addWidget(self.tag_scroll, 1)

        self._extra_wrap = QWidget(self)
        extra_layout = QVBoxLayout(self._extra_wrap)
        extra_layout.setContentsMargins(0, 0, 0, 0)
        extra_layout.setSpacing(4)
        extra_label = QLabel("其他 / 自定义标签（点击移除）")
        extra_label.setObjectName("fieldLabel")
        extra_layout.addWidget(extra_label)
        self._extra_flow = FlowLayout(h_spacing=6, v_spacing=6)
        extra_layout.addLayout(self._extra_flow)
        self._extra_wrap.hide()
        layout.addWidget(self._extra_wrap)

        custom_row = QHBoxLayout()
        custom_row.setSpacing(8)
        self.custom_edit = QLineEdit(self)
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
        btn_add = QPushButton("添加", self)
        btn_add.clicked.connect(self._commit_custom_edit)
        custom_row.addWidget(btn_add)
        layout.addLayout(custom_row)

    # --------------------------------------------------------------- public
    def kind(self) -> str:
        return self._kind

    def set_kind(self, kind: str) -> None:
        self._kind = kind or "docs"
        self._loading = True
        try:
            self._rebuild_presets()
            self._refresh_extra()
        finally:
            self._loading = False

    def set_tags(self, tags: list[str] | str) -> None:
        self._tags = normalize_tag_list(tags)
        self._loading = True
        try:
            self._rebuild_presets()
            self._refresh_extra()
        finally:
            self._loading = False

    def tags(self) -> list[str]:
        return normalize_tag_list(self._tags)

    def preset_buttons(self) -> dict[str, QPushButton]:
        return self._preset_buttons

    # ---------------------------------------------------------------- helpers
    @staticmethod
    def _clear_layout_widgets(layout) -> None:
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
        self._clear_presets()
        selected = {t.casefold() for t in self._tags}
        for group_name, tags in groups_for_kind(self._kind):
            group = QWidget(self._tag_panel)
            glayout = QVBoxLayout(group)
            glayout.setContentsMargins(0, 0, 0, 0)
            glayout.setSpacing(4)
            title = QLabel(group_name)
            title.setObjectName("fieldLabel")
            glayout.addWidget(title)
            flow = FlowLayout(h_spacing=6, v_spacing=6)
            for tag in tags:
                btn = QPushButton(tag, group)
                btn.setObjectName("tagChip")
                btn.setCheckable(True)
                btn.setChecked(tag.casefold() in selected)
                btn.toggled.connect(lambda checked, name=tag: self._on_preset_toggled(name, checked))
                self._preset_buttons[tag.casefold()] = btn
                flow.addWidget(btn)
            glayout.addLayout(flow)
            self._tag_layout.addWidget(group)
        self._tag_layout.addStretch(1)

    def _refresh_extra(self) -> None:
        self._clear_extra()
        preset_keys = preset_name_set(self._kind)
        extras = [t for t in self._tags if t.casefold() not in preset_keys]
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
        self._extra_wrap.adjustSize()

    def _on_preset_toggled(self, name: str, checked: bool) -> None:
        if self._loading:
            return
        key = name.casefold()
        if checked:
            if all(t.casefold() != key for t in self._tags):
                self._tags.append(name)
        else:
            self._tags = [t for t in self._tags if t.casefold() != key]
        self.changed.emit()

    def _add_custom_token(self, raw: str) -> None:
        name = normalize_tag(raw)
        if not name:
            return
        key = name.casefold()
        if any(t.casefold() == key for t in self._tags):
            return
        matched = match_preset(name, preset_names_for(self._kind))
        if matched:
            btn = self._preset_buttons.get(matched.casefold())
            if btn is not None and not btn.isChecked():
                btn.setChecked(True)
            return
        self._tags.append(name)
        self._refresh_extra()
        self.changed.emit()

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
        self._tags = [t for t in self._tags if t.casefold() != name.casefold()]
        self._refresh_extra()
        self.changed.emit()
