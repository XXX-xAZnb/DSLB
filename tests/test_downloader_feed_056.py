"""0.56.0 下载订阅首屏：居中搜索栏、三图标顶栏、Bangumi 热播信息流与点击转搜索。"""
from __future__ import annotations

import time
from pathlib import Path

import pytest
from PySide6.QtCore import Qt


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    yield app


def _fake_calendar():
    return [
        {
            "weekday": 1,
            "items": [
                {"id": "1001", "title": "周一热播番 A", "name": "Monday A", "cover_url": "", "score": 8.2, "air_date": "2026-10-05", "url": "https://bgm.tv/subject/1001"},
                {"id": "1002", "title": "周一热播番 B", "name": "Monday B", "cover_url": "", "score": 0.0, "air_date": "", "url": "https://bgm.tv/subject/1002"},
            ],
        },
        {
            "weekday": 2,
            "items": [
                {"id": "2001", "title": "周二热播番 C", "name": "Tuesday C", "cover_url": "", "score": 7.5, "air_date": "2026-07-01", "url": "https://bgm.tv/subject/2001"},
            ],
        },
    ]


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


def test_bangumi_calendar_normalize_and_cache_roundtrip(tmp_path):
    from dslb_downloader.core.bangumi_calendar import (
        load_calendar_cache,
        normalize_calendar,
        save_calendar_cache,
    )

    payload = [
        {
            "weekday": {"id": 2, "cn": "星期二"},
            "items": [
                {
                    "id": 42,
                    "name": "Original",
                    "name_cn": "中文标题",
                    "air_date": "2026-10-06",
                    "images": {"large": "http://lain.bgm.tv/pic/cover/l/x.jpg"},
                    "rating": {"score": 8.26},
                },
                {"id": 42, "name_cn": "重复条目"},
                {"id": 43, "name": "只有原名"},
                {"id": 44, "name_cn": ""},
            ],
        },
        {"weekday": {"id": 9}, "items": [{"id": 1, "name": "坏 weekday"}]},
    ]
    days = normalize_calendar(payload)
    assert len(days) == 1 and days[0]["weekday"] == 2
    items = days[0]["items"]
    assert [i["title"] for i in items] == ["中文标题", "只有原名"]
    assert items[0]["cover_url"] == "https://lain.bgm.tv/pic/cover/l/x.jpg"
    assert items[0]["score"] == 8.3 and items[0]["url"] == "https://bgm.tv/subject/42"

    cache = tmp_path / "cache" / "bangumi_calendar.json"
    save_calendar_cache(cache, days, 123.0)
    loaded, fetched_at = load_calendar_cache(cache)
    assert loaded == days and fetched_at == 123.0
    cache.write_text("not json", encoding="utf-8")
    assert load_calendar_cache(cache) == ([], 0.0)


def test_downloader_topbar_centered_three_icons_and_actions(qapp, tmp_path, monkeypatch):
    from PySide6.QtTest import QTest

    from dslb.ui.downloader_module import DownloaderModule

    page, runtime, home = _make_module(qapp, tmp_path)
    try:
        # 搜索栏相对整个模块居中
        sx = page.search_edit.mapTo(page, page.search_edit.rect().center()).x()
        assert abs(sx - page.width() / 2) <= 2.5, (sx, page.width())
        # 图标按钮：搜索 / 下载任务 / 网盘 / 资源站；… 不存在
        assert page.more_button.isHidden()
        for btn in (page.search_button, page.mode_button, page.netdisk_button, page.resources_button):
            assert btn.isVisible() and btn.width() == 38 and btn.height() == 38
            assert not btn.icon().isNull() and btn.toolTip()
        assert "搜索" == page.search_button.toolTip()
        assert "下载任务" == page.mode_button.toolTip()
        assert "网盘" in page.netdisk_button.toolTip()
        assert "资源站" in page.resources_button.toolTip()

        # 网盘按钮进入下载工作区内的独立网盘页面（不是弹窗）；再点保持当前页，用搜索按钮返回
        QTest.mouseClick(page.netdisk_button, Qt.MouseButton.LeftButton)
        qapp.processEvents()
        assert page._mode == "subpage" and page._subpage_key == "netdisk"
        assert page.stack.currentWidget() is page.netdisk_page
        assert page.subpage_title.isVisible() and page.subpage_title.text() == "网盘下载"
        assert not page.search_edit.isVisible() and page.netdisk_page._embedded is True
        QTest.mouseClick(page.netdisk_button, Qt.MouseButton.LeftButton)
        qapp.processEvents()
        assert page._mode == "subpage" and page._subpage_key == "netdisk"
        QTest.mouseClick(page.search_button, Qt.MouseButton.LeftButton)
        qapp.processEvents()
        assert page._mode == "search"
        # 资源站按钮进入下载工作区内的独立资源站页面（不再跳转设置）；再点保持当前页，搜索按钮返回
        QTest.mouseClick(page.resources_button, Qt.MouseButton.LeftButton)
        qapp.processEvents()
        assert page._mode == "subpage" and page._subpage_key == "resources"
        assert page.stack.currentWidget() is page.resource_sites_page
        assert page.subpage_title.isVisible() and page.subpage_title.text() == "资源站"
        QTest.mouseClick(page.resources_button, Qt.MouseButton.LeftButton)
        qapp.processEvents()
        assert page._mode == "subpage" and page._subpage_key == "resources"
        QTest.mouseClick(page.search_button, Qt.MouseButton.LeftButton)
        qapp.processEvents()
        assert page._mode == "search"

        # 下载任务按钮切队列：队列页保留新建订阅/手动添加下载，且不再有「…」
        from dslb.ui import downloader_module as dl_mod

        opened_wizard: dict = {}

        class FakeWizard:
            def __init__(self, runtime, parent=None, *, subscription=None, prefill=None):
                opened_wizard["subscription"] = subscription
                opened_wizard["runtime"] = runtime
                self.saved_subscription = None

            def exec(self):
                opened_wizard["exec"] = True
                return 0

        monkeypatch.setattr(dl_mod, "SubscriptionWizard", FakeWizard)
        calls: list[str] = []
        page._open_manual_download = lambda: calls.append("manual")
        QTest.mouseClick(page.mode_button, Qt.MouseButton.LeftButton)
        qapp.processEvents()
        assert page._mode == "queue" and page.mode_button.property("mode") == "queue"
        assert page.queue_title.isVisible() and not page.search_edit.isVisible()
        assert page.btn_new_subscription.isVisible() and page.btn_manual_download.isVisible()
        QTest.mouseClick(page.btn_new_subscription, Qt.MouseButton.LeftButton)
        qapp.processEvents()
        assert opened_wizard.get("exec") is True and opened_wizard.get("subscription") is None
        assert opened_wizard.get("runtime") is runtime
        QTest.mouseClick(page.btn_manual_download, Qt.MouseButton.LeftButton)
        assert calls == ["manual"]
        assert page.more_button.isHidden()
        # 再点下载任务按钮仍在队列；用独立搜索按钮回搜索，搜索栏仍居中
        QTest.mouseClick(page.mode_button, Qt.MouseButton.LeftButton)
        qapp.processEvents()
        assert page._mode == "queue"
        QTest.mouseClick(page.search_button, Qt.MouseButton.LeftButton)
        qapp.processEvents()
        assert page._mode == "search" and page.mode_button.property("mode") == "search"
        assert str(page.search_button.property("active")).lower() == "true"
        assert abs(page.search_edit.mapTo(page, page.search_edit.rect().center()).x() - page.width() / 2) <= 2.5
    finally:
        page.shutdown()
        page.close()
        qapp.processEvents()


def test_trending_feed_weekday_cards_click_search_and_cache_vault(qapp, tmp_path, monkeypatch):
    from PySide6.QtTest import QTest

    from dslb.ui.downloader_module import _FeedCard

    page, runtime, home = _make_module(qapp, tmp_path)
    try:
        days = _fake_calendar()
        page._set_feed_days(days, time.time())
        page._set_feed_weekday(1)
        page._render_feed()
        qapp.processEvents()
        assert page.feed_scroll.isVisible() and page.feed_grid.isVisible()
        assert len(page.feed_weekday_buttons) == 7
        assert page.feed_weekday_buttons[1].isChecked()
        assert "周一" in page.feed_day_title.text() and "2 部" in page.feed_day_count.text()
        cards = page.feed_grid.findChildren(_FeedCard)
        assert len(cards) == 2
        titles = [card.title_label.text() for card in cards]
        assert titles == ["周一热播番 A", "周一热播番 B"]
        assert "★ 8.2" in cards[0].meta_label.text()
        # 切到周二：只显示周二番剧
        page._set_feed_weekday(2)
        qapp.processEvents()
        cards = page.feed_grid.findChildren(_FeedCard)
        assert [card.title_label.text() for card in cards] == ["周二热播番 C"]
        page._set_feed_weekday(1)
        qapp.processEvents()
        cards = page.feed_grid.findChildren(_FeedCard)

        # 点击海报卡：转入搜索并填入番剧标题（结果页里可订阅/下载）
        searched: list[bool] = []
        monkeypatch.setattr(page, "_run_search", lambda: searched.append(True))
        QTest.mouseClick(cards[0], Qt.MouseButton.LeftButton)
        qapp.processEvents()
        assert searched == [True]
        assert page.search_edit.text() == "周一热播番 A"
        assert page.search_dialog.category == "anime"
        assert page.category_buttons["anime"].isChecked()

        # 缓存/封面目录都位于 Downloader 数据目录（DSLB 内嵌时为 Vault/.vault/downloader）
        assert page._feed_cache_path().is_relative_to(runtime.paths.home)
        assert page._feed_cover_cache_dir().is_relative_to(runtime.paths.home)
        assert runtime.paths.home == home
    finally:
        page.shutdown()
        page.close()
        qapp.processEvents()
