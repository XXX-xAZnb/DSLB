"""0.67.0：窄窗口响应式修复（设置预览/热播网格/顶栏）与智能视图返回资料库。"""
from __future__ import annotations

import pytest


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    yield app


def _new_window(vault):
    from dslb.config import AppConfig
    from dslb.ui.main_window import MainWindow

    w = MainWindow(
        vault,
        config=AppConfig(
            vault_root=str(vault.root), default_view="detail",
            auto_thumbnails=False, close_to_tray=False,
        ),
    )
    w.show()
    return w


def test_return_from_settings_to_continue_recent_and_favorites(qapp, vault):
    w = _new_window(vault)
    qapp.processEvents()
    try:
        # 继续播放进入设置后，再点同一个智能视图必须回到资料库页
        w.smart_sidebar.setCurrentRow(0)
        qapp.processEvents()
        assert w._current_workspace == "library" and w._smart_view == "continue"
        w._open_settings("general")
        qapp.processEvents()
        assert w._current_workspace == "settings"
        assert w.smart_sidebar.currentRow() == -1
        w.smart_sidebar.setCurrentRow(0)
        qapp.processEvents()
        assert w._current_workspace == "library" and w._smart_view == "continue"
        assert w._library_page.isVisible()

        # 最近加入 → 设置 → 点回最近加入
        w.smart_sidebar.setCurrentRow(1)
        qapp.processEvents()
        assert w._current_workspace == "library" and w._smart_view == "recent"
        w._open_settings("general")
        qapp.processEvents()
        assert w._current_workspace == "settings"
        w.smart_sidebar.setCurrentRow(1)
        qapp.processEvents()
        assert w._current_workspace == "library" and w._smart_view == "recent"

        # 收藏 → 设置 → 点回收藏
        w.smart_sidebar.setCurrentRow(2)
        qapp.processEvents()
        assert w._current_workspace == "library" and w._smart_view == "favorites"
        w._open_settings("general")
        qapp.processEvents()
        assert w._current_workspace == "settings"
        w.smart_sidebar.setCurrentRow(2)
        qapp.processEvents()
        assert w._current_workspace == "library" and w._smart_view == "favorites"
        assert w._library_page.isVisible()
    finally:
        w._quitting = True
        w.close()
        qapp.processEvents()


def test_settings_preview_widgets_fit_at_minimum_window_width(qapp, vault):
    from PySide6.QtCore import QPoint
    from PySide6.QtWidgets import QScrollArea

    w = _new_window(vault)
    w.resize(1000, 620)
    qapp.processEvents()
    try:
        w._open_settings("general")
        qapp.processEvents()
        page = w._settings_page
        page.icon_size_slider.setValue(320)
        page._flush_auto_persist()
        qapp.processEvents()
        tile = page.icon_preview_frame
        assert (tile.width(), tile.height()) == (320, 240)
        pos = tile.mapTo(page, QPoint(0, 0))
        assert pos.x() >= 0 and pos.x() + tile.width() <= page.width()
        for button in (page.btn_choose_bg, page.btn_lib_bg, page.btn_clear_bg):
            p = button.mapTo(page, QPoint(0, 0))
            assert p.x() >= 0 and p.x() + button.width() <= page.width(), button.text()
        scroll = page.findChild(QScrollArea, "settingsScroll")
        assert scroll is not None
        assert scroll.widget().minimumSizeHint().width() <= scroll.viewport().width() + 2
    finally:
        w._quitting = True
        w.close()
        qapp.processEvents()


def test_feed_grid_relayouts_columns_when_narrow(qapp):
    from PySide6.QtWidgets import QLabel

    from dslb.ui.downloader_module import _FeedGrid

    grid = _FeedGrid()
    cards = [QLabel(f"card-{i}") for i in range(5)]
    grid.set_cards(cards)
    grid.show()
    grid.resize(150, 400)
    qapp.processEvents()
    grid._relayout()
    qapp.processEvents()
    assert len({card.x() for card in cards}) == 1
    assert len({card.y() for card in cards}) == 5
    grid.resize(430, 400)
    qapp.processEvents()
    grid._relayout()
    qapp.processEvents()
    assert cards[0].y() == cards[1].y() and cards[0].x() != cards[1].x()
    assert cards[2].y() > cards[0].y()
    grid.deleteLater()
