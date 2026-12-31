"""轻量动画工具：淡入（对话框/视图切换）与自动清理，不阻塞交互。"""
from __future__ import annotations

from PySide6.QtCore import QAbstractAnimation, QEasingCurve, QEvent, QObject, QPropertyAnimation, QTimer
from PySide6.QtWidgets import QGraphicsOpacityEffect, QWidget


def play_fade_in(widget: QWidget, ms: int = 180, start: float = 0.0) -> QPropertyAnimation | None:
    try:
        old = getattr(widget, "_fade_anim", None)
        if old is not None and old.state() == QAbstractAnimation.State.Running:
            old.stop()
        effect = QGraphicsOpacityEffect(widget)
        effect.setOpacity(start)
        widget.setGraphicsEffect(effect)
        widget._fade_effect = effect
        anim = QPropertyAnimation(effect, b"opacity", widget)
        anim.setDuration(max(1, int(ms)))
        anim.setStartValue(float(start))
        anim.setEndValue(1.0)
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)

        def _done() -> None:
            try:
                if getattr(widget, "_fade_effect", None) is effect:
                    widget.setGraphicsEffect(None)
                    widget._fade_effect = None
                    widget._fade_anim = None
            except RuntimeError:
                pass

        anim.finished.connect(_done)
        widget._fade_anim = anim
        anim.start()
        return anim
    except RuntimeError:
        return None


class _FadeFilter(QObject):
    def __init__(self, widget: QWidget, ms: int):
        super().__init__()
        self._w = widget
        self._ms = ms

    def eventFilter(self, obj, event) -> bool:  # noqa: N802
        w = getattr(self, "_w", None)
        if w is not None and obj is w and event.type() == QEvent.Type.Show:
            QTimer.singleShot(0, self._start)
        return False

    def _start(self) -> None:
        try:
            widget = getattr(self, "_w", None)
            if widget is not None and widget.isVisible():
                play_fade_in(widget, self._ms, 0.0)
        except RuntimeError:
            pass


def install_fade_in(widget: QWidget, ms: int = 180) -> None:
    """在控件每次 Show 时播放一次淡入（已安装则不重复）。"""
    if getattr(widget, "_fade_filter", None) is not None:
        return
    flt = _FadeFilter(widget, ms)
    widget._fade_filter = flt
    widget.installEventFilter(flt)
