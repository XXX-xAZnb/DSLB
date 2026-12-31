"""0.69.15：资源站内置浏览器可复制当前链接并识别网盘分享页。"""
from __future__ import annotations

import pytest
from PySide6.QtCore import QObject, QUrl, Signal


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    yield app


def test_detect_netdisk_share_url_variants():
    from dslb_downloader.core.netdisk import detect_netdisk_share_url

    assert detect_netdisk_share_url("https://pan.quark.cn/s/abc_123?pwd=7x9k&entry=share") == (
        "quark", "https://pan.quark.cn/s/abc_123", "7x9k"
    )
    assert detect_netdisk_share_url("https://pan.baidu.com/s/1abcDEF?pwd=ab12") == (
        "baidu", "https://pan.baidu.com/s/1abcDEF", "ab12"
    )
    assert detect_netdisk_share_url("https://pan.baidu.com/share/init?surl=abcDEF") == (
        "baidu", "https://pan.baidu.com/s/1abcDEF", ""
    )
    assert detect_netdisk_share_url("https://pan.quark.cn/") is None
    assert detect_netdisk_share_url("https://pan.baidu.com/disk/home") is None
    assert detect_netdisk_share_url("https://evil.example/pan.quark.cn/s/abc") is None
    assert detect_netdisk_share_url("javascript:alert(1)") is None


def test_site_browser_copies_current_and_netdisk_share_url(qapp, monkeypatch):
    from PySide6.QtWidgets import QApplication, QWidget

    from dslb_downloader.ui.dialogs import site_browser as sb

    class _FakeProfile(QObject):
        downloadRequested = Signal(object)

    class _FakePage(QObject):
        def __init__(self, profile, view):
            super().__init__(view)

    class _FakeView(QWidget):
        urlChanged = Signal(QUrl)

        def __init__(self, profile, parent=None):
            super().__init__(parent)
            self._url = QUrl()

        def setPage(self, page):
            self._page = page

        def load(self, url):
            self._url = QUrl(url)
            self.urlChanged.emit(self._url)

        def url(self):
            return self._url

        def back(self):
            pass

        def forward(self):
            pass

        def reload(self):
            pass

    monkeypatch.setattr(sb, "QWebEngineView", _FakeView)
    monkeypatch.setattr(sb, "_BrowserView", _FakeView)
    monkeypatch.setattr(sb, "_BrowserPage", _FakePage)

    class _Runtime:
        def __init__(self):
            self.profile = _FakeProfile()

        def browser_profile(self, _site_id):
            return self.profile

    dlg = sb.SiteBrowserDialog(
        _Runtime(), {"id": "s1", "name": "资源站", "url": "https://example.com"}
    )
    try:
        dlg.show()
        qapp.processEvents()
        dlg.view.load(QUrl("https://example.com/page?x=1"))
        assert dlg.copy_url_button.isEnabled()
        dlg.copy_url_button.click()
        assert QApplication.clipboard().text() == "https://example.com/page?x=1"
        assert "已复制当前页面链接" in dlg.status_label.text()

        share_url = "https://pan.quark.cn/s/abc_123?pwd=7x9k"
        dlg.view.load(QUrl(share_url))
        assert "已识别夸克网盘分享链接" in dlg.status_label.text()
        assert "网盘下载" in dlg.copy_url_button.toolTip()
        dlg.copy_url_button.click()
        assert QApplication.clipboard().text() == share_url
        assert "已复制夸克网盘分享链接" in dlg.status_label.text()
    finally:
        dlg.close()
        qapp.processEvents()
