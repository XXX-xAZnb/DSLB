"""移动设备导入/导出对话框：显示二维码，手机扫码后在浏览器里上传或下载文件。"""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
)

from ..core.device_transfer import TransferSession
from .frameless_dialog import FramelessDialog


class _TransferBridge(QObject):
    """把 HTTP 线程的回调安全转成主线程信号。"""

    visited = Signal()
    uploaded = Signal(object)


class DeviceTransferDialog(FramelessDialog):
    def __init__(
        self,
        parent=None,
        *,
        mode: str,
        files: list[Path] | None = None,
        host: str | None = None,
        vault_root: Path | None = None,
    ):
        title = "通过移动设备导入" if mode == "import" else "导出到移动设备"
        super().__init__(
            parent, title=title, minimizable=False, maximizable=False, resizable=False
        )
        self._mode = mode
        self._closed = False
        self.uploaded_files: list[Path] = []
        upload_parent = None
        if vault_root is not None:
            # 上传/导出 ZIP 的临时文件放在 Vault 盘的 .vault/tmp，而不是系统 TEMP 盘。
            upload_parent = Path(vault_root).expanduser() / ".vault" / "tmp"
        self._bridge = _TransferBridge(self)
        self._bridge.visited.connect(self._on_visited)
        self._bridge.uploaded.connect(self._on_uploaded)
        self._session: TransferSession | None = None
        error = ""
        url = ""
        try:
            self._session = TransferSession(
                mode,
                files=files or [],
                host=host,
                upload_parent=upload_parent,
                on_visit=self._bridge.visited.emit,
                on_upload=self._bridge.uploaded.emit,
            )
            url = self._session.start()
        except OSError as exc:
            error = str(exc)
        self._url = url
        self._build_ui(title, url, error)

    # ------------------------------------------------------------------ build
    def _build_ui(self, title: str, url: str, error: str) -> None:
        root = QVBoxLayout()
        root.setContentsMargins(28, 16, 28, 22)
        root.setSpacing(10)

        self.qr_label = QLabel()
        self.qr_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.qr_label.setMinimumHeight(224)
        if url:
            from dslb_downloader.ui.dialogs.bilibili_login import render_qr_pixmap

            self.qr_label.setPixmap(render_qr_pixmap(url, pixel_size=224))
        else:
            self.qr_label.setText("无法生成二维码")
        root.addWidget(self.qr_label)

        self.url_label = QLabel(url or "")
        self.url_label.setObjectName("hintLabel")
        self.url_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.url_label.setWordWrap(True)
        self.url_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        self.url_label.setVisible(bool(url))
        root.addWidget(self.url_label)

        if self._mode == "import":
            hint = (
                "用手机扫描二维码，在页面里上传照片、视频或文档；在微信内打开若只能选照片/视频，"
                "请点右上角 ··· 选择在浏览器打开。"
            )
            action_text = "导入到资料库"
            cancel_text = "取消"
        else:
            hint = "用手机扫描二维码，在打开的页面里下载所选文件。"
            action_text = "关闭"
            cancel_text = "取消"
        self.hint_label = QLabel(hint)
        self.hint_label.setObjectName("hintLabel")
        self.hint_label.setWordWrap(True)
        root.addWidget(self.hint_label)

        if error:
            status_text = f"无法启动本地服务：{error}"
        elif self._mode == "import":
            status_text = "等待设备连接…"
        else:
            status_text = "等待设备连接…"
        self.status_label = QLabel(status_text)
        self.status_label.setWordWrap(True)
        root.addWidget(self.status_label)

        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        buttons.addStretch(1)
        self.btn_cancel = QPushButton(cancel_text)
        self.btn_cancel.setAutoDefault(False)
        self.btn_cancel.clicked.connect(self.reject)
        buttons.addWidget(self.btn_cancel)
        self.btn_primary = QPushButton(action_text)
        self.btn_primary.setObjectName("primaryButton")
        self.btn_primary.setAutoDefault(False)
        self.btn_primary.setEnabled(url != "" and self._mode != "import")
        self.btn_primary.clicked.connect(self.accept)
        if self._mode == "export":
            # 导出没有“完成”动作，只保留一个关闭按钮，避免重复入口。
            self.btn_cancel.hide()
        buttons.addWidget(self.btn_primary)
        root.addLayout(buttons)

        self.body_layout.addLayout(root)
        self.setMinimumWidth(380)

    # ---------------------------------------------------------------- updates
    def _on_visited(self) -> None:
        if self._closed:
            return
        if self._mode == "import":
            self.status_label.setText("设备已连接，等待选择并上传文件…")
        else:
            self.status_label.setText("设备已连接，可以开始下载文件。")

    def _on_uploaded(self, path) -> None:
        if self._closed:
            return
        self.uploaded_files.append(Path(path))
        count = len(self.uploaded_files)
        self.status_label.setText(f"已收到 {count} 个文件，点击「导入到资料库」继续。")
        self.btn_primary.setEnabled(True)

    # ---------------------------------------------------------------- closing
    def _shutdown(self, *, keep_upload_dir: bool) -> None:
        if self._closed:
            return
        self._closed = True
        session = self._session
        self._session = None
        if session is not None:
            session.stop()
            if not keep_upload_dir:
                session.cleanup_upload_dir()

    def done(self, result: int) -> None:  # noqa: D401
        accepted = int(result) == int(QDialog.DialogCode.Accepted)
        self._shutdown(keep_upload_dir=accepted and self._mode == "import")
        super().done(result)

    def closeEvent(self, event) -> None:  # noqa: N802
        if not self._closed:
            accepted = int(self.result()) == int(QDialog.DialogCode.Accepted)
            self._shutdown(keep_upload_dir=accepted and self._mode == "import")
        super().closeEvent(event)
