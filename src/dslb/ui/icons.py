"""内容分类图标：墨蓝/夜间切角方块 + 字形 + 蓝色角标；「全部/本地资源库」为蓝色强调块。"""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QIcon, QPainter, QPixmap, QPolygonF

from .endfield import current_mode, tokens

KIND_GLYPHS: dict[str, str] = {
    "all": "全",
    "anime": "番",
    "movie": "影",
    "series": "剧",
    "home_video": "视",
    "photo": "照",
    "manga": "漫",
    "novel": "小",
    "book": "书",
    "music": "乐",
    "docs": "资",
}


class KindIconFactory:
    _cache: dict[tuple[str, str], QIcon] = {}

    @classmethod
    def clear_cache(cls) -> None:
        cls._cache.clear()

    @classmethod
    def icon(cls, kind: str) -> QIcon:
        key = kind or "docs"
        mode = current_mode()
        cached = cls._cache.get((key, mode))
        if cached is not None:
            return cached
        t = tokens(mode)
        if key == "all":
            bg, fg = t["accent"], t["accent_ink"]
        else:
            bg, fg = t["icon_bg"], t["icon_fg"]
        glyph = KIND_GLYPHS.get(key, "分" if str(key).startswith("custom_") else "?")
        icon = QIcon()
        for size in (32, 64, 256):
            pix = QPixmap(size, size)
            pix.fill(Qt.GlobalColor.transparent)
            p = QPainter(pix)
            p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            x0 = size * 0.03
            y1 = size * 0.97
            cut = size * 0.20
            poly = QPolygonF(
                [
                    QPointF(x0, x0),
                    QPointF(y1, x0),
                    QPointF(y1, y1 - cut),
                    QPointF(y1 - cut, y1),
                    QPointF(x0, y1),
                ]
            )
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(bg))
            p.drawPolygon(poly)
            if key != "all":
                p.setBrush(QColor(t["accent"]))
                bar = max(2.0, size * 0.105)
                p.drawRect(QRectF(x0, x0, bar, bar))
            p.setPen(QColor(fg))
            font = QFont("Microsoft YaHei UI")
            font.setPixelSize(int(size * 0.40))
            font.setBold(True)
            p.setFont(font)
            p.drawText(
                QRectF(0, cut * 0.25, size, size - cut * 0.55),
                int(Qt.AlignmentFlag.AlignCenter),
                glyph,
            )
            p.end()
            icon.addPixmap(pix)
        cls._cache[(key, mode)] = icon
        return icon


def icon_from_file(path: str | Path) -> QIcon | None:
    p = Path(path)
    if not p.exists():
        return None
    pix = QPixmap(str(p))
    if pix.isNull():
        return None
    return QIcon(pix)
