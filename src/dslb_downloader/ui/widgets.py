"""通用 UI 小部件与绘制辅助。"""
from __future__ import annotations

import math
from typing import Iterable

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QFont, QLinearGradient, QPainter, QPainterPath, QPen, QRadialGradient
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)


def set_property(widget: QWidget, name: str, value: object) -> None:
    widget.setProperty(name, value)
    style = widget.style()
    if style is not None:
        style.unpolish(widget)
        style.polish(widget)
    widget.update()


def make_label(text: str = "", object_name: str = "", *, wrap: bool = False) -> QLabel:
    label = QLabel(text)
    if object_name:
        label.setObjectName(object_name)
    label.setWordWrap(wrap)
    label.setTextInteractionFlags(
        label.textInteractionFlags() | Qt.TextInteractionFlag.TextSelectableByMouse
    )
    return label


class ElidedLabel(QLabel):
    """单行省略标签，完整文本放 tooltip。"""

    def __init__(self, text: str = "", parent: QWidget | None = None, *, mode: Qt.TextElideMode = Qt.TextElideMode.ElideRight):
        super().__init__(parent)
        self._full_text = ""
        self._elide_mode = mode
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.setMinimumWidth(20)
        self.setFullText(text)

    def fullText(self) -> str:
        return self._full_text

    def setFullText(self, text: str) -> None:
        self._full_text = str(text or "")
        self.setToolTip(self._full_text)
        self._apply_elide()

    def _apply_elide(self) -> None:
        width = max(10, self.width())
        self.setText(self.fontMetrics().elidedText(self._full_text, self._elide_mode, width))

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._apply_elide()


class PageHeader(QWidget):
    """页面标题区：// EYEBROW + 大标题 + 副标题 + 右侧操作按钮。"""

    def __init__(self, eyebrow: str, title: str, subtitle: str = "", parent: QWidget | None = None):
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(16)
        left = QVBoxLayout()
        left.setSpacing(4)
        left.addWidget(make_label(eyebrow, "Eyebrow"))
        left.addWidget(make_label(title, "PageTitle"))
        if subtitle:
            sub = make_label(subtitle, "PageSubtitle", wrap=True)
            left.addWidget(sub)
        layout.addLayout(left, 1)
        self.actions_layout = QHBoxLayout()
        self.actions_layout.setSpacing(8)
        self.actions_layout.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        layout.addLayout(self.actions_layout)

    def add_action(self, widget: QWidget) -> QWidget:
        self.actions_layout.addWidget(widget)
        return widget


class StatCard(QFrame):
    def __init__(self, value: str, caption: str, tone: str = "", parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("StatCard")
        self.setMinimumHeight(66)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 10, 14, 9)
        layout.setSpacing(2)
        self.value_label = make_label(str(value), "StatValue")
        if tone:
            set_property(self.value_label, "tone", tone)
        self.caption_label = make_label(caption, "StatCaption")
        layout.addWidget(self.value_label)
        layout.addWidget(self.caption_label)

    def set_value(self, value: object, tone: str | None = None) -> None:
        self.value_label.setText(str(value))
        if tone is not None:
            set_property(self.value_label, "tone", tone)


class StatusBadge(QLabel):
    TONES = {"info", "danger", "success", "warning"}

    def __init__(self, text: str = "", tone: str = "", parent: QWidget | None = None):
        super().__init__(text, parent)
        self.setObjectName("StatusBadge")
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.set_state(text, tone)

    def set_state(self, text: str, tone: str = "") -> None:
        self.setText(text)
        set_property(self, "tone", tone if tone in self.TONES else "")


class NoticeBar(QFrame):
    def __init__(self, text: str = "", tone: str = "info", parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("Notice")
        layout = QHBoxLayout(self)
        layout.setContentsMargins(12, 8, 12, 8)
        self.spinner = None
        try:
            from dslb.ui.spinner import BusySpinner

            self.spinner = BusySpinner(14, self)
            layout.addWidget(self.spinner)
        except Exception:
            self.spinner = None
        self.label = make_label(text, "NoticeText", wrap=True)
        layout.addWidget(self.label, 1)
        self.set_state(text, tone)

    def set_busy(self, busy: bool) -> None:
        spinner = getattr(self, "spinner", None)
        if spinner is not None:
            spinner.set_running(bool(busy))

    def set_state(self, text: str, tone: str = "info") -> None:
        self.label.setText(str(text or ""))
        set_property(self, "tone", tone)
        self.setVisible(bool(str(text or "").strip()))


class EmptyState(QFrame):
    def __init__(
        self,
        title: str,
        subtitle: str = "",
        actions: Iterable[QPushButton] = (),
        glyph: str = "◇",
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.setObjectName("EmptyState")
        self.setMinimumHeight(230)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(30, 34, 30, 34)
        layout.setSpacing(8)
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        glyph_label = make_label(glyph, "Eyebrow")
        glyph_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        font = QFont(glyph_label.font())
        font.setPointSize(22)
        glyph_label.setFont(font)
        layout.addWidget(glyph_label)
        title_label = make_label(title, "EmptyTitle")
        title_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(title_label)
        if subtitle:
            sub = make_label(subtitle, "EmptyText", wrap=True)
            sub.setAlignment(Qt.AlignmentFlag.AlignCenter)
            layout.addWidget(sub)
        actions = list(actions)
        if actions:
            row = QHBoxLayout()
            row.setSpacing(8)
            row.setAlignment(Qt.AlignmentFlag.AlignCenter)
            row.addSpacing(6)
            for button in actions:
                row.addWidget(button)
            layout.addSpacing(8)
            layout.addLayout(row)


class ContourPanel(QWidget):
    """内容区底：WinUI Fluent Mica 风格的柔和层叠底（浅/深主题）。"""

    def __init__(self, mode: str = "light", parent: QWidget | None = None):
        super().__init__(parent)
        self._mode = mode
        self._tiles: dict[tuple[str, int, int], object] = {}
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)

    def set_mode(self, mode: str) -> None:
        self._mode = mode
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        from .theme import tokens

        t = tokens(self._mode)
        painter = QPainter(self)
        w = max(1, self.width())
        h = max(1, self.height())
        painter.fillRect(self.rect(), QColor(str(t["base"])))
        # Mica 风格：左上柔和提亮 → 底色，底部轻微层次。
        glow = QRadialGradient(w * 0.14, h * 0.02, max(w, h) * 0.92)
        tint = QColor(str(t["mica_tint"]))
        base = QColor(str(t["base"]))
        glow.setColorAt(0.0, tint)
        glow.setColorAt(0.48, tint)
        glow.setColorAt(1.0, base)
        painter.fillRect(self.rect(), glow)
        shade = QLinearGradient(0, h * 0.58, 0, h)
        shade.setColorAt(0.0, QColor(0, 0, 0, 0))
        bottom = QColor(str(t["mica_bottom"]))
        bottom.setAlpha(105 if self._mode == "light" else 120)
        shade.setColorAt(1.0, bottom)
        painter.fillRect(self.rect(), shade)
        painter.end()


def divider() -> QFrame:
    line = QFrame()
    line.setObjectName("Divider")
    line.setFrameShape(QFrame.Shape.NoFrame)
    line.setFixedHeight(1)
    return line


def hbox(*widgets: QWidget, spacing: int = 8, margins: tuple[int, int, int, int] = (0, 0, 0, 0)) -> QHBoxLayout:
    layout = QHBoxLayout()
    layout.setContentsMargins(*margins)
    layout.setSpacing(spacing)
    for widget in widgets:
        layout.addWidget(widget)
    return layout


def confirm_action(
    parent: QWidget,
    title: str,
    text: str,
    confirm_label: str = "确定",
    *,
    destructive: bool = False,
) -> bool:
    box = QMessageBox(parent)
    box.setWindowTitle(title)
    box.setIcon(QMessageBox.Icon.Warning if destructive else QMessageBox.Icon.Question)
    box.setText(text)
    cancel_button = box.addButton("取消", QMessageBox.ButtonRole.RejectRole)
    confirm_button = box.addButton(
        confirm_label,
        QMessageBox.ButtonRole.DestructiveRole if destructive else QMessageBox.ButtonRole.AcceptRole,
    )
    box.setDefaultButton(confirm_button if not destructive else cancel_button)
    box.exec()
    return box.clickedButton() is confirm_button


__all__ = [
    "ContourPanel",
    "ElidedLabel",
    "EmptyState",
    "NoticeBar",
    "PageHeader",
    "StatCard",
    "StatusBadge",
    "confirm_action",
    "divider",
    "hbox",
    "make_label",
    "set_property",
]
