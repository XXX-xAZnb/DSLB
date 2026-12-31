"""0.53.0 极简顶栏 + Apple Music 式底栏与从底栏生长的音乐中心动效骨架。"""
from __future__ import annotations

from pathlib import Path

import pytest


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    yield app


def _make_window(tmp_path: Path, vault, monkeypatch):
    from dslb.config import AppConfig
    from dslb.ui import main_window as mw

    home = tmp_path / "dl-home"
    (home / "staging").mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("DSLB_DOWNLOADER_HOME", str(home))
    cfg = AppConfig(
        vault_root=str(vault.root),
        show_sidebar=True,
        auto_thumbnails=False,
        close_to_tray=False,
    )
    win = mw.MainWindow(vault, config=cfg)
    win.resize(1260, 800)
    win.show()
    return win


def test_top_bar_icon_only_and_collapsed_search(tmp_path, vault, qapp, monkeypatch):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    win = _make_window(tmp_path, vault, monkeypatch)
    qapp.processEvents()
    try:
        # 顶栏全部功能按钮纯图标：搜索、筛选、排序、升降序、视图、导入
        for name in ("btn_search", "btn_filter", "btn_sort", "btn_sort_order", "btn_view_mode", "btn_import_files"):
            btn = getattr(win, name)
            assert btn.text() == "", name
            assert not btn.icon().isNull(), name
            assert btn.isVisible(), name
        assert win.btn_import_files.width() == 36 and win.btn_import_files.height() == 36

        # 摘要文字不再显示；旧排序下拉仍在但隐藏（兼容内部与表头排序同步）
        assert not win.list_summary.isVisible()
        assert not win.sort_combo.isVisible()
        assert win.btn_sort.isVisible()

        # 搜索默认收起；点图标展开；再点收起
        assert not win.search_box.isVisible()
        assert not win._search_expanded
        win.btn_search.click()
        qapp.processEvents()
        assert win._search_expanded and win.search_box.isVisible()
        assert win.search_box.maximumWidth() == win.SEARCH_BOX_WIDTH
        assert win.btn_search.property("active") is True
        win.btn_search.click()
        qapp.processEvents()
        assert not win._search_expanded and not win.search_box.isVisible()

        # Ctrl+F 展开并聚焦；Esc 先清空关键词，再按一次收起
        win._focus_search()
        qapp.processEvents()
        assert win._search_expanded and win.search_box.isVisible() and win.search_box.hasFocus()
        win.search_box.setText("三体")
        qapp.processEvents()
        assert win.btn_search.property("active") is True
        QTest.keyClick(win.search_box, Qt.Key.Key_Escape)
        qapp.processEvents()
        assert win.search_box.text() == "" and win._search_expanded
        QTest.keyClick(win.search_box, Qt.Key.Key_Escape)
        qapp.processEvents()
        assert not win._search_expanded and not win.search_box.isVisible()

        # 筛选改为图标 + tooltip 计数 + active 属性
        win._filter_tags = ["旅行"]
        win._update_filter_ui()
        qapp.processEvents()
        assert win.btn_filter.text() == "" and win.btn_filter.property("active") is True
        assert "已启用 1 项" in win.btn_filter.toolTip()

        # 排序方向改图标：desc 属性表达升降序，文字为空
        win._set_library_sort("title", False)
        qapp.processEvents()
        assert win.sort_combo.currentData() == "title" and not win.sort_combo.isVisible()
        assert win.btn_sort_order.text() == "" and win.btn_sort_order.property("desc") is False
        win._toggle_sort_order()
        qapp.processEvents()
        assert win.btn_sort_order.property("desc") is True
        assert win.config.library_sort_desc is True
    finally:
        win._quitting = True
        win.close()
        qapp.processEvents()


def test_import_plus_icon_centered_in_cut_corner_button(qapp):
    from PySide6.QtCore import QSize

    from dslb.ui.app_icons import AppIcons
    from dslb.ui.endfield import CutCornerButton

    btn = CutCornerButton("", variant="primary", circle=True)
    btn.setFixedSize(36, 36)
    btn.setIcon(AppIcons.get("plus", "#FFFFFF"))
    btn.setIconSize(QSize(18, 18))
    btn.show()
    qapp.processEvents()
    try:
        img = btn.grab().toImage()
        xs: list[int] = []
        ys: list[int] = []
        for y in range(img.height()):
            for x in range(img.width()):
                c = img.pixelColor(x, y)
                if c.red() > 200 and c.green() > 200 and c.blue() > 200:
                    xs.append(x)
                    ys.append(y)
        assert xs and ys
        # 36×36 按钮像素中心为 17.5；纯图标（无文字）必须水平、垂直都居中
        cx = (min(xs) + max(xs)) / 2.0
        cy = (min(ys) + max(ys)) / 2.0
        assert abs(cx - 17.5) <= 1.0, (min(xs), max(xs))
        assert abs(cy - 17.5) <= 1.0, (min(ys), max(ys))
        # 圆形底：角落不是强调色底，顶部中点仍为强调色底
        corner = img.pixelColor(1, 1)
        top_mid = img.pixelColor(18, 1)
        assert corner != top_mid, (corner.getRgb(), top_mid.getRgb())
    finally:
        btn.close()
        qapp.processEvents()


def test_music_bar_geometry_and_overlay_grows_from_bottom(tmp_path, vault, qapp, monkeypatch):
    win = _make_window(tmp_path, vault, monkeypatch)
    qapp.processEvents()
    try:
        bar = win.music_bar
        # Apple Music 式更薄底栏，含封面小方块、信息、居中传输与右侧控制
        assert bar.height() == 56
        assert bar.art.objectName() == "musicBarArt" and bar.art.width() == 40
        for name in ("btn_prev", "btn_play", "btn_next", "btn_mode", "btn_favorite", "btn_mute", "volume", "btn_library"):
            assert hasattr(bar, name), name
        assert not hasattr(bar, "btn_expand")
        assert not hasattr(bar, "visualizer")
        assert bar.btn_library.text() == ""
        # 传输键必须相对底栏整体严格居中，且上一首/播放/下一首左右对称
        from PySide6.QtWidgets import QWidget

        center = bar.findChild(QWidget, "musicBarCenter")
        assert center is not None
        bar_cx = bar.width() / 2.0
        center_cx = center.mapTo(bar, center.rect().center()).x()
        assert abs(center_cx - bar_cx) <= 1.5
        play_cx = bar.btn_play.mapTo(bar, bar.btn_play.rect().center()).x()
        prev_cx = bar.btn_prev.mapTo(bar, bar.btn_prev.rect().center()).x()
        next_cx = bar.btn_next.mapTo(bar, bar.btn_next.rect().center()).x()
        assert prev_cx < play_cx < next_cx
        assert abs(play_cx - bar_cx) <= 1.5
        assert abs((play_cx - prev_cx) - (next_cx - play_cx)) <= 1.5

        bar_geom_before = bar.geometry()
        win.expand_music_overlay()
        qapp.processEvents()
        assert win._music_expanded and win.music_overlay.isVisible()
        assert bar.geometry() == bar_geom_before
        assert win.statusBar().isVisible()
        target = win._music_overlay_target_rect()
        assert target.isValid()
        assert win.music_overlay.geometry() == target
        # 展开起点：居中、更窄、仅 38px 高，且与目标底边对齐（从底栏向上生长）
        start = win._music_expand_start_rect(target)
        assert start.width() < target.width()
        assert start.height() == 38 < target.height()
        assert start.bottom() == target.bottom()
        assert abs(start.center().x() - target.center().x()) <= 1

        win.collapse_music_overlay()
        qapp.processEvents()
        assert not win._music_expanded and not win.music_overlay.isVisible()
        assert bar.geometry() == bar_geom_before
        assert win.statusBar().isVisible()
    finally:
        win._quitting = True
        win.close()
        qapp.processEvents()
