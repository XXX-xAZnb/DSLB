"""资源站内置浏览器：独立持久登录态 + 站内下载自动入任务。"""
from __future__ import annotations

from typing import Any

from PySide6.QtCore import QUrl
from PySide6.QtWebEngineCore import QWebEnginePage
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWidgets import QApplication, QDialog, QHBoxLayout, QPushButton, QVBoxLayout

from ...core.netdisk import NETDISK_PROVIDERS, detect_netdisk_share_url
from ...core.redact import redact_text
from ..runtime import Runtime
from ..widgets import ElidedLabel, make_label


class _BrowserView(QWebEngineView):
    """单一浏览视图；新窗口请求由 _BrowserPage 接管为同视图跳转。"""

    def __init__(self, profile: Any, parent=None):
        super().__init__(parent)
        self._profile = profile

class _BrowserPage(QWebEnginePage):
    """把 target=_blank / window.open 链接留在当前浏览视图内打开，并保留后退历史。"""

    def __init__(self, profile: Any, view: QWebEngineView):
        super().__init__(profile, view)
        self._view = view
        self.newWindowRequested.connect(self._on_new_window_requested)

    def _on_new_window_requested(self, request: Any) -> None:
        try:
            url = request.requestedUrl()
        except Exception:
            return
        if url.isValid() and url.toString() not in ("", "about:blank"):
            self._view.load(url)


class SiteBrowserDialog(QDialog):
    _DEFAULT_STATUS = "登录状态会保存在本机；站内点击下载会自动加入下载任务，完成后自动生成交接清单。"

    def __init__(self, runtime: Runtime, site: dict[str, Any], parent=None):
        super().__init__(parent)
        self.runtime = runtime
        self.site = dict(site)
        self._closed = False
        self._current_url = str(self.site.get("url") or "")
        self._share_hint_active = False
        self.setWindowTitle(f"{self.site.get('name') or '资源站'} · 资源站")
        self.setModal(True)
        self.resize(1120, 800)
        self.setMinimumSize(820, 600)

        root = QVBoxLayout(self)
        root.setContentsMargins(12, 10, 12, 10)
        root.setSpacing(8)
        toolbar = QHBoxLayout()
        toolbar.setSpacing(6)
        for text, slot in (
            ("←", lambda: self.view.back()),
            ("→", lambda: self.view.forward()),
            ("刷新", lambda: self.view.reload()),
        ):
            button = QPushButton(text)
            button.setObjectName("Ghost")
            button.setFixedHeight(32)
            button.clicked.connect(slot)
            toolbar.addWidget(button)
        self.home_button = QPushButton("首页")
        self.home_button.setObjectName("Ghost")
        self.home_button.setFixedHeight(32)
        self.home_button.clicked.connect(self._go_home)
        toolbar.addWidget(self.home_button)
        toolbar.addSpacing(6)
        toolbar.addWidget(make_label(str(self.site.get("name") or "资源站"), "CardTitle"))
        self.url_label = ElidedLabel(str(self.site.get("url") or ""), mode=self._elide_mode())
        self.url_label.setObjectName("MonoMuted")
        self.url_label.setToolTip(str(self.site.get("url") or ""))
        toolbar.addWidget(self.url_label, 1)
        self.copy_url_button = QPushButton("复制链接")
        self.copy_url_button.setObjectName("Ghost")
        self.copy_url_button.setFixedHeight(32)
        self.copy_url_button.setEnabled(bool(self._current_url))
        self.copy_url_button.clicked.connect(self._copy_current_url)
        toolbar.addWidget(self.copy_url_button)
        root.addLayout(toolbar)

        self.profile = self.runtime.browser_profile(str(self.site.get("id") or ""))
        self.profile.downloadRequested.connect(self._on_download_requested)
        self.view = _BrowserView(self.profile, self)
        self.page = _BrowserPage(self.profile, self.view)
        self.view.setPage(self.page)
        self.view.urlChanged.connect(self._on_url_changed)
        root.addWidget(self.view, 1)

        bottom = QHBoxLayout()
        bottom.setSpacing(8)
        self.status_label = make_label(
            self._DEFAULT_STATUS,
            "Hint",
            wrap=True,
        )
        bottom.addWidget(self.status_label, 1)
        close = QPushButton("关闭")
        close.setObjectName("Secondary")
        close.clicked.connect(self.reject)
        bottom.addWidget(close)
        root.addLayout(bottom)

    @staticmethod
    def _elide_mode():
        from PySide6.QtCore import Qt

        return Qt.TextElideMode.ElideMiddle

    def _go_home(self) -> None:
        self.view.load(QUrl(str(self.site.get("url") or "")))

    def _on_url_changed(self, url: QUrl) -> None:
        text = url.toString()
        self._current_url = text
        self.url_label.setFullText(text)
        self.url_label.setToolTip(text)
        valid = bool(text) and text not in ("about:blank",)
        self.copy_url_button.setEnabled(valid)
        self.copy_url_button.setToolTip("复制当前网页链接")
        share = detect_netdisk_share_url(text)
        if share:
            provider = share[0]
            label = NETDISK_PROVIDERS.get(provider, provider)
            self._share_hint_active = True
            self.copy_url_button.setToolTip(f"复制{label}分享链接，粘贴到「网盘下载」打开")
            self.status_label.setText(
                f"已识别{label}分享链接：点击「复制链接」后到「网盘下载」粘贴（不会自动提交）"
            )
        elif self._share_hint_active:
            self._share_hint_active = False
            self.status_label.setText(self._DEFAULT_STATUS)

    def _copy_current_url(self) -> None:
        """复制当前页面完整 URL（跳转到网盘分享页后用于粘贴到网盘下载，保留 pwd 等参数）。"""
        text = str(self._current_url or "").strip()
        if not text or text == "about:blank":
            self.status_label.setText("当前没有可复制的链接")
            return
        QApplication.clipboard().setText(text)
        share = detect_netdisk_share_url(text)
        if share:
            label = NETDISK_PROVIDERS.get(share[0], share[0])
            self.status_label.setText(f"已复制{label}分享链接，可到「网盘下载」粘贴并打开分享")
        else:
            self.status_label.setText("已复制当前页面链接")

    def _on_download_requested(self, request: Any) -> None:
        if self._closed:
            try:
                request.cancel()
            except Exception:
                pass
            return
        try:
            task = self.runtime.accept_browser_download(self.site, request)
        except Exception as exc:  # noqa: BLE001
            try:
                request.cancel()
            except Exception:
                pass
            self.status_label.setText(f"下载接管失败：{redact_text(str(exc))[:180]}")
            return
        self.status_label.setText(
            f"已加入下载任务：{task.title}（完成后自动生成交接清单，可在下载页查看进度）"
        )

    def load_initial(self) -> None:
        self.view.load(QUrl(str(self.site.get("url") or "")))

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        if not self.view.url().isValid() or self.view.url().toString() in ("", "about:blank"):
            self.load_initial()

    def _disconnect_profile(self) -> None:
        try:
            self.profile.downloadRequested.disconnect(self._on_download_requested)
        except Exception:
            pass

    def reject(self) -> None:
        if not self._closed:
            self._closed = True
            self._disconnect_profile()
        super().reject()

    def accept(self) -> None:
        if not self._closed:
            self._closed = True
            self._disconnect_profile()
        super().accept()

    def closeEvent(self, event) -> None:  # noqa: N802
        if not self._closed:
            self._closed = True
            self._disconnect_profile()
        super().closeEvent(event)


__all__ = ["SiteBrowserDialog"]
