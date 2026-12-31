"""图标：优先使用 Microsoft Fluent UI System Icons（MIT），缺字时回退自绘线条图标。"""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (
    QColor,
    QGuiApplication,
    QIcon,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QRawFont,
)

_FLUENT_CODEPOINTS: dict[str, int] = {
    "search": 63120,
    "add": 61706,
    "arrow_download": 61777,
    "arrow_clockwise": 61758,
    "play": 62982,
    "pause": 62882,
    "stop": 63275,
    "folder": 62489,
    "eye": 58867,
    "edit": 62430,
    "delete": 62285,
    "checkmark": 62101,
    "copy": 62252,
    "weather_sunny": 63650,
    "weather_moon": 63614,
    "arrow_left": 61788,
    "arrow_right": 61826,
    "library": 62675,
    "globe": 62555,
    "settings": 63146,
    "checkmark_circle": 62105,
    "cloud": 62181,
    "book": 63742,
    "open": 62851,
    "home": 62593,
    "more_horizontal": 59429,
    "save": 63104,
    "share": 63152,
    "link": 62693,
    "info": 62628,
    "warning": 63594,
    "error_circle": 62450,
    "dismiss": 62314,
    "document": 62329,
    "image": 62601,
    "video": 63565,
}

_ICON_ALIASES: dict[str, str] = {
    "plus": "add",
    "download": "arrow_download",
    "refresh": "arrow_clockwise",
    "trash": "delete",
    "check": "checkmark",
    "sun": "weather_sunny",
    "moon": "weather_moon",
    "back": "arrow_left",
    "next": "arrow_right",
    "completed": "checkmark_circle",
    "close": "dismiss",
}

_FONT_PATH = Path(__file__).resolve().parent / "assets" / "fluent-icons" / "FluentSystemIcons-Regular.ttf"
_RAW_FONT_STATE: dict[str, object] = {"raw": None, "failed": False}
_RAW_FONT_UNITS = 64


def _raw_font() -> QRawFont | None:
    raw = _RAW_FONT_STATE["raw"]
    if isinstance(raw, QRawFont):
        return raw
    if _RAW_FONT_STATE["failed"] or QGuiApplication.instance() is None:
        return None
    try:
        candidate = QRawFont(str(_FONT_PATH), _RAW_FONT_UNITS)
        if candidate.isValid():
            _RAW_FONT_STATE["raw"] = candidate
            return candidate
    except Exception:
        pass
    _RAW_FONT_STATE["failed"] = True
    return None


def _paint_fluent_glyph(
    painter: QPainter,
    code: int,
    color: str,
    *,
    cx: float,
    cy: float,
    glyph_height: float,
) -> bool:
    """用 QRawFont 的矢量字形路径绘制图标，不注册全局字体。"""
    raw = _raw_font()
    if raw is None:
        return False
    indexes = raw.glyphIndexesForString(chr(code))
    if not indexes:
        return False
    glyph = raw.pathForGlyph(indexes[0])
    if glyph.isEmpty():
        return False
    scale = float(glyph_height) / _RAW_FONT_UNITS
    painter.save()
    painter.translate(cx, cy)
    painter.scale(scale, scale)
    painter.translate(-_RAW_FONT_UNITS / 2, _RAW_FONT_UNITS / 2)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(color))
    painter.drawPath(glyph)
    painter.restore()
    return True


def fluent_pixmap(name: str, color: str, size: int) -> QPixmap | None:
    """按名称渲染 Fluent 字体图标；不可用时返回 None。"""
    key = _ICON_ALIASES.get(str(name), str(name))
    code = _FLUENT_CODEPOINTS.get(key)
    if not code:
        return None
    side = max(8, int(size) * 2)
    pix = QPixmap(side, side)
    pix.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pix)
    try:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        drawn = _paint_fluent_glyph(
            painter, code, color, cx=side / 2, cy=side / 2, glyph_height=side
        )
    finally:
        painter.end()
    if not drawn:
        return None
    return pix


def make_icon(name: str, color: str = "#0078D4", size: int = 16) -> QIcon:
    fluent = fluent_pixmap(name, color, size)
    if fluent is not None:
        return QIcon(fluent)
    # 回退：原程序化线条图标（约 1.7px 线宽）
    pix = QPixmap(size * 2, size * 2)
    pix.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.scale(2.0, 2.0)
    pen = QPen(QColor(color), 1.7)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    s = float(size)
    if name == "search":
        painter.drawEllipse(QPointF(s * 0.42, s * 0.42), s * 0.25, s * 0.25)
        painter.drawLine(QPointF(s * 0.62, s * 0.62), QPointF(s * 0.86, s * 0.86))
    elif name == "plus":
        painter.drawLine(QPointF(s * 0.5, s * 0.18), QPointF(s * 0.5, s * 0.82))
        painter.drawLine(QPointF(s * 0.18, s * 0.5), QPointF(s * 0.82, s * 0.5))
    elif name == "download":
        painter.drawLine(QPointF(s * 0.5, s * 0.12), QPointF(s * 0.5, s * 0.62))
        painter.drawLine(QPointF(s * 0.3, s * 0.44), QPointF(s * 0.5, s * 0.64))
        painter.drawLine(QPointF(s * 0.7, s * 0.44), QPointF(s * 0.5, s * 0.64))
        painter.drawLine(QPointF(s * 0.16, s * 0.82), QPointF(s * 0.84, s * 0.82))
    elif name == "refresh":
        painter.drawArc(QRectF(s * 0.2, s * 0.2, s * 0.6, s * 0.6), 40 * 16, 280 * 16)
        painter.drawLine(QPointF(s * 0.76, s * 0.18), QPointF(s * 0.79, s * 0.4))
        painter.drawLine(QPointF(s * 0.76, s * 0.18), QPointF(s * 0.56, s * 0.24))
    elif name == "play":
        path = QPainterPath()
        path.moveTo(s * 0.3, s * 0.18)
        path.lineTo(s * 0.82, s * 0.5)
        path.lineTo(s * 0.3, s * 0.82)
        path.closeSubpath()
        painter.drawPath(path)
    elif name == "pause":
        painter.drawLine(QPointF(s * 0.34, s * 0.22), QPointF(s * 0.34, s * 0.78))
        painter.drawLine(QPointF(s * 0.66, s * 0.22), QPointF(s * 0.66, s * 0.78))
    elif name == "stop":
        painter.drawRect(QRectF(s * 0.26, s * 0.26, s * 0.48, s * 0.48))
    elif name == "folder":
        path = QPainterPath()
        path.moveTo(s * 0.12, s * 0.3)
        path.lineTo(s * 0.4, s * 0.3)
        path.lineTo(s * 0.5, s * 0.4)
        path.lineTo(s * 0.88, s * 0.4)
        path.lineTo(s * 0.88, s * 0.8)
        path.lineTo(s * 0.12, s * 0.8)
        path.closeSubpath()
        painter.drawPath(path)
    elif name == "eye":
        path = QPainterPath()
        path.moveTo(s * 0.1, s * 0.5)
        path.quadTo(s * 0.5, s * 0.12, s * 0.9, s * 0.5)
        path.quadTo(s * 0.5, s * 0.88, s * 0.1, s * 0.5)
        painter.drawPath(path)
        painter.drawEllipse(QPointF(s * 0.5, s * 0.5), s * 0.12, s * 0.12)
    elif name == "edit":
        painter.drawLine(QPointF(s * 0.22, s * 0.78), QPointF(s * 0.3, s * 0.52))
        painter.drawLine(QPointF(s * 0.3, s * 0.52), QPointF(s * 0.7, s * 0.12))
        painter.drawLine(QPointF(s * 0.7, s * 0.12), QPointF(s * 0.88, s * 0.3))
        painter.drawLine(QPointF(s * 0.88, s * 0.3), QPointF(s * 0.48, s * 0.7))
        painter.drawLine(QPointF(s * 0.22, s * 0.78), QPointF(s * 0.48, s * 0.7))
    elif name == "trash":
        painter.drawLine(QPointF(s * 0.2, s * 0.3), QPointF(s * 0.8, s * 0.3))
        painter.drawLine(QPointF(s * 0.38, s * 0.3), QPointF(s * 0.42, s * 0.18))
        painter.drawLine(QPointF(s * 0.42, s * 0.18), QPointF(s * 0.58, s * 0.18))
        painter.drawLine(QPointF(s * 0.58, s * 0.18), QPointF(s * 0.62, s * 0.3))
        painter.drawRect(QRectF(s * 0.28, s * 0.3, s * 0.44, s * 0.56))
    elif name == "check":
        painter.drawLine(QPointF(s * 0.18, s * 0.52), QPointF(s * 0.42, s * 0.76))
        painter.drawLine(QPointF(s * 0.42, s * 0.76), QPointF(s * 0.84, s * 0.24))
    elif name == "copy":
        painter.drawRect(QRectF(s * 0.32, s * 0.32, s * 0.52, s * 0.54))
        painter.drawLine(QPointF(s * 0.2, s * 0.66), QPointF(s * 0.2, s * 0.16))
        painter.drawLine(QPointF(s * 0.2, s * 0.16), QPointF(s * 0.68, s * 0.16))
    elif name == "sun":
        painter.drawEllipse(QPointF(s * 0.5, s * 0.5), s * 0.17, s * 0.17)
        for dx, dy in ((0, -0.36), (0, 0.36), (-0.36, 0), (0.36, 0), (0.25, 0.25), (-0.25, -0.25), (0.25, -0.25), (-0.25, 0.25)):
            painter.drawLine(QPointF(s * 0.5 + dx * 0.85, s * 0.5 + dy * 0.85), QPointF(s * 0.5 + dx, s * 0.5 + dy))
    elif name == "moon":
        path = QPainterPath()
        path.moveTo(s * 0.66, s * 0.16)
        path.quadTo(s * 0.24, s * 0.3, s * 0.34, s * 0.6)
        path.quadTo(s * 0.44, s * 0.86, s * 0.82, s * 0.74)
        path.quadTo(s * 0.5, s * 0.62, s * 0.56, s * 0.38)
        path.quadTo(s * 0.6, s * 0.24, s * 0.66, s * 0.16)
        painter.drawPath(path)
    elif name == "back":
        painter.drawLine(QPointF(s * 0.62, s * 0.2), QPointF(s * 0.3, s * 0.5))
        painter.drawLine(QPointF(s * 0.3, s * 0.5), QPointF(s * 0.62, s * 0.8))
    elif name == "next":
        painter.drawLine(QPointF(s * 0.38, s * 0.2), QPointF(s * 0.7, s * 0.5))
        painter.drawLine(QPointF(s * 0.7, s * 0.5), QPointF(s * 0.38, s * 0.8))
    painter.end()
    return QIcon(pix)


def make_app_icon(size: int = 64) -> QIcon:
    pix = QPixmap(size, size)
    pix.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setPen(Qt.PenStyle.NoPen)
    radius = size * 0.22
    rect = QRectF(1, 1, size - 2, size - 2)
    grad = QLinearGradient(0, 0, size, size)
    grad.setColorAt(0.0, QColor("#1A91E8"))
    grad.setColorAt(1.0, QColor("#005A9E"))
    painter.setBrush(grad)
    painter.drawRoundedRect(rect, radius, radius)
    painter.setPen(QPen(QColor(255, 255, 255, 55), max(1.0, size / 48.0)))
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.drawRoundedRect(rect.adjusted(1, 1, -1, -1), radius - 1, radius - 1)
    code = _FLUENT_CODEPOINTS.get("arrow_download")
    drawn = False
    if code:
        drawn = _paint_fluent_glyph(
            painter, code, "#FFFFFF", cx=size / 2, cy=size / 2, glyph_height=size * 0.56
        )
    if not drawn:
        pen = QPen(QColor("#FFFFFF"), max(2.0, size / 14.0))
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        painter.drawLine(QPointF(size * 0.5, size * 0.24), QPointF(size * 0.5, size * 0.62))
        painter.drawLine(QPointF(size * 0.34, size * 0.48), QPointF(size * 0.5, size * 0.64))
        painter.drawLine(QPointF(size * 0.66, size * 0.48), QPointF(size * 0.5, size * 0.64))
        painter.drawLine(QPointF(size * 0.28, size * 0.78), QPointF(size * 0.72, size * 0.78))
    painter.end()
    return QIcon(pix)


__all__ = ["make_icon", "make_app_icon", "fluent_pixmap"]
