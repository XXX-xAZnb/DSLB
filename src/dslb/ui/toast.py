"""主窗口右下角轻提示（Toast）：从右侧滑入、停留后从右侧滑走，不阻塞鼠标操作。"""
from __future__ import annotations

from PySide6.QtCore import QEasingCurve, QPoint, QPropertyAnimation, QTimer, Qt
from PySide6.QtWidgets import QFrame, QGraphicsOpacityEffect, QHBoxLayout, QLabel


class Toast(QFrame):
    def __init__(self, parent, text: str, duration: int = 2800):
        super().__init__(parent)
        self.setObjectName("toast")
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(14, 8, 14, 8)
        layout.setSpacing(0)
        self.label = QLabel(text, self)
        self.label.setObjectName("toastLabel")
        self.label.setWordWrap(False)
        layout.addWidget(self.label)
        self.setMaximumWidth(340)
        self.adjustSize()
        if self.width() > 340:
            self.label.setWordWrap(True)
            self.label.setFixedWidth(300)
            self.adjustSize()

        self._effect = QGraphicsOpacityEffect(self)
        self._effect.setOpacity(0.0)
        self.setGraphicsEffect(self._effect)
        self._pos_anim: QPropertyAnimation | None = None
        self._op_anim: QPropertyAnimation | None = None
        self._fade_anim: QPropertyAnimation | None = None
        self._showing = True

        self.move(self._hidden_pos())
        self._animate_in()
        QTimer.singleShot(max(60, int(duration)), self._fade_out)

    def _target_pos(self) -> QPoint:
        parent = self.parentWidget()
        if parent is None:
            return self.pos()
        width = min(self.width(), max(180, parent.width() - 40))
        x = max(16, parent.width() - width - 18)
        # 底栏音乐条 + 状态栏之上；独立模块里则贴近其底部。
        reserve = 134 if parent.__class__.__name__ == "MainWindow" else 18
        y = max(16, parent.height() - self.height() - reserve)
        return QPoint(x, y)

    def _hidden_pos(self) -> QPoint:
        parent = self.parentWidget()
        target = self._target_pos()
        if parent is None:
            return target
        return QPoint(parent.width() + 12, target.y())

    def _animate_in(self) -> None:
        target = self._target_pos()
        self_move = self._hidden_pos()
        self.move(self_move)
        self._pos_anim = QPropertyAnimation(self, b"pos", self)
        self._pos_anim.setDuration(170)
        self._pos_anim.setStartValue(self_move)
        self._pos_anim.setEndValue(target)
        self._pos_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._pos_anim.start()
        self._op_anim = QPropertyAnimation(self._effect, b"opacity", self)
        self._op_anim.setDuration(170)
        self._op_anim.setStartValue(0.0)
        self._op_anim.setEndValue(1.0)
        self._op_anim.start()

    def _fade_out(self) -> None:
        if not self._showing:
            return
        self._showing = False
        try:
            out = self._hidden_pos()
            pos = QPropertyAnimation(self, b"pos", self)
            pos.setDuration(170)
            pos.setStartValue(self.pos())
            pos.setEndValue(out)
            pos.setEasingCurve(QEasingCurve.Type.InCubic)
            pos.start()
            self._pos_anim = pos
            fade = QPropertyAnimation(self._effect, b"opacity", self)
            fade.setDuration(170)
            fade.setStartValue(self._effect.opacity())
            fade.setEndValue(0.0)
            fade.setEasingCurve(QEasingCurve.Type.InCubic)
            fade.finished.connect(self._cleanup)
            self._fade_anim = fade
            fade.start()
        except RuntimeError:
            self._cleanup()

    def _cleanup(self) -> None:
        parent = self.parentWidget()
        if parent is not None and getattr(parent, "_toast", None) is self:
            parent._toast = None
        self.hide()
        self.deleteLater()


def show_toast(parent, text: str, duration: int = 2800) -> Toast | None:
    if parent is None or not parent.isVisible():
        return None
    old = getattr(parent, "_toast", None)
    if old is not None:
        try:
            old._showing = False
            old.hide()
            old.deleteLater()
        except RuntimeError:
            pass
    toast = Toast(parent, text, duration)
    parent._toast = toast
    toast.show()
    toast.raise_()
    return toast
