"""B站扫码登录对话框（0.10.0）。"""
from __future__ import annotations

from typing import Any

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QColor, QImage, QPainter, QPixmap
from PySide6.QtWidgets import QDialog, QHBoxLayout, QLabel, QPushButton, QVBoxLayout

from ..widgets import NoticeBar, make_label
from ..workers import run_async


def render_qr_pixmap(data: str, *, pixel_size: int = 240) -> QPixmap:
    """用 segno 生成二维码矩阵并绘制为 QPixmap（不依赖 Pillow）。"""
    import segno

    qr = segno.make(str(data or ""), error="m")
    matrix = [list(row) for row in qr.matrix]
    quiet = 4
    modules = len(matrix) + quiet * 2
    scale = max(1, int(pixel_size) // max(1, modules))
    side = modules * scale
    image = QImage(side, side, QImage.Format.Format_RGB32)
    image.fill(QColor("#FFFFFF"))
    painter = QPainter(image)
    try:
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#000000"))
        for y, row in enumerate(matrix):
            for x, value in enumerate(row):
                if value:
                    painter.drawRect(
                        (x + quiet) * scale, (y + quiet) * scale, scale, scale
                    )
    finally:
        painter.end()
    return QPixmap.fromImage(image)


class BilibiliLoginDialog(QDialog):
    logged_in = Signal(object)

    def __init__(self, runtime: Any, parent=None):
        super().__init__(parent)
        self.runtime = runtime
        self._generation = 0
        self._polling = False
        self._finished_ok = False
        self._workers: set[Any] = set()
        self.setWindowTitle("B站扫码登录")
        self.setModal(True)
        self.setMinimumWidth(380)
        self._timer = QTimer(self)
        self._timer.setInterval(1800)
        self._timer.timeout.connect(self._poll)

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 18)
        root.setSpacing(10)
        root.addWidget(make_label("B 站登录", "Eyebrow"))
        root.addWidget(make_label("B站扫码登录", "PageTitle"))
        root.addWidget(
            make_label(
                "使用 B站 手机客户端扫描二维码并确认登录。登录 Cookie 仅加密保存在本机，不用手动填写。",
                "Hint",
                wrap=True,
            )
        )
        self.qr_label = QLabel("正在获取二维码…")
        self.qr_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.qr_label.setFixedSize(270, 270)
        root.addWidget(self.qr_label, 0, Qt.AlignmentFlag.AlignHCenter)
        self.status_label = make_label("", "CardMeta", wrap=True)
        self.status_label.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        root.addWidget(self.status_label)
        self.notice = NoticeBar("", "info")
        self.notice.hide()
        root.addWidget(self.notice)

        row = QHBoxLayout()
        row.setSpacing(8)
        self.refresh_button = QPushButton("刷新二维码")
        self.refresh_button.setObjectName("Secondary")
        self.refresh_button.clicked.connect(self._restart)
        row.addWidget(self.refresh_button)
        row.addStretch(1)
        close = QPushButton("关闭")
        close.setObjectName("Secondary")
        close.clicked.connect(self.reject)
        row.addWidget(close)
        root.addLayout(row)

    # ------------------------------------------------------------------ 流程

    def start(self) -> None:
        self._restart()

    def _spawn(
        self,
        fn,
        *,
        on_success=None,
        on_error=None,
        on_finished=None,
        args=(),
    ):
        """保留后台 Worker 引用直到 finished，避免嵌套闭包回调被 GC 丢失。"""
        holder: dict[str, Any] = {}

        def cleanup() -> None:
            worker = holder.get("worker")
            if worker is not None:
                self._workers.discard(worker)
            if on_finished is not None:
                on_finished()

        worker = run_async(
            fn,
            on_success=on_success,
            on_error=on_error,
            on_finished=cleanup,
            args=tuple(args or ()),
        )
        holder["worker"] = worker
        if worker is not None:
            self._workers.add(worker)
        return worker

    def _restart(self) -> None:
        self._generation += 1
        generation = self._generation
        self._timer.stop()
        self._polling = False
        self.qr_label.setText("正在获取二维码…")
        self.status_label.setText("正在连接 B站 登录服务…")
        self.notice.hide()
        self.refresh_button.setEnabled(False)
        self._spawn(
            self.runtime.bilibili_login_start,
            on_success=lambda info: self._on_qr(generation, info),
            on_error=lambda message: self._on_error(generation, message),
        )

    def _on_qr(self, generation: int, info: Any) -> None:
        if generation != self._generation:
            return
        url = str((info or {}).get("url") or "") if isinstance(info, dict) else ""
        if not url:
            self._on_error(generation, "登录接口未返回二维码")
            return
        try:
            pixmap = render_qr_pixmap(url)
        except Exception as exc:  # noqa: BLE001
            self._on_error(generation, f"生成二维码失败：{exc}")
            return
        self.qr_label.setPixmap(pixmap)
        self.status_label.setText("等待扫码：请用 B站 手机客户端扫描二维码")
        self.refresh_button.setEnabled(True)
        self._timer.start()

    def _poll(self) -> None:
        if self._polling or self._finished_ok or not self._timer.isActive():
            return
        self._polling = True
        generation = self._generation
        self._spawn(
            self.runtime.bilibili_login_poll,
            on_success=lambda result: self._on_poll(generation, result),
            on_error=lambda message: self._on_error(generation, message),
            on_finished=lambda: setattr(self, "_polling", False),
        )

    def _on_poll(self, generation: int, result: Any) -> None:
        if generation != self._generation:
            return
        data = result if isinstance(result, dict) else {}
        status = str(data.get("status") or "")
        if status == "pending":
            self.status_label.setText("等待扫码：请用 B站 手机客户端扫描二维码")
        elif status == "scanned":
            self.status_label.setText("已扫描，请在手机上确认登录")
        elif status == "expired":
            self._timer.stop()
            self.qr_label.setText("二维码已过期")
            self.status_label.setText("二维码已过期，请点击「刷新二维码」")
        elif status == "success":
            self._finished_ok = True
            self._timer.stop()
            account = data.get("account") if isinstance(data.get("account"), dict) else {}
            name = str(account.get("uname") or "B站用户")
            self.status_label.setText(f"登录成功：{name}")
            self.logged_in.emit(account)
            self.accept()
        else:
            self._on_error(generation, str(data.get("message") or "登录状态异常"))

    def _on_error(self, generation: int, message: str) -> None:
        if generation != self._generation or self._finished_ok:
            return
        self._timer.stop()
        self.refresh_button.setEnabled(True)
        self.notice.set_state(f"登录失败：{message}", "danger")
        self.notice.show()
        self.status_label.setText("未登录：可点击「刷新二维码」重试")

    def _stop(self) -> None:
        self._generation += 1
        self._timer.stop()
        self._polling = False
        if not self._finished_ok:
            try:
                self.runtime.bilibili_login_cancel()
            except Exception:
                pass

    def closeEvent(self, event) -> None:  # noqa: N802
        self._stop()
        super().closeEvent(event)

    def reject(self) -> None:
        self._stop()
        super().reject()

    def accept(self) -> None:
        self._timer.stop()
        super().accept()


__all__ = ["BilibiliLoginDialog", "render_qr_pixmap"]
