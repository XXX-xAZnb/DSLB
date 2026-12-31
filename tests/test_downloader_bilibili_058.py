"""0.58.0：下载订阅顶栏第四图标「B 站下载」及独立页（登录 / 搜索 / 链接解析）。"""
from __future__ import annotations

import time

import pytest
from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtTest import QTest


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    yield app


def _make_module(qapp, tmp_path):
    from dslb_downloader.core.paths import AppPaths
    from dslb_downloader.ui.runtime import Runtime
    from dslb.ui.downloader_module import DownloaderModule

    home = tmp_path / "dl"
    runtime = Runtime(paths=AppPaths.from_home(home), start_timer=False)
    page = DownloaderModule(str(tmp_path / "vault.db"), tmp_path / "vault", runtime=runtime, auto_import=False)
    page.resize(1160, 760)
    page.show()
    qapp.processEvents()
    return page, runtime, home


def _wait_until(qapp, predicate, timeout: float = 8.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        qapp.processEvents()
        QTest.qWait(20)
    return bool(predicate())


def _cleanup(page, qapp) -> None:
    page.shutdown()
    page.close()
    qapp.processEvents()


def test_bilibili_button_and_page_are_embedded(qapp, tmp_path):
    page, runtime, home = _make_module(qapp, tmp_path)
    try:
        assert page.bilibili_button.toolTip() == "B 站下载"
        assert not page.bilibili_button.icon().isNull()
        page.set_mode("queue")
        qapp.processEvents()
        assert page.bilibili_button.width() == 38 and page.bilibili_button.height() == 38
        page._open_bilibili_page()
        qapp.processEvents()
        assert page._mode == "subpage" and page._subpage_key == "bilibili"
        assert page.stack.currentWidget() is page.bilibili_page
        assert page.subpage_title.isVisible() and page.subpage_title.text() == "B 站下载"
        assert str(page.bilibili_button.property("active")).lower() == "true"
        assert page.bilibili_page.isVisible() and not page.bilibili_page.isModal()
        assert page.bilibili_page.results.isHidden()
        # 再点同一图标保持 B 站页；改由独立搜索按钮返回搜索
        page._open_bilibili_page()
        qapp.processEvents()
        assert page._mode == "subpage" and page._subpage_key == "bilibili"
        page.search_button.click()
        qapp.processEvents()
        assert page._mode == "search" and page.stack.currentWidget() is page.search_view
        # 子页状态下点下载任务进入队列
        page._open_bilibili_page()
        qapp.processEvents()
        page.mode_button.click()
        qapp.processEvents()
        assert page._mode == "queue" and page.stack.currentWidget() is page.queue_view
    finally:
        _cleanup(page, qapp)


def test_bilibili_page_extracts_keywords_and_links():
    from dslb_downloader.ui.pages.bilibili import bilibili_hit_from_url, extract_bilibili_target

    assert extract_bilibili_target("葬送的芙莉莲") == ""
    assert extract_bilibili_target("BV1xx411c7mD") == "https://www.bilibili.com/video/BV1xx411c7mD"
    assert extract_bilibili_target("av170001") == "https://www.bilibili.com/video/av170001"
    assert extract_bilibili_target("ep12345") == "https://www.bilibili.com/bangumi/play/ep12345"
    url = "https://www.bilibili.com/video/BV1xx411c7mD?p=2"
    assert extract_bilibili_target(url + " 复制链接") == url
    assert extract_bilibili_target("【测试】 https://b23.tv/abcDEF，") == "https://b23.tv/abcDEF"
    assert (
        extract_bilibili_target("www.bilibili.com/video/BV1xx411c7mD")
        == "https://www.bilibili.com/video/BV1xx411c7mD"
    )
    assert extract_bilibili_target("分享一个 BV1xx411c7mD 的视频") == "https://www.bilibili.com/video/BV1xx411c7mD"

    hit = bilibili_hit_from_url(url)
    assert hit.source == "bilibili" and hit.url == url
    assert hit.extra["provider"] == "bilibili"
    assert hit.extra["bili_type"] == "video" and hit.extra["target_kind"] == "home_video"
    bangumi = bilibili_hit_from_url("https://www.bilibili.com/bangumi/play/ep12345")
    assert bangumi.extra["bili_type"] == "bangumi" and bangumi.extra["target_kind"] == "anime"


def test_bilibili_page_keyword_search_only_uses_bilibili(qapp, tmp_path):
    from dslb_downloader.core.models import SearchHit, SearchReport
    from dslb_downloader.ui.pages.bilibili import _BilibiliResultsDialog

    page, runtime, home = _make_module(qapp, tmp_path)
    try:
        page._open_bilibili_page()
        qapp.processEvents()
        bili = page.bilibili_page
        assert isinstance(bili.results, _BilibiliResultsDialog)
        calls: list[tuple] = []
        hit = SearchHit(
            source="bilibili",
            kind="release",
            title="测试视频",
            url="https://www.bilibili.com/video/BV1xx411c7mD",
            author="UP主",
            extra={
                "provider": "bilibili",
                "bili_type": "video",
                "video_info": {"bvid": "BV1xx411c7mD", "author": "UP主"},
            },
        )

        def fake_search(keyword, sources=None, limit=12):
            calls.append((keyword, list(sources or []), limit))
            return SearchReport(keyword=keyword, hits=[hit], errors={})

        runtime.search = fake_search
        runtime.enrich_search_hit = lambda hit_: {"kind": "none", "message": ""}
        runtime.fetch_image_bytes = lambda *a, **k: b""
        bili.search_edit.setText("测试视频")
        bili._start_search()
        assert _wait_until(qapp, lambda: bool(calls) and bili.results._report is not None)
        assert calls == [("测试视频", ["bilibili"], 12)]
        assert bili.empty_label.isHidden() and not bili.results.isHidden()
        assert bili.status_label.text() == "共 1 条结果"
        # 结果卡片的下载请求通过页面信号透传（断开模块自带的下载槽，避免测试触发真实下载）
        emitted: list[dict] = []
        try:
            bili.download_requested.disconnect()
        except RuntimeError:
            pass
        bili.download_requested.connect(lambda payload: emitted.append(payload))
        bili.results._request_download(hit, "测试视频")
        assert emitted and emitted[0]["hit"] is hit
    finally:
        _cleanup(page, qapp)


def test_bilibili_page_url_paste_shows_choices_instead_of_auto_downloading(qapp, tmp_path):
    page, runtime, home = _make_module(qapp, tmp_path)
    try:
        calls: list = []

        def fake_download(hit, **kwargs):
            calls.append((hit, kwargs))
            return []

        runtime.download_bilibili_hit = fake_download
        runtime.enrich_search_hit = lambda hit_: {"kind": "none", "message": ""}
        runtime.fetch_image_bytes = lambda *a, **k: b""
        page._open_bilibili_page()
        qapp.processEvents()
        bili = page.bilibili_page
        url = "https://www.bilibili.com/video/BV1xx411c7mD?p=2"
        bili.search_edit.setText(url)
        bili._start_search()
        qapp.processEvents()
        # 粘贴链接不再自动建任务/切队列，而是先展示解析结果由用户选择
        assert calls == [] and page._mode == "subpage"
        assert page.stack.currentWidget() is bili
        assert not bili.results.isHidden()
        report = bili.results._report
        assert report is not None and len(report.hits) == 1
        hit = report.hits[0]
        assert hit.source == "bilibili" and hit.url == url
        assert hit.extra["bili_type"] == "video" and hit.extra["target_kind"] == "home_video"
        assert "选择要下载的内容" in bili.status_label.text()

        # 用户点击结果里的下载动作时才发请求，并附带页面上的清晰度/音质/仅音源选项
        emitted: list[dict] = []
        try:
            bili.download_requested.disconnect()
        except RuntimeError:
            pass
        bili.download_requested.connect(lambda payload: emitted.append(payload))
        bili.quality_combo.setCurrentIndex(bili.quality_combo.findData(720))
        bili.audio_quality_combo.setCurrentIndex(bili.audio_quality_combo.findData("132K"))
        bili.results._request_download(hit, url)
        assert emitted and emitted[-1]["hit"] is hit
        assert emitted[-1]["max_height"] == 720 and emitted[-1]["audio_quality"] == "132K"
        assert "audio_only" not in emitted[-1]
        bili.audio_only_check.setChecked(True)
        qapp.processEvents()
        assert not bili.quality_combo.isEnabled()
        bili.results._request_download(hit, url)
        assert emitted[-1]["audio_only"] is True
        assert "max_height" not in emitted[-1] and emitted[-1]["audio_quality"] == "132K"
        assert calls == [] and page._mode == "subpage"
    finally:
        _cleanup(page, qapp)


def test_bilibili_page_account_status_login_and_logout(qapp, tmp_path, monkeypatch):
    import dslb_downloader.ui.pages.bilibili as bili_mod

    page, runtime, home = _make_module(qapp, tmp_path)
    try:
        runtime.db.set_setting("bilibili_account", {"mid": 123, "uname": "测试UP"})
        page._open_bilibili_page()
        qapp.processEvents()
        bili = page.bilibili_page
        assert "测试UP" in bili.account_label.text()
        assert bili.account_button.text() == "退出登录"

        logout_calls: list[bool] = []

        def fake_logout():
            logout_calls.append(True)
            runtime.db.set_setting("bilibili_account", "")

        monkeypatch.setattr(runtime, "bilibili_logout", fake_logout)
        bili.account_button.click()
        qapp.processEvents()
        assert logout_calls == [True]
        assert bili.account_label.text() == "未登录" and bili.account_button.text() == "扫码登录"

        opened: dict = {}

        class _FakeLoginDialog(QObject):
            logged_in = Signal(object)

            def __init__(self, rt, parent=None):
                super().__init__()
                opened["runtime"] = rt

            def exec(self):
                opened["exec"] = True
                account = {"mid": 9, "uname": "新用户"}
                runtime.db.set_setting("bilibili_account", account)
                self.logged_in.emit(account)
                return 1

        monkeypatch.setattr(bili_mod, "BilibiliLoginDialog", _FakeLoginDialog)
        bili.account_button.click()
        qapp.processEvents()
        assert opened.get("exec") is True and opened.get("runtime") is runtime
        assert "新用户" in bili.account_label.text()
        assert bili.account_button.text() == "退出登录"
    finally:
        _cleanup(page, qapp)
