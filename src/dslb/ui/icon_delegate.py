"""图书/媒体库图标视图角标委托：照片/视频/音乐等用类别色点 + 类别名 + 右下媒体徽标区分。"""
from __future__ import annotations

from PySide6.QtCore import QPointF, QRect, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QPainter
from PySide6.QtWidgets import QApplication, QStyle, QStyleOptionViewItem, QStyledItemDelegate

from .models import progress_is_finished, progress_is_started, progress_percent

_VIDEO_KINDS = {"anime", "movie", "series", "home_video"}
_KIND_COLORS = {
    "photo": QColor("#22D3EE"),
    "music": QColor("#A78BFA"),
    "manga": QColor("#F59E0B"),
    "anime": QColor("#3B82F6"),
    "movie": QColor("#3B82F6"),
    "series": QColor("#3B82F6"),
    "home_video": QColor("#60A5FA"),
    "novel": QColor("#94A3B8"),
    "book": QColor("#94A3B8"),
    "docs": QColor("#94A3B8"),
}


def _fmt_duration(seconds: float) -> str:
    sec = int(max(0, seconds))
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


class LibraryIconDelegate(QStyledItemDelegate):
    """仅图标模式启用：在缩略图左上角画类别色点+类别名，右下角画媒体类型徽标。

    类似 Immich/Plex/Jellyfin 的角标做法：视频 ▶ 时长/集数、音乐 ♪ 格式/曲数、照片格式/张数。
    列表和详细视图关闭图标模式时直接走默认绘制，不影响原有行样式。
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.icon_mode = False
        # 0.32.1：进度只属于「继续观看、阅读、收听」智能视图；普通库/收藏/最近加入不画进度
        self.show_progress = False

    def _font(self) -> QFont:
        f = QFont("Microsoft YaHei UI")
        f.setPixelSize(11)
        f.setBold(True)
        return f

    def _chip_size(self, fm, text: str) -> tuple[float, float]:
        return fm.horizontalAdvance(text) + 24.0, fm.height() + 6.0

    def _draw_chip(self, painter: QPainter, fm, x: float, y: float, text: str, dot: QColor) -> tuple[float, float]:
        w, h = self._chip_size(fm, text)
        rect = QRectF(x, y, w, h)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(7, 13, 23, 214))
        painter.drawRoundedRect(rect, 3.0, 3.0)
        painter.setBrush(dot)
        painter.drawEllipse(QPointF(x + 8.5, y + h / 2.0), 2.8, 2.8)
        painter.setPen(QColor("#F2F7FF"))
        painter.drawText(rect.adjusted(14.0, 0.0, -4.0, 0.0), int(Qt.AlignmentFlag.AlignCenter), text)
        return w, h

    def _draw_progress_bar(self, painter: QPainter, rect: QRectF, pct: float, finished: bool) -> None:
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(7, 13, 23, 200))
        painter.drawRoundedRect(rect, 1.6, 1.6)
        ratio = 1.0 if finished else max(0.04, min(1.0, float(pct or 0.0) / 100.0))
        fill = QColor("#22C55E" if finished else "#60A5FA")
        painter.setBrush(fill)
        painter.drawRoundedRect(QRectF(rect.left(), rect.top(), max(2.0, rect.width() * ratio), rect.height()), 1.6, 1.6)
        painter.restore()

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index) -> None:
        super().paint(painter, option, index)
        row = index.data(Qt.ItemDataRole.UserRole)
        if not isinstance(row, dict) or not row:
            return
        favorite = bool(int(row.get("favorite") or 0))
        finished = progress_is_finished(row)
        started = progress_is_started(row)
        pct = progress_percent(row)
        if not self.icon_mode:
            return
        kind = str(row.get("kind") or "docs")
        label = str(row.get("_kind_label") or kind)
        media = row.get("_media") if isinstance(row.get("_media"), dict) else {}
        dot = _KIND_COLORS.get(kind, _KIND_COLORS["docs"])

        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        widget = opt.widget
        style = widget.style() if widget is not None else QApplication.style()
        try:
            icon_rect = style.subElementRect(QStyle.SubElement.SE_ItemViewItemDecoration, opt, widget)
        except Exception:
            icon_rect = QRect()
        if not icon_rect.isValid() or icon_rect.width() < 40 or icon_rect.height() < 30:
            deco = opt.decorationSize
            w = max(120, deco.width())
            h = max(90, deco.height())
            r = opt.rect
            icon_rect = QRect(
                r.x() + max(0, (r.width() - w) // 2),
                r.y() + 4,
                min(w, max(60, r.width())),
                min(h, max(50, r.height() - 20)),
            )
        # 限制徽标不超出条目矩形（图标可能比条目稍宽/高）
        clip = icon_rect.intersected(opt.rect) if opt.rect.isValid() else icon_rect
        if clip.width() < 30 or clip.height() < 24:
            clip = icon_rect

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setFont(self._font())
        fm = painter.fontMetrics()

        # 左上：类别色点 + 类别名（照片 / 番剧 / 电影 / 音乐 / 漫画 / 小说 / 资料…）
        self._draw_chip(painter, fm, clip.x() + 5.0, clip.y() + 5.0, label, dot)

        # 右下：媒体徽标
        bottom = ""
        if kind in _VIDEO_KINDS:
            count = int(media.get("video_count") or 0)
            duration = float(media.get("duration") or 0.0)
            if count > 1:
                unit = "集" if kind in ("anime", "series") else "个"
                bottom = f"▶ {count} {unit}"
            elif duration > 0:
                bottom = f"▶ {_fmt_duration(duration)}"
            else:
                bottom = "▶ 视频"
        elif kind == "music":
            count = int(media.get("audio_count") or 0)
            fmt = str(media.get("audio_format") or "")
            bottom = f"♪ {count} 首" if count > 1 else (f"♪ {fmt}" if fmt else "♪ 音乐")
        elif kind == "photo":
            count = int(media.get("image_count") or 0)
            fmt = str(media.get("image_format") or "")
            bottom = f"{count} 张" if count > 1 else (fmt or "照片")
        else:
            bottom = str(media.get("doc_format") or "")
        if bottom:
            w, h = self._chip_size(fm, bottom)
            x = clip.right() - w - 5.0
            y = clip.bottom() - h - 5.0
            x = max(0.0, x)
            y = max(0.0, y)
            self._draw_chip(painter, fm, x, y, bottom, dot)

        # 收藏星标始终显示（右上）；已看完角标与进度条仅在继续视图显示。
        status_text = ("★ " if favorite else "") + ("已看完" if (self.show_progress and finished) else "")
        if favorite or (self.show_progress and finished):
            status_color = QColor("#F59E0B") if favorite else QColor("#22C55E")
            w, h = self._chip_size(fm, status_text or "★")
            x = max(0.0, clip.right() - w - 5.0)
            y = clip.top() + 5.0
            self._draw_chip(painter, fm, x, y, status_text or "★", status_color)
        if self.show_progress and (started or finished):
            bar = QRectF(clip.left() + 8.0, clip.bottom() - 7.0, max(16.0, clip.width() - 16.0), 4.0)
            self._draw_progress_bar(painter, bar, pct, finished)
        painter.restore()
