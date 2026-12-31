"""0.32.0 搜索栏内联标签搜索弹层：输入 # 列出全部已有标签并随输入收窄。

交互参考 Obsidian 的 `#tag` 自动补全与 Immich TagPicker（选中标签后加入筛选条件、
搜索文本恢复干净）；弹层为 Qt.Popup，不抢搜索框键盘焦点，键盘事件由 MainWindow
eventFilter 转交（↑↓ 选择、Enter 应用、Esc 关闭）。纯查询/展示，不修改数据。
"""
from __future__ import annotations

from PySide6.QtCore import QPoint, QSize, Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QFrame, QHBoxLayout, QLabel, QTreeWidget,
    QTreeWidgetItem, QVBoxLayout, QWidget,
)

MAX_ROWS = 8
ROW_H = 30
ROLE_TAG_NAME = Qt.ItemDataRole.UserRole + 61


class TagSearchPopup(QFrame):
    tagChosen = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent, Qt.WindowType.Popup | Qt.WindowType.FramelessWindowHint)
        self.setObjectName("tagSearchPopup")
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setFixedWidth(360)
        self._matches: list[tuple[str, int]] = []

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        self.card = QFrame(self)
        self.card.setObjectName("tagSearchCard")
        outer.addWidget(self.card)
        lay = QVBoxLayout(self.card)
        lay.setContentsMargins(12, 10, 12, 10)
        lay.setSpacing(6)

        head = QHBoxLayout()
        head.setSpacing(6)
        self.title = QLabel("按标签筛选", self.card)
        self.title.setObjectName("tagSearchTitle")
        head.addWidget(self.title)
        head.addStretch(1)
        self.count_label = QLabel("", self.card)
        self.count_label.setObjectName("tagSearchHint")
        head.addWidget(self.count_label)
        lay.addLayout(head)

        self.tree = QTreeWidget(self.card)
        self.tree.setObjectName("tagSearchList")
        self.tree.setColumnCount(2)
        self.tree.setHeaderHidden(True)
        self.tree.setRootIsDecorated(False)
        self.tree.setIndentation(0)
        self.tree.setUniformRowHeights(True)
        self.tree.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.tree.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.tree.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.tree.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        header = self.tree.header()
        header.setSectionResizeMode(0, header.ResizeMode.Stretch)
        header.setSectionResizeMode(1, header.ResizeMode.Fixed)
        header.setStretchLastSection(False)
        self.tree.setColumnWidth(1, 54)
        self.tree.itemClicked.connect(self._on_item_clicked)
        lay.addWidget(self.tree)

        self.empty = QLabel("", self.card)
        self.empty.setObjectName("tagSearchEmpty")
        self.empty.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.empty.setWordWrap(True)
        self.empty.setFixedHeight(42)
        lay.addWidget(self.empty)

        self.hint = QLabel("↑↓ 选择 · Enter 应用 · Esc 关闭 · 输入继续筛选", self.card)
        self.hint.setObjectName("tagSearchHint")
        lay.addWidget(self.hint)

    def populate(self, tags: list[dict], query: str = "") -> None:
        q = str(query or "").strip().casefold()
        matches: list[tuple[str, int]] = []
        for tag in tags or []:
            name = str(tag.get("name") or "")
            if not name:
                continue
            uses = int(tag.get("uses") or 0)
            if q and q not in name.casefold():
                continue
            matches.append((name, uses))
        self._matches = matches
        self.tree.blockSignals(True)
        try:
            self.tree.clear()
            for name, uses in matches:
                item = QTreeWidgetItem([f"#  {name}", str(uses)])
                item.setData(0, ROLE_TAG_NAME, name)
                item.setSizeHint(0, QSize(0, ROW_H))
                item.setTextAlignment(1, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                item.setToolTip(0, f"标签：{name}")
                self.tree.addTopLevelItem(item)
            if matches:
                self.tree.setCurrentItem(self.tree.topLevelItem(0))
        finally:
            self.tree.blockSignals(False)
        has = bool(matches)
        self.tree.setVisible(has)
        self.empty.setVisible(not has)
        if not tags:
            self.empty.setText("还没有标签")
        elif not has:
            self.empty.setText("没有匹配的标签")
        self.count_label.setText(f"{len(matches)} 个标签" if has else "0 个匹配")
        rows = max(1, min(MAX_ROWS, len(matches)))
        self.tree.setFixedHeight(rows * ROW_H + 2)
        total = (
            12 + 22 + 6 + (self.tree.height() if has else self.empty.height())
            + 6 + 16 + 10
        )
        self.setFixedHeight(total)

    def matches(self) -> list[str]:
        return [name for name, _uses in self._matches]

    def current_tag(self) -> str:
        item = self.tree.currentItem()
        return str(item.data(0, ROLE_TAG_NAME) or "") if item is not None else ""

    def move_selection(self, delta: int) -> None:
        count = self.tree.topLevelItemCount()
        if count <= 0:
            return
        current = self.tree.currentItem()
        idx = self.tree.indexOfTopLevelItem(current) if current is not None else -1
        nxt = max(0, min(count - 1, idx + delta)) if idx >= 0 else (0 if delta >= 0 else count - 1)
        item = self.tree.topLevelItem(nxt)
        if item is not None:
            self.tree.setCurrentItem(item)
            self.tree.scrollToItem(item)

    def accept_current(self) -> bool:
        if not self._matches:
            return False
        name = self.current_tag() or self._matches[0][0]
        if not name:
            return False
        self.hide()
        self.tagChosen.emit(name)
        return True

    def _on_item_clicked(self, item: QTreeWidgetItem, _column: int) -> None:
        if item is None:
            return
        name = str(item.data(0, ROLE_TAG_NAME) or "")
        if not name:
            return
        self.hide()
        self.tagChosen.emit(name)

    def show_below(self, anchor: QWidget) -> None:
        width = max(340, min(440, int(anchor.width())))
        self.setFixedWidth(width)
        anchor_pos = anchor.mapToGlobal(QPoint(0, anchor.height() + 6))
        screen = anchor.screen() or QApplication.primaryScreen()
        if screen is not None:
            avail = screen.availableGeometry()
            x = max(avail.left() + 4, min(anchor_pos.x(), avail.right() - self.width() - 4))
            y = anchor_pos.y()
            if y + self.height() > avail.bottom() - 4:
                y = max(
                    avail.top() + 4,
                    anchor.mapToGlobal(QPoint(0, 0)).y() - self.height() - 6,
                )
            self.move(x, y)
        else:
            self.move(anchor_pos)
        self.show()
        self.raise_()
