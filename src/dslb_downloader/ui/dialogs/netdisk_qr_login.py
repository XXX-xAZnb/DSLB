"""网盘扫码登录对话框（夸克 / 百度）。"""
from __future__ import annotations

from typing import Any

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QDialog, QHBoxLayout, QLabel, QPushButton, QVBoxLayout

from ...core.netdisk import NETDISK_PROVIDERS
from ..widgets import NoticeBar, make_label
from ..workers import run_async
from .bilibili_login import render_qr_pixmap

_APP_NAMES = {"quark": "夸克", "baidu": "百度"}


class NetdiskQrDialog(QDialog):
    logged_in = Signal(object)

    def __init__(self, runtime: Any, provider: str, parent=None):
        super().__init__(parent)
        self.runtime = runtime
        self.provider = str(provider or "").strip().lower()
        self._generation = 0
        self._polling = False
        self._finished_ok = False
        self._workers: set[Any] = set()
        label = NETDISK_PROVIDERS.get(self.provider, self.provider)
        app_name = _APP_NAMES.get(self.provider, label)
        self.setWindowTitle(f"{label}扫码登录")
        self.setModal(True)
        self.setMinimumWidth(400)
        self._timer = QTimer(self)
        self._timer.setInterval(1800)
        self._timer.timeout.connect(self._poll)

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 18)
        root.setSpacing(10)
        root.addWidget(make_label("网盘登录", "Eyebrow"))
        root.addWidget(make_label(f"{label}扫码登录", "PageTitle"))
        root.addWidget(
            make_label(
                f"使用{app_name}手机 App 扫描二维码并确认登录。登录成功后 Cookie 将用 Windows DPAPI 加密保存在本机，无需手动填写。",
                "Hint",
                wrap=True,
            )
        )
        self.qr_label = QLabel("正在获取二维码…")
        self.qr_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.qr_label.setFixedSize(280, 280)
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
        self.close_button = QPushButton("关闭")
        self.close_button.setObjectName("Secondary")
        self.close_button.clicked.connect(self.reject)
        row.addWidget(self.close_button)
        root.addLayout(row)

    def start(self) -> None:
        self._restart()

    def _spawn(self, fn, *, on_success=None, on_error=None, on_finished=None, args=()):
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
        self._finished_ok = False
        self.qr_label.clear()
        self.qr_label.setText("正在获取二维码…")
        self.status_label.setText(f"正在连接 {NETDISK_PROVIDERS.get(self.provider, self.provider)} 扫码服务…")
        self.notice.hide()
        self.refresh_button.setEnabled(False)
        self._spawn(
            self.runtime.netdisk_qr_start,
            on_success=lambda info: self._on_qr(generation, info),
            on_error=lambda message: self._on_error(generation, message),
            args=(self.provider,),
        )

    def _on_qr(self, generation: int, info: Any) -> None:
        if generation != self._generation:
            return
        url = str((info or {}).get("url") or "") if isinstance(info, dict) else ""
        image_bytes = (info or {}).get("image_bytes") if isinstance(info, dict) else None
        if not url and not image_bytes:
            self._on_error(generation, "登录接口未返回二维码")
            return
        try:
            if image_bytes:
                pixmap = QPixmap()
                if not pixmap.loadFromData(bytes(image_bytes)):
                    raise ValueError("二维码图片无法解码")
            else:
                pixmap = render_qr_pixmap(url)
        except Exception as exc:  # noqa: BLE001
            self._on_error(generation, f"生成二维码失败：{exc}")
            return
        self.qr_label.setPixmap(pixmap)
        app_name = _APP_NAMES.get(self.provider, self.provider)
        self.status_label.setText(f"等待扫码：请用{app_name}手机 App 扫描二维码")
        self.refresh_button.setEnabled(True)
        self._timer.start()

    def _poll(self) -> None:
        if self._polling or self._finished_ok or not self._timer.isActive():
            return
        self._polling = True
        generation = self._generation
        self._spawn(
            self.runtime.netdisk_qr_poll,
            on_success=lambda result: self._on_poll(generation, result),
            on_error=lambda message: self._on_error(generation, message),
            on_finished=lambda: setattr(self, "_polling", False),
        )

    def _on_poll(self, generation: int, result: Any) -> None:
        if generation != self._generation or self._finished_ok:
            return
        data = result if isinstance(result, dict) else {}
        status = str(data.get("status") or "")
        app_name = _APP_NAMES.get(self.provider, self.provider)
        if status == "pending":
            self.status_label.setText(f"等待扫码：请用{app_name}手机 App 扫描二维码")
        elif status == "scanned":
            self.status_label.setText("已扫描，请在手机上确认登录")
        elif status == "expired":
            self._timer.stop()
            self.qr_label.setText("二维码已过期")
            self.status_label.setText("二维码已过期，请点击「刷新二维码」")
        elif status == "success":
            self._finished_ok = True
            self._timer.stop()
            label = NETDISK_PROVIDERS.get(self.provider, self.provider)
            self.status_label.setText(f"{label}登录成功，凭据已加密保存")
            self.logged_in.emit({"provider": self.provider})
            self.accept()
        else:
            self._on_error(generation, str(data.get("message") or "登录状态异常"))

    def _on_error(self, generation: int, message: str) -> None:
        if generation != self._generation or self._finished_ok:
            return
        self._timer.stop()
        self.refresh_button.setEnabled(True)
        self.qr_label.setText("二维码不可用")
        self.notice.set_state(f"登录失败：{message}", "danger")
        self.notice.show()
        self.status_label.setText("未登录：可点击「刷新二维码」重试")

    def _stop(self) -> None:
        self._generation += 1
        self._timer.stop()
        self._polling = False
        if not self._finished_ok:
            try:
                self.runtime.netdisk_qr_cancel()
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


__all__ = ["NetdiskQrDialog"]
