"""界面居中：热播内容块/星期栏/海报行与资料库图标列在宽屏下对称居中。"""
from __future__ import annotations

import time

import pytest


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    yield app


def test_feed_content_and_rows_center_at_wide_width(qapp, vault, tmp_path):
    from PySide6.QtTest import QTest

    from dslb.ui.downloader_module import DownloaderModule, _FEED_BLOCK_MAX_WIDTH
    from dslb_downloader.core.paths import AppPaths
    from dslb_downloader.ui.runtime import Runtime

    runtime = Runtime(paths=AppPaths.from_home(tmp_path / "dl"), start_timer=False)
    page = DownloaderModule(
        str(vault.db_path), vault.root, runtime=runtime, auto_import=False
    )
    page.resize(1800, 1000)
    page.show()
    QTest.qWait(120)
    try:
        days = [
            {
                "weekday": wd,
                "items": [
                    {"title": f"测试番剧 {i:02d}", "score": 8.0, "air_date": "2026-10-01"}
                    for i in range(12 if wd == 3 else 2)
                ],
            }
            for wd in range(1, 8)
        ]
        page._set_feed_days(days, time.time())
        page._render_feed()
        page._set_feed_weekday(3)
        qapp.processEvents()
        QTest.qWait(180)
        qapp.processEvents()

        inner = page.feed_inner
        content = page.feed_content
        assert inner.width() <= _FEED_BLOCK_MAX_WIDTH
        left = inner.x()
        right = content.width() - (inner.x() + inner.width())
        assert abs(left - right) <= 2, (left, right, inner.width(), content.width())

        host = page.feed_weekday_host
        buttons = [page.feed_weekday_buttons[wd] for wd in range(1, 8)]
        pill_left = min(b.x() for b in buttons)
        pill_right = host.width() - max(b.x() + b.width() for b in buttons)
        assert abs(pill_left - pill_right) <= 2, (pill_left, pill_right)

        grid = page.feed_grid
        cards = grid._cards
        assert len(cards) == 12
        first_row = [c for c in cards if c.y() == cards[0].y()]
        second_row = [c for c in cards if c.y() == cards[-1].y()]
        assert len(first_row) == 8 and len(second_row) == 4
        row_left = min(c.x() for c in second_row)
        row_right = grid.width() - max(c.x() + c.width() for c in second_row)
        assert abs(row_left - row_right) <= 2, (row_left, row_right)
    finally:
        page.shutdown()
        page.close()
        qapp.processEvents()


def test_library_grid_columns_center_at_wide_window(qapp, vault):
    from PySide6.QtTest import QTest

    from dslb.config import AppConfig
    from dslb.ui.main_window import MainWindow

    for i in range(31):
        vault.catalog.create_item("movie", f"测试影片 {i:02d}", creator="tester")
    w = MainWindow(
        vault,
        config=AppConfig(
            vault_root=str(vault.root), default_view="icon", auto_thumbnails=False,
            close_to_tray=False, icon_size=176,
        ),
    )
    w.resize(2352, 1300)
    w.show()
    QTest.qWait(350)
    qapp.processEvents()
    try:
        lv = w.list_view
        model = lv.model()
        assert model.rowCount() == 31
        assert getattr(w, "_list_center_margin", 0) > 0
        rects = [lv.visualRect(model.index(i, 0)) for i in range(model.rowCount())]
        first_row = [r for r in rects if r.y() == rects[0].y()]
        assert len(first_row) >= 2
        # visualRect 是视口坐标；加上视口偏移与左右 viewportMargins 后按整个列表控件比较。
        vp_x = lv.viewport().geometry().x()
        left = vp_x + min(r.x() for r in first_row)
        right = lv.width() - (vp_x + max(r.x() + r.width() for r in first_row))
        assert abs(left - right) <= 2, (left, right, len(first_row))
    finally:
        w._quitting = True
        w.close()
        qapp.processEvents()


def test_feed_width_recovers_when_hidden_module_is_opened_first_time(qapp, vault):
    """首次启动：下载模块在后台隐藏创建并渲染热播，打开页面时不能沿用未布局的小宽度。"""
    from PySide6.QtTest import QTest

    from dslb.config import AppConfig
    from dslb.ui.main_window import MainWindow

    w = MainWindow(
        vault,
        config=AppConfig(
            vault_root=str(vault.root), default_view="detail", auto_thumbnails=False,
            close_to_tray=False,
        ),
    )
    w.resize(1302, 800)
    w.show()
    QTest.qWait(120)
    qapp.processEvents()
    try:
        page = w._ensure_downloader_page()
        assert page is not None and not page.isVisible()
        days = [
            {
                "weekday": wd,
                "items": [
                    {"title": f"首次热播 {i:02d}"}
                    for i in range(12 if wd == 3 else 2)
                ],
            }
            for wd in range(1, 8)
        ]
        page._set_feed_days(days, time.time())
        page._render_feed()
        page._set_feed_weekday(3)
        qapp.processEvents()
        QTest.qWait(50)
        qapp.processEvents()

        w._open_downloader_module()
        QTest.qWait(220)
        qapp.processEvents()
        assert page.isVisible()
        content_w = page.feed_content.width()
        assert content_w > 600
        inner = page.feed_inner
        assert inner.width() > 600, (inner.width(), content_w)
        left = inner.x()
        right = content_w - (inner.x() + inner.width())
        assert abs(left - right) <= 2, (left, right)
        cards = page.feed_grid._cards
        first_row = [c for c in cards if c.y() == cards[0].y()]
        assert len(first_row) > 1
    finally:
        w._quitting = True
        w.close()
        qapp.processEvents()
