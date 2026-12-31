"""侧栏导航：极简 Apple 风格入口栏（固定展开 176px，无分组标题/无计数/无图标轨）。"""
from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import QListWidget, QStyle, QStyledItemDelegate

from .endfield import tokens

ROLE_TITLE = Qt.ItemDataRole.UserRole + 10
ROLE_COUNT = Qt.ItemDataRole.UserRole + 20
ROLE_INDEX = Qt.ItemDataRole.UserRole + 30
ROLE_PARENT = Qt.ItemDataRole.UserRole + 40
ROLE_EXPANDED = Qt.ItemDataRole.UserRole + 50


class SidebarListWidget(QListWidget):
    """点击父行左侧箭头区折叠/展开分类；点击其它位置正常选择。"""

    toggleRequested = Signal()

    def mousePressEvent(self, event) -> None:  # noqa: N802
        pos = event.position().toPoint()
        idx = self.indexAt(pos)
        if idx.isValid():
            item = self.item(idx.row())
            if item is not None and bool(item.data(ROLE_PARENT)):
                rect = self.visualItemRect(item)
                if pos.x() - rect.x() <= 34:
                    self.toggleRequested.emit()
                    event.accept()
                    return
        super().mousePressEvent(event)


class SidebarDelegate(QStyledItemDelegate):
    ROW_PARENT = 36
    ROW_CHILD = 28

    def sizeHint(self, option, index) -> QSize:  # noqa: N802
        parent = bool(index.data(ROLE_PARENT))
        return QSize(160, self.ROW_PARENT if parent else self.ROW_CHILD)

    def paint(self, painter: QPainter, option, index) -> None:
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        t = tokens()
        rect = QRectF(option.rect)
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        hover = bool(option.state & QStyle.StateFlag.State_MouseOver)
        parent = bool(index.data(ROLE_PARENT))
        expanded = bool(index.data(ROLE_EXPANDED))
        accent = QColor(t["accent"])
        text_color = QColor(t["sidebar_text"])
        muted = QColor(t["sidebar_muted"])
        title = str(index.data(ROLE_TITLE) or index.data(Qt.ItemDataRole.DisplayRole) or "")
        if title.startswith("继续观看"):
            title = "继续播放"

        block = rect.adjusted(7, 2, -7, -2)
        painter.setPen(Qt.PenStyle.NoPen)
        if selected:
            painter.setBrush(QColor(t["accent_soft"]))
            painter.drawRoundedRect(block, 9, 9)
        elif hover:
            painter.setBrush(QColor(t["sidebar_hover"]))
            painter.drawRoundedRect(block, 9, 9)

        left = block.left() + 10.0
        if parent:
            cx = left + 4.0
            cy = block.center().y()
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(accent if selected else muted)
            if expanded:
                tri = QPolygonF([QPointF(cx - 3.5, cy - 2), QPointF(cx + 3.5, cy - 2), QPointF(cx, cy + 3)])
            else:
                tri = QPolygonF([QPointF(cx - 2, cy - 3.5), QPointF(cx + 3, cy), QPointF(cx - 2, cy + 3.5)])
            painter.drawPolygon(tri)
            left += 14.0

        font = QFont("Microsoft YaHei UI", 9)
        font.setPixelSize(13)
        font.setWeight(QFont.Weight.DemiBold if selected else QFont.Weight.Normal)
        painter.setFont(font)
        painter.setPen(accent if selected else text_color)
        text_rect = QRectF(left, block.top(), max(10.0, block.right() - left - 4.0), block.height())
        fm = QFontMetrics(font)
        elided = fm.elidedText(title, Qt.TextElideMode.ElideRight, int(text_rect.width()))
        painter.drawText(text_rect, int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft), elided)
        painter.restore()
