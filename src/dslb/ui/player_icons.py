"""播放器功能图标（自绘线性/面性混合 24 网格图标，统一圆角线条，清晰易懂，不依赖 emoji/系统字体）。"""
from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QIcon, QPainter, QPainterPath, QPen, QPixmap

_CACHE: dict[tuple[str, str], QIcon] = {}
_SIZES = (24, 40)


def _draw_icon(name: str, color: str, size: int) -> QPixmap:
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.scale(size / 24.0, size / 24.0)
    c = QColor(color)
    pen = QPen(c)
    pen.setWidthF(1.8)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)

    if name == "play":
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(c)
        path = QPainterPath()
        path.moveTo(7.5, 4.5)
        path.lineTo(19.5, 12)
        path.lineTo(7.5, 19.5)
        path.closeSubpath()
        p.drawPath(path)
    elif name == "pause":
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(c)
        p.drawRoundedRect(QRectF(6.5, 5, 3.8, 14), 1.2, 1.2)
        p.drawRoundedRect(QRectF(13.7, 5, 3.8, 14), 1.2, 1.2)
    elif name == "prev":
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(c)
        p.drawRoundedRect(QRectF(4.2, 5, 2.2, 14), 1.0, 1.0)
        path = QPainterPath()
        path.moveTo(18.5, 5)
        path.lineTo(8.5, 12)
        path.lineTo(18.5, 19)
        path.closeSubpath()
        p.drawPath(path)
    elif name == "next":
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(c)
        p.drawRoundedRect(QRectF(17.6, 5, 2.2, 14), 1.0, 1.0)
        path = QPainterPath()
        path.moveTo(5.5, 5)
        path.lineTo(15.5, 12)
        path.lineTo(5.5, 19)
        path.closeSubpath()
        p.drawPath(path)
    elif name in ("volume", "muted"):
        p.setBrush(c)
        p.setPen(pen)
        path = QPainterPath()
        path.moveTo(3.5, 9.2)
        path.lineTo(7.4, 9.2)
        path.lineTo(12.2, 5.2)
        path.lineTo(12.2, 18.8)
        path.lineTo(7.4, 14.8)
        path.lineTo(3.5, 14.8)
        path.closeSubpath()
        p.drawPath(path)
        p.setBrush(Qt.BrushStyle.NoBrush)
        if name == "volume":
            p.drawArc(QRectF(11.0, 8.2, 6.0, 7.6), -55 * 16, 110 * 16)
            p.drawArc(QRectF(10.0, 5.2, 10.5, 13.6), -50 * 16, 100 * 16)
        else:
            p.drawLine(QPointF(15.5, 9.2), QPointF(20.5, 14.8))
            p.drawLine(QPointF(20.5, 9.2), QPointF(15.5, 14.8))
    elif name == "playlist":
        p.setPen(pen)
        p.drawLine(QPointF(4, 6.8), QPointF(14.2, 6.8))
        p.drawLine(QPointF(4, 12), QPointF(14.2, 12))
        p.drawLine(QPointF(4, 17.2), QPointF(14.2, 17.2))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(c)
        path = QPainterPath()
        path.moveTo(16.2, 7.8)
        path.lineTo(21.0, 10.6)
        path.lineTo(16.2, 13.4)
        path.closeSubpath()
        p.drawPath(path)
    elif name == "subtitles":
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(QRectF(2.8, 5.0, 18.4, 14.0), 2.2, 2.2)
        font = QFont("Bahnschrift", 8)
        font.setBold(True)
        p.setFont(font)
        p.setPen(c)
        p.drawText(QRectF(2.8, 5.0, 18.4, 14.0), int(Qt.AlignmentFlag.AlignCenter), "CC")
    elif name == "audio":
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(c)
        # 双八分音符（音轨）
        p.save()
        p.translate(6.6, 16.8)
        p.rotate(-18)
        p.drawEllipse(QRectF(-3.1, -2.2, 6.2, 4.4))
        p.restore()
        p.save()
        p.translate(16.0, 14.8)
        p.rotate(-18)
        p.drawEllipse(QRectF(-3.1, -2.2, 6.2, 4.4))
        p.restore()
        p.setPen(pen)
        p.drawLine(QPointF(9.2, 16.0), QPointF(9.2, 5.4))
        p.drawLine(QPointF(18.6, 14.0), QPointF(18.6, 3.4))
        p.drawLine(QPointF(9.2, 5.4), QPointF(18.6, 3.4))
        p.drawLine(QPointF(9.2, 8.2), QPointF(18.6, 6.2))
    elif name in ("aspect_fit", "aspect_fill"):
        p.drawRoundedRect(QRectF(2.8, 4.6, 18.4, 14.8), 1.8, 1.8)
        if name == "aspect_fit":
            p.drawRoundedRect(QRectF(6.0, 7.4, 12.0, 9.2), 1.0, 1.0)
        else:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(c)
            p.drawRoundedRect(QRectF(6.0, 7.4, 12.0, 9.2), 1.0, 1.0)
            p.setPen(QPen(QColor("#061022"), 1.0))
            for (x0, y0, x1, y1) in (
                (10.6, 12, 7.0, 8.4), (13.4, 12, 17.0, 8.4),
                (10.6, 12, 7.0, 15.6), (13.4, 12, 17.0, 15.6),
            ):
                p.drawLine(QPointF(x0, y0), QPointF(x1, y1))
    elif name == "settings":
        p.save()
        p.translate(12.0, 12.0)
        gear_pen = QPen(c)
        gear_pen.setWidthF(2.4)
        gear_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.setPen(gear_pen)
        for angle in range(0, 360, 45):
            p.save()
            p.rotate(angle)
            p.drawLine(QPointF(0, -9.4), QPointF(0, -6.3))
            p.restore()
        p.setPen(pen)
        p.drawEllipse(QRectF(-5.9, -5.9, 11.8, 11.8))
        p.drawEllipse(QRectF(-2.1, -2.1, 4.2, 4.2))
        p.restore()
    elif name in ("fullscreen", "exit_fullscreen"):
        if name == "fullscreen":
            paths = (
                ((4, 9), (4, 4), (9, 4)), ((15, 4), (20, 4), (20, 9)),
                ((20, 15), (20, 20), (15, 20)), ((9, 20), (4, 20), (4, 15)),
            )
        else:
            paths = (
                ((9, 4), (9, 9), (4, 9)), ((15, 4), (15, 9), (20, 9)),
                ((15, 20), (15, 15), (20, 15)), ((9, 20), (9, 15), (4, 15)),
            )
        for (a, b, cpt) in paths:
            p.drawLine(QPointF(*a), QPointF(*b))
            p.drawLine(QPointF(*b), QPointF(*cpt))
    elif name == "shuffle":
        # 两条交叉箭头
        pen2 = QPen(c)
        pen2.setWidthF(1.8)
        pen2.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen2.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen2)
        p.setBrush(Qt.BrushStyle.NoBrush)
        path1 = QPainterPath()
        path1.moveTo(3.5, 6.5)
        path1.cubicTo(8.0, 6.5, 10.0, 17.5, 15.0, 17.5)
        p.drawPath(path1)
        path2 = QPainterPath()
        path2.moveTo(3.5, 17.5)
        path2.cubicTo(8.0, 17.5, 10.0, 6.5, 15.0, 6.5)
        p.drawPath(path2)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(c)
        for (x, y, ang) in ((15.4, 6.5, 0), (15.4, 17.5, 0)):
            path = QPainterPath()
            path.moveTo(x + 4.2, y)
            path.lineTo(x, y - 3.0)
            path.lineTo(x, y + 3.0)
            path.closeSubpath()
            p.drawPath(path)
        p.setPen(pen2)
        p.drawLine(QPointF(4.0, 6.5), QPointF(6.0, 6.5))
        p.drawLine(QPointF(4.0, 17.5), QPointF(6.0, 17.5))
    elif name in ("repeat", "repeat_one"):
        # 环形循环双箭头 + 单曲循环的“1”
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawArc(QRectF(4.0, 5.5, 16.0, 13.0), 25 * 16, 140 * 16)
        p.drawArc(QRectF(4.0, 5.5, 16.0, 13.0), 205 * 16, 140 * 16)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(c)
        # 右上箭头
        path = QPainterPath()
        path.moveTo(20.2, 8.2)
        path.lineTo(16.3, 7.6)
        path.lineTo(18.6, 11.6)
        path.closeSubpath()
        p.drawPath(path)
        # 左下箭头
        path = QPainterPath()
        path.moveTo(3.8, 15.8)
        path.lineTo(7.7, 16.4)
        path.lineTo(5.4, 12.4)
        path.closeSubpath()
        p.drawPath(path)
        if name == "repeat_one":
            font = QFont("Bahnschrift", 8)
            font.setBold(True)
            p.setFont(font)
            p.setPen(c)
            p.drawText(QRectF(5.0, 5.0, 14.0, 14.0), int(Qt.AlignmentFlag.AlignCenter), "1")
    elif name in ("chevron_up", "chevron_down"):
        if name == "chevron_up":
            pts = ((5, 15), (12, 8), (19, 15))
        else:
            pts = ((5, 9), (12, 16), (19, 9))
        p.drawLine(QPointF(*pts[0]), QPointF(*pts[1]))
        p.drawLine(QPointF(*pts[1]), QPointF(*pts[2]))
    elif name in ("heart", "heart_filled"):
        path = QPainterPath()
        path.moveTo(12.0, 20.5)
        path.cubicTo(5.0, 15.8, 3.0, 12.0, 3.0, 8.7)
        path.cubicTo(3.0, 5.6, 5.2, 3.6, 8.0, 3.6)
        path.cubicTo(9.7, 3.6, 11.1, 4.6, 12.0, 6.0)
        path.cubicTo(12.9, 4.6, 14.3, 3.6, 16.0, 3.6)
        path.cubicTo(18.8, 3.6, 21.0, 5.6, 21.0, 8.7)
        path.cubicTo(21.0, 12.0, 19.0, 15.8, 12.0, 20.5)
        path.closeSubpath()
        if name == "heart_filled":
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(c)
            p.drawPath(path)
        else:
            p.setPen(pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPath(path)
    elif name == "order":
        # 顺序播放：三行列表 + 右向播放箭头
        p.setPen(pen)
        p.drawLine(QPointF(4.0, 6.0), QPointF(14.5, 6.0))
        p.drawLine(QPointF(4.0, 12.0), QPointF(12.5, 12.0))
        p.drawLine(QPointF(4.0, 18.0), QPointF(10.5, 18.0))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(c)
        path = QPainterPath()
        path.moveTo(14.0, 14.2)
        path.lineTo(20.5, 18.0)
        path.lineTo(14.0, 21.8)
        path.closeSubpath()
        p.drawPath(path)
    elif name == "equalizer":
        # 三根竖向推子，带圆形滑钮
        p.setPen(pen)
        for x, knob_y in ((6, 15), (12, 9), (18, 13)):
            p.drawLine(QPointF(x, 5), QPointF(x, 19))
            p.setBrush(c)
            p.setPen(Qt.PenStyle.NoPen)
            p.drawEllipse(QPointF(x, knob_y), 2.2, 2.2)
            p.setPen(pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
    else:
        p.drawEllipse(QRectF(5, 5, 14, 14))
    p.end()
    return pm


def player_icon(name: str, color: str = "#DCE8F8") -> QIcon:
    key = (name, color)
    cached = _CACHE.get(key)
    if cached is not None:
        return cached
    icon = QIcon()
    for size in _SIZES:
        icon.addPixmap(_draw_icon(name, color, size))
    _CACHE[key] = icon
    return icon
