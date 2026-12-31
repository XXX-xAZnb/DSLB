"""应用内绘制的线性图标（不依赖外部图片资源）：统一 24 网格、圆头描边、正常/禁用态。"""
from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPen, QPixmap

_CACHE: dict[tuple[str, str], QIcon] = {}
_SIZES = (16, 20, 24, 32, 48, 64)


def _draw(name: str, color: str, size: int) -> QPixmap:
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.scale(size / 24.0, size / 24.0)
    pen = QPen(QColor(color))
    pen.setWidthF(1.8)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)

    if name == "search":
        p.drawEllipse(QRectF(3.2, 3.2, 11.2, 11.2))
        p.drawLine(QPointF(13.2, 13.2), QPointF(20.2, 20.2))
    elif name == "plus":
        p.drawLine(QPointF(12, 5), QPointF(12, 19))
        p.drawLine(QPointF(5, 12), QPointF(19, 12))
    elif name == "folder":
        path = QPainterPath()
        path.moveTo(3, 7)
        path.lineTo(8.2, 7)
        path.lineTo(10.6, 9.6)
        path.lineTo(21, 9.6)
        path.lineTo(21, 18.8)
        path.lineTo(3, 18.8)
        path.closeSubpath()
        p.drawPath(path)
    elif name == "folder_open":
        path = QPainterPath()
        path.moveTo(3, 7)
        path.lineTo(8.2, 7)
        path.lineTo(10.6, 9.6)
        path.lineTo(19.5, 9.6)
        path.lineTo(19.5, 13)
        path.moveTo(3, 7)
        path.lineTo(3, 18.8)
        path.lineTo(5.5, 18.8)
        path.lineTo(8, 13)
        path.lineTo(21.5, 13)
        path.lineTo(19.5, 18.8)
        p.drawPath(path)
    elif name == "settings":
        for y, kx in ((6.5, 9.0), (12.0, 15.0), (17.5, 7.5)):
            p.drawLine(QPointF(3, y), QPointF(kx - 2.7, y))
            p.drawLine(QPointF(kx + 2.7, y), QPointF(21, y))
            p.drawEllipse(QPointF(kx, y), 2.6, 2.6)
    elif name == "edit":
        path = QPainterPath()
        path.moveTo(4, 20)
        path.lineTo(5, 15.2)
        path.lineTo(15.8, 4.4)
        path.lineTo(19.6, 8.2)
        path.lineTo(8.8, 19)
        path.closeSubpath()
        p.drawPath(path)
        p.drawLine(QPointF(13.6, 6.6), QPointF(17.4, 10.4))
    elif name == "merge":
        p.drawEllipse(QPointF(5.2, 6.5), 2.2, 2.2)
        p.drawEllipse(QPointF(5.2, 17.5), 2.2, 2.2)
        p.drawLine(QPointF(7.2, 7.6), QPointF(12.0, 11.2))
        p.drawLine(QPointF(7.2, 16.4), QPointF(12.0, 12.8))
        p.drawLine(QPointF(12.0, 12), QPointF(20.0, 12))
        p.drawLine(QPointF(17.2, 9.2), QPointF(20.0, 12))
        p.drawLine(QPointF(17.2, 14.8), QPointF(20.0, 12))
    elif name == "trash":
        p.drawLine(QPointF(4.5, 7), QPointF(19.5, 7))
        p.drawLine(QPointF(9.5, 7), QPointF(9.5, 4.2))
        p.drawLine(QPointF(9.5, 4.2), QPointF(14.5, 4.2))
        p.drawLine(QPointF(14.5, 4.2), QPointF(14.5, 7))
        path = QPainterPath()
        path.moveTo(6.5, 7)
        path.lineTo(7.6, 20)
        path.lineTo(16.4, 20)
        path.lineTo(17.5, 7)
        p.drawPath(path)
        p.drawLine(QPointF(10.2, 10.5), QPointF(10.6, 16.5))
        p.drawLine(QPointF(13.8, 10.5), QPointF(13.4, 16.5))
    elif name == "grid":
        for x, y in ((3.5, 3.5), (13.5, 3.5), (3.5, 13.5), (13.5, 13.5)):
            p.drawRoundedRect(QRectF(x, y, 7, 7), 1.8, 1.8)
    elif name == "list":
        for y in (6.5, 12.0, 17.5):
            p.save()
            p.setBrush(QColor(color))
            p.setPen(Qt.PenStyle.NoPen)
            p.drawEllipse(QPointF(5.0, y), 1.3, 1.3)
            p.restore()
            p.drawLine(QPointF(9.0, y), QPointF(20.5, y))
    elif name == "detail":
        p.drawRoundedRect(QRectF(3.5, 4.2, 17.0, 15.6), 2.0, 2.0)
        p.drawLine(QPointF(3.5, 9.2), QPointF(20.5, 9.2))
        p.drawLine(QPointF(3.5, 14.4), QPointF(20.5, 14.4))
        p.drawLine(QPointF(10.0, 9.2), QPointF(10.0, 19.8))
    elif name == "refresh":
        path = QPainterPath()
        path.arcMoveTo(QRectF(4.5, 4.5, 15, 15), 55)
        path.arcTo(QRectF(4.5, 4.5, 15, 15), 55, 285)
        p.drawPath(path)
        p.drawLine(QPointF(15.6, 4.2), QPointF(19.2, 6.8))
        p.drawLine(QPointF(19.2, 6.8), QPointF(19.0, 3.0))
    elif name == "check":
        p.drawLine(QPointF(5, 12.5), QPointF(10, 17.5))
        p.drawLine(QPointF(10, 17.5), QPointF(19.5, 6.5))
    elif name == "close":
        p.drawLine(QPointF(6, 6), QPointF(18, 18))
        p.drawLine(QPointF(18, 6), QPointF(6, 18))
    elif name == "minimize":
        p.drawLine(QPointF(5.5, 12.5), QPointF(18.5, 12.5))
    elif name == "maximize":
        p.drawRect(QRectF(5.5, 5.5, 13.0, 13.0))
    elif name == "restore":
        p.drawRect(QRectF(8.0, 8.0, 10.5, 10.5))
        path = QPainterPath()
        path.moveTo(5.8, 15.8)
        path.lineTo(5.8, 5.8)
        path.lineTo(15.8, 5.8)
        path.lineTo(15.8, 7.8)
        p.drawPath(path)
    elif name == "download":
        p.drawLine(QPointF(12, 4), QPointF(12, 15))
        p.drawLine(QPointF(7.2, 10.4), QPointF(12, 15))
        p.drawLine(QPointF(16.8, 10.4), QPointF(12, 15))
        p.drawLine(QPointF(4.5, 19), QPointF(19.5, 19))
    elif name == "cloud":
        path = QPainterPath()
        path.moveTo(7.5, 18.0)
        path.cubicTo(4.2, 18.0, 2.5, 15.6, 2.5, 13.4)
        path.cubicTo(2.5, 10.9, 4.5, 9.1, 7.0, 9.1)
        path.cubicTo(7.7, 6.2, 10.2, 4.4, 13.2, 4.4)
        path.cubicTo(16.5, 4.4, 19.0, 6.7, 19.3, 9.7)
        path.cubicTo(20.8, 10.2, 22.0, 11.6, 22.0, 13.5)
        path.cubicTo(22.0, 16.0, 20.0, 18.0, 17.5, 18.0)
        path.closeSubpath()
        p.drawPath(path)
    elif name == "globe":
        p.drawEllipse(QRectF(3.2, 3.2, 17.6, 17.6))
        p.drawEllipse(QRectF(7.2, 3.2, 9.6, 17.6))
        p.drawLine(QPointF(3.2, 12.0), QPointF(20.8, 12.0))
        p.drawLine(QPointF(4.6, 7.4), QPointF(19.4, 7.4))
        p.drawLine(QPointF(4.6, 16.6), QPointF(19.4, 16.6))
    elif name == "bilibili":
        p.drawRoundedRect(QRectF(3.4, 7.0, 17.2, 11.4), 2.8, 2.8)
        p.drawLine(QPointF(8.0, 3.6), QPointF(10.9, 6.9))
        p.drawLine(QPointF(16.0, 3.6), QPointF(13.1, 6.9))
        path = QPainterPath()
        path.moveTo(10.3, 10.0)
        path.lineTo(15.2, 12.7)
        path.lineTo(10.3, 15.4)
        path.closeSubpath()
        p.drawPath(path)
    elif name == "more":
        p.save()
        p.setBrush(QColor(color))
        p.setPen(Qt.PenStyle.NoPen)
        for x in (6.0, 12.0, 18.0):
            p.drawEllipse(QPointF(x, 12), 1.6, 1.6)
        p.restore()
    elif name == "filter":
        p.drawLine(QPointF(4, 7), QPointF(20, 7))
        p.drawLine(QPointF(7, 12), QPointF(17, 12))
        p.drawLine(QPointF(10, 17), QPointF(14, 17))
    elif name == "sort":
        p.drawLine(QPointF(8, 18), QPointF(8, 6))
        p.drawLine(QPointF(5, 9), QPointF(8, 6))
        p.drawLine(QPointF(11, 9), QPointF(8, 6))
        p.drawLine(QPointF(16, 6), QPointF(16, 18))
        p.drawLine(QPointF(13, 15), QPointF(16, 18))
        p.drawLine(QPointF(19, 15), QPointF(16, 18))
    elif name == "sort_up":
        p.drawLine(QPointF(12, 19), QPointF(12, 5))
        p.drawLine(QPointF(6.5, 10.5), QPointF(12, 5))
        p.drawLine(QPointF(17.5, 10.5), QPointF(12, 5))
    elif name == "sort_down":
        p.drawLine(QPointF(12, 5), QPointF(12, 19))
        p.drawLine(QPointF(6.5, 13.5), QPointF(12, 19))
        p.drawLine(QPointF(17.5, 13.5), QPointF(12, 19))
    elif name == "back":
        p.drawLine(QPointF(14.5, 5.5), QPointF(8.0, 12.0))
        p.drawLine(QPointF(8.0, 12.0), QPointF(14.5, 18.5))
    elif name == "bookmark":
        path = QPainterPath()
        path.moveTo(6.5, 4.5)
        path.lineTo(17.5, 4.5)
        path.lineTo(17.5, 20.0)
        path.lineTo(12.0, 16.0)
        path.lineTo(6.5, 20.0)
        path.closeSubpath()
        p.drawPath(path)
    elif name == "note":
        p.drawRoundedRect(QRectF(5.0, 4.0, 14.0, 16.0), 2.0, 2.0)
        p.drawLine(QPointF(8.5, 9.0), QPointF(15.5, 9.0))
        p.drawLine(QPointF(8.5, 13.0), QPointF(15.5, 13.0))
        p.drawLine(QPointF(8.5, 17.0), QPointF(12.5, 17.0))
    elif name == "flag":
        p.drawLine(QPointF(6.0, 20.0), QPointF(6.0, 4.5))
        path = QPainterPath()
        path.moveTo(6.0, 5.2)
        path.lineTo(18.0, 5.2)
        path.lineTo(15.0, 9.2)
        path.lineTo(18.0, 13.2)
        path.lineTo(6.0, 13.2)
        p.drawPath(path)
    elif name == "fullscreen":
        p.drawLine(QPointF(4.5, 9.5), QPointF(4.5, 4.5))
        p.drawLine(QPointF(4.5, 4.5), QPointF(9.5, 4.5))
        p.drawLine(QPointF(14.5, 4.5), QPointF(19.5, 4.5))
        p.drawLine(QPointF(19.5, 4.5), QPointF(19.5, 9.5))
        p.drawLine(QPointF(19.5, 14.5), QPointF(19.5, 19.5))
        p.drawLine(QPointF(19.5, 19.5), QPointF(14.5, 19.5))
        p.drawLine(QPointF(9.5, 19.5), QPointF(4.5, 19.5))
        p.drawLine(QPointF(4.5, 19.5), QPointF(4.5, 14.5))
    elif name == "exit_fullscreen":
        p.drawLine(QPointF(9.5, 4.5), QPointF(9.5, 9.5))
        p.drawLine(QPointF(9.5, 9.5), QPointF(4.5, 9.5))
        p.drawLine(QPointF(14.5, 4.5), QPointF(14.5, 9.5))
        p.drawLine(QPointF(14.5, 9.5), QPointF(19.5, 9.5))
        p.drawLine(QPointF(19.5, 14.5), QPointF(14.5, 14.5))
        p.drawLine(QPointF(14.5, 14.5), QPointF(14.5, 19.5))
        p.drawLine(QPointF(4.5, 14.5), QPointF(9.5, 14.5))
        p.drawLine(QPointF(9.5, 14.5), QPointF(9.5, 19.5))
    p.end()
    return pm


class AppIcons:
    @classmethod
    def get(cls, name: str, color: str = "#475569") -> QIcon:
        key = (name, color)
        cached = _CACHE.get(key)
        if cached is not None:
            return cached
        icon = QIcon()
        for size in _SIZES:
            icon.addPixmap(_draw(name, color, size), QIcon.Mode.Normal, QIcon.State.Off)
            icon.addPixmap(_draw(name, "#cbd5e1", size), QIcon.Mode.Disabled, QIcon.State.Off)
            icon.addPixmap(_draw(name, color, size), QIcon.Mode.Active, QIcon.State.Off)
        _CACHE[key] = icon
        return icon
