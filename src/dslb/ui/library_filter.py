"""主体库筛选浮层：标签多选（同时满足）、仅收藏、进度过滤；条件由 MainWindow 统一生成 chips。

交互位置参考 Immich/PhotoPrism 的筛选面板：顶部搜索旁「筛选」打开，选择即时生效并显示为可关闭条件。
"""
from __future__ import annotations

from PySide6.QtCore import QPoint, Qt, Signal
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

PROGRESS_FILTER_LABELS: dict[str | None, str] = {
    None: "全部进度",
    "in_progress": "进行中",
    "finished": "已看完",
    "unstarted": "未开始",
}


class LibraryFilterPopup(QFrame):
    tags_changed = Signal(list)
    favorite_changed = Signal(bool)
    progress_changed = Signal(object)
    reset_requested = Signal()
    untagged_changed = Signal(bool)
    manage_requested = Signal()

    def __init__(self, parent=None):
        super().__init__(parent, Qt.WindowType.Popup | Qt.WindowType.FramelessWindowHint)
        self.setObjectName("libraryFilterPopup")
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFixedWidth(310)
        self._loading = False
        self._tag_checks: dict[str, QCheckBox] = {}

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        self.card = QFrame(self)
        self.card.setObjectName("libraryFilterCard")
        outer.addWidget(self.card)
        lay = QVBoxLayout(self.card)
        lay.setContentsMargins(14, 12, 14, 12)
        lay.setSpacing(8)

        head = QHBoxLayout()
        head.setSpacing(8)
        title = QLabel("筛选条件", self.card)
        title.setObjectName("filterTitle")
        head.addWidget(title)
        head.addStretch(1)
        self.btn_manage = QPushButton("标签整理…", self.card)
        self.btn_manage.setObjectName("filterLinkBtn")
        self.btn_manage.setAutoDefault(False)
        self.btn_manage.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_manage.setToolTip("管理标签")
        self.btn_manage.clicked.connect(self._on_manage)
        head.addWidget(self.btn_manage)
        self.btn_reset = QPushButton("重置", self.card)
        self.btn_reset.setObjectName("filterLinkBtn")
        self.btn_reset.setAutoDefault(False)
        self.btn_reset.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_reset.setToolTip("清空筛选条件")
        self.btn_reset.clicked.connect(self._on_reset)
        head.addWidget(self.btn_reset)
        lay.addLayout(head)

        self.tag_section = QLabel("标签（多选）", self.card)
        self.tag_section.setObjectName("filterSection")
        lay.addWidget(self.tag_section)
        self.tag_scroll = QScrollArea(self.card)
        self.tag_scroll.setObjectName("filterTagScroll")
        self.tag_scroll.setWidgetResizable(True)
        self.tag_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.tag_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.tag_scroll.setMaximumHeight(196)
        self._tag_host = QWidget()
        self._tag_host.setObjectName("filterTagHost")
        self._tag_layout = QVBoxLayout(self._tag_host)
        self._tag_layout.setContentsMargins(0, 0, 0, 0)
        self._tag_layout.setSpacing(4)
        self._tag_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.tag_scroll.setWidget(self._tag_host)
        lay.addWidget(self.tag_scroll)
        self.tag_empty = QLabel("暂无标签", self.card)
        self.tag_empty.setObjectName("filterHint")
        self.tag_empty.setWordWrap(True)
        lay.addWidget(self.tag_empty)

        self.untagged_check = QCheckBox("仅显示未打标签", self.card)
        self.untagged_check.setObjectName("filterCheck")
        self.untagged_check.setToolTip("与标签筛选互斥")
        self.untagged_check.toggled.connect(self._on_untagged_toggled)
        lay.addWidget(self.untagged_check)

        self.favorite_check = QCheckBox("仅显示收藏", self.card)
        self.favorite_check.setObjectName("filterCheck")
        self.favorite_check.toggled.connect(self._on_favorite_toggled)
        lay.addWidget(self.favorite_check)

        self.progress_label = QLabel("进度", self.card)
        self.progress_label.setObjectName("filterSection")
        lay.addWidget(self.progress_label)
        self.progress_combo = QComboBox(self.card)
        self.progress_combo.setObjectName("filterProgressCombo")
        for key, label in PROGRESS_FILTER_LABELS.items():
            self.progress_combo.addItem(label, key or "")
        self.progress_combo.currentIndexChanged.connect(self._on_progress_changed)
        lay.addWidget(self.progress_combo)

        foot = QHBoxLayout()
        foot.setSpacing(8)
        self.lbl_summary = QLabel("", self.card)
        self.lbl_summary.setObjectName("filterHint")
        foot.addWidget(self.lbl_summary, 1)
        self.btn_done = QPushButton("完成", self.card)
        self.btn_done.setObjectName("filterDoneBtn")
        self.btn_done.setAutoDefault(False)
        self.btn_done.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_done.clicked.connect(self.close)
        foot.addWidget(self.btn_done)
        lay.addLayout(foot)

    def populate(
        self,
        tags: list[dict],
        selected_tags: list[str],
        *,
        favorite: bool = False,
        progress: str | None = None,
        allow_favorite: bool = True,
        allow_progress: bool = True,
        untagged: bool = False,
    ) -> None:
        self._loading = True
        try:
            while self._tag_layout.count():
                item = self._tag_layout.takeAt(0)
                w = item.widget()
                if w is not None:
                    w.deleteLater()
            self._tag_checks = {}
            selected = set() if untagged else set(selected_tags or [])
            visible_tags = [t for t in tags if int(t.get("uses") or 0) > 0]
            for tag in visible_tags:
                name = str(tag.get("name") or "")
                if not name:
                    continue
                chk = QCheckBox(f"{name}    · {int(tag.get('uses') or 0)}", self._tag_host)
                chk.setObjectName("filterCheck")
                chk.setChecked(name in selected)
                chk.toggled.connect(self._emit_tags)
                self._tag_layout.addWidget(chk)
                self._tag_checks[name] = chk
            has_tags = bool(visible_tags)
            self.tag_section.setVisible(has_tags)
            self.tag_scroll.setVisible(has_tags)
            if has_tags:
                self.tag_scroll.setFixedHeight(min(196, max(30, len(visible_tags) * 24 + 6)))
            self.tag_empty.setVisible(not has_tags)

            self.favorite_check.setVisible(bool(allow_favorite))
            self.favorite_check.setChecked(bool(favorite))
            self.untagged_check.setChecked(bool(untagged))
            self.progress_label.setVisible(bool(allow_progress))
            self.progress_combo.setVisible(bool(allow_progress))
            idx = self.progress_combo.findData(progress or "")
            self.progress_combo.setCurrentIndex(max(0, idx))

            active = (
                len(selected)
                + (1 if untagged else 0)
                + (1 if favorite and allow_favorite else 0)
                + (1 if progress and allow_progress else 0)
            )
            self.lbl_summary.setText(f"已选 {active} 项" if active else "")
        finally:
            self._loading = False

    def _emit_tags(self, *_args) -> None:
        if self._loading:
            return
        selected = [name for name, chk in self._tag_checks.items() if chk.isChecked()]
        if selected and self.untagged_check.isChecked():
            self._loading = True
            try:
                self.untagged_check.setChecked(False)
            finally:
                self._loading = False
        self.tags_changed.emit(selected)

    def _on_untagged_toggled(self, checked: bool) -> None:
        if self._loading:
            return
        if checked:
            self._loading = True
            try:
                for chk in self._tag_checks.values():
                    chk.setChecked(False)
            finally:
                self._loading = False
        self.untagged_changed.emit(bool(checked))

    def _on_favorite_toggled(self, checked: bool) -> None:
        if self._loading:
            return
        self.favorite_changed.emit(bool(checked))

    def _on_progress_changed(self, _index: int) -> None:
        if self._loading:
            return
        data = self.progress_combo.currentData()
        self.progress_changed.emit(str(data) if data else None)

    def _on_reset(self) -> None:
        if not self._loading:
            self.reset_requested.emit()
        self.close()

    def _on_manage(self) -> None:
        self.close()
        self.manage_requested.emit()

    def show_below(self, anchor: QWidget) -> None:
        self.adjustSize()
        pos = anchor.mapToGlobal(QPoint(0, anchor.height() + 6))
        screen = anchor.screen() or QApplication.primaryScreen()
        if screen is not None:
            avail = screen.availableGeometry()
            x = max(avail.left() + 4, min(pos.x(), avail.right() - self.width() - 4))
            y = pos.y()
            if y + self.height() > avail.bottom() - 4:
                y = max(avail.top() + 4, anchor.mapToGlobal(QPoint(0, 0)).y() - self.height() - 6)
            self.move(x, y)
        else:
            self.move(pos)
        self.show()
        self.raise_()
