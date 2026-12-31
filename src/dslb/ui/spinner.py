"""轻量旋转加载指示器：纯 QPainter 绘制，不依赖图片资源。"""
from __future__ import annotations

from PySide6.QtCore import QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QWidget


class BusySpinner(QWidget):
    def __init__(self, size: int = 18, parent=None):
        super().__init__(parent)
        self._angle = 0
        self._running = False
        self._color: QColor | None = None
        self.setFixedSize(int(size), int(size))
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._timer = QTimer(self)
        self._timer.setInterval(33)
        self._timer.timeout.connect(self._tick)
        self.hide()

    def set_color(self, color) -> None:
        self._color = QColor(color) if color is not None else None
        self.update()

    def set_running(self, running: bool) -> None:
        running = bool(running)
        if running == self._running:
            return
        self._running = running
        if running:
            self.show()
            self._timer.start()
        else:
            self._timer.stop()
            self.hide()

    def is_running(self) -> bool:
        return self._running

    def _tick(self) -> None:
        self._angle = (self._angle + 12) % 360
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        color = self._color if self._color is not None else self.palette().highlight().color()
        pen = QPen(color, max(2.0, self.width() * 0.14))
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.setPen(pen)
        inset = pen.widthF() / 2.0 + 1.0
        rect = QRectF(self.rect()).adjusted(inset, inset, -inset, -inset)
        p.drawArc(rect, int((-self._angle) * 16), int(270 * 16))
        p.end()
