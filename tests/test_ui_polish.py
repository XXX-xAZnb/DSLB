from pathlib import Path

import pytest
from PIL import Image


def _png(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (180, 120), (40, 120, 200)).save(path)
    return path


def _import_photo(catalog, root, title="美化测试照片"):
    from dslb.core.drafts import ItemDraft
    from dslb.core.importer import ImportService

    p = _png(Path(root).parent / "src_polish.png")
    rep = ImportService(catalog, root).import_drafts(
        [ItemDraft(title=title, kind="photo", tags=["旅行"], files=[(p, p.name)])]
    )
    assert not rep.errors
    return rep.item_ids[0]


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    yield app


def test_drawn_icons_exist(qapp):
    from PySide6.QtGui import QIcon

    from dslb.ui.app_icons import AppIcons
    from dslb.ui.icons import KindIconFactory

    for name in ("search", "folder", "folder_open", "plus", "settings", "edit", "merge", "trash", "grid", "list", "detail", "refresh", "close", "minimize", "maximize", "restore"):
        icon = AppIcons.get(name, "#475569")
        assert not icon.isNull(), name
        assert not icon.pixmap(24, 24).isNull()
        assert not icon.pixmap(24, 24, QIcon.Mode.Disabled).isNull()
    assert not KindIconFactory.icon("all").isNull()
    assert not KindIconFactory.icon("photo").isNull()


def test_endfield_archive_group_rail_and_about(qapp, vault, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QLabel, QMessageBox, QWidget

    from dslb.ui.about_dialog import AboutDialog
    from dslb.ui.endfield import CutCornerButton
    from dslb.ui.main_window import MainWindow
    from dslb.ui.sidebar import ROLE_EXPANDED, ROLE_INDEX, ROLE_PARENT, ROLE_TITLE

    monkeypatch.setenv("DSLB_HOME", str(tmp_path / "home"))
    _import_photo(vault.catalog, vault.root, "分组测试照片")
    w = MainWindow(vault)
    w.show()
    qapp.processEvents()
    try:
        # 无顶部菜单栏；分类收在「本地资源库」父项下，带两位编号
        assert not w.menuBar().isVisible()
        assert w.sidebar.item(0).data(ROLE_PARENT) is True
        assert w.sidebar.item(0).data(ROLE_INDEX) == "00"
        assert w.sidebar.item(1).data(ROLE_PARENT) is False
        assert w.sidebar.item(1).data(ROLE_INDEX) == "01"
        assert w.sidebar.item(5).data(ROLE_INDEX) == "05"
        assert w.sidebar.item(5).data(ROLE_TITLE) == "照片"
        # 0.30.1：本地资源库默认收起（智能视图仍在分类上方）
        assert w._archive_collapsed is True
        assert w.sidebar.item(0).data(ROLE_EXPANDED) is False
        assert w.sidebar.isRowHidden(1) and w.sidebar.isRowHidden(10)
        assert isinstance(w.btn_import_files, CutCornerButton)
        assert isinstance(w.empty_btn_files, CutCornerButton)

        # 折叠 / 展开本地资源库
        h_collapsed = w.sidebar.height()
        assert h_collapsed == 36 + 2
        w._toggle_archive_group()
        qapp.processEvents()
        assert w._archive_collapsed is False
        assert not w.sidebar.isRowHidden(1) and not w.sidebar.isRowHidden(10)
        assert w.sidebar.item(0).data(ROLE_EXPANDED) is True
        h_expanded = w.sidebar.height()
        assert h_expanded == 36 + 10 * 28 + 2
        w._toggle_archive_group()
        qapp.processEvents()
        assert w._archive_collapsed is True
        assert w.sidebar.isRowHidden(1) and w.sidebar.isRowHidden(10)
        assert w.sidebar.item(0).data(ROLE_EXPANDED) is False
        assert w.sidebar.height() == h_collapsed

        # 0.32.4：无实际操作的 M1 播放与阅读入口移除；0.48.0 元数据与工具入口已接真实刮削窗口
        from dslb.ui import main_window as mw_mod

        assert "播放与阅读" not in w._rail_buttons and not hasattr(w, "_show_preview_help")
        opened_scrape = []

        class FakeScrapeDialog(QWidget):
            def __init__(self, catalog, vault_root, parent=None, *, item_ids=None, client=None, auto_match=False, focus_pending=False, embedded=False):
                super().__init__(parent)
                opened_scrape.append(item_ids)
                self.changed_item_ids = []

            def set_page(self, *_args, **_kwargs):
                return None

        monkeypatch.setattr(mw_mod, "MetadataScrapeDialog", FakeScrapeDialog)
        w._rail_buttons["元数据与工具"].click()
        qapp.processEvents()
        assert opened_scrape == [None]
        assert w._current_workspace == "metadata"
        assert "刮削" in w._rail_buttons["元数据与工具"].toolTip()

        # 关于弹窗（非模态实例化检查）
        about = AboutDialog(w)
        assert about.objectName() == "aboutDialog"
        texts = [lbl.text() for lbl in about.findChildren(QLabel)]
        assert any("DS'Local Base" in t for t in texts)
        assert any("ROADMAP" in t for t in texts) and any("快捷键" in t or "SHORTCUTS" in t for t in texts)
        assert any("本地内容库" in t for t in texts) and any("Hero Patterns" in t for t in texts)
        about.close()
    finally:
        w._quitting = True
        w.close()
        qapp.processEvents()


def test_blue_contour_background_and_dark_theme_switch(qapp, vault, tmp_path, monkeypatch):
    import json

    from dslb.config import AppConfig, config_file, load_config, save_config
    from dslb.ui.endfield import ContourBackground, contour_pixmap
    from dslb.ui.main_window import MainWindow
    from dslb.ui.settings_dialog import SettingsDialog
    from dslb.ui.theme import apply_theme

    monkeypatch.setenv("DSLB_HOME", str(tmp_path / "home"))
    _import_photo(vault.catalog, vault.root, "深色主题测试照片")
    apply_theme(qapp, "light")
    cfg = AppConfig(vault_root=str(vault.root), theme="light")
    w = MainWindow(vault, config=cfg)
    w.show()
    qapp.processEvents()

    def avg_lightness(image) -> float:
        total = 0.0
        n = 0
        for y in range(12, image.height() - 12, 24):
            for x in range(12, image.width() - 12, 24):
                total += image.pixelColor(x, y).lightness()
                n += 1
        return total / max(1, n)

    try:
        # 默认背景不是纯白平面，而是 Hero Patterns Topography（CC BY 4.0）蓝色无缝等高线瓷砖
        assert isinstance(w.body, ContourBackground)
        lpix = contour_pixmap("light")
        dpix = contour_pixmap("dark")
        assert not lpix.isNull() and not dpix.isNull()
        assert lpix.width() == 1200 and lpix.height() == 1200
        limg = lpix.toImage()
        opaque = 0
        for yy in range(0, limg.height(), 4):
            for xx in range(0, limg.width(), 4):
                if limg.pixelColor(xx, yy).alpha() > 20:
                    opaque += 1
        assert opaque > 800, "浅色等高线底纹线条覆盖率过低"
        assert lpix.cacheKey() != dpix.cacheKey()
        light_cov = sum(1 for y in range(0, limg.height(), 8) for x in range(0, limg.width(), 8) if limg.pixelColor(x, y).alpha() > 20)
        dimg = dpix.toImage()
        dark_cov = sum(1 for y in range(0, dimg.height(), 8) for x in range(0, dimg.width(), 8) if dimg.pixelColor(x, y).alpha() > 20)
        assert light_cov > 60 and dark_cov > 60
        # Hero Patterns 是四方连续瓷砖：平铺后源尺寸 560 的整数倍周期（1200 源缩到 560）
        from dslb.ui.endfield import TILE_SIZE, _tile_pixmap
        assert TILE_SIZE == 560 and _tile_pixmap("light").width() == TILE_SIZE
        # CC BY 4.0 必须署名：关于弹窗里有 Hero Patterns / Steve Schoger
        from PySide6.QtWidgets import QLabel
        from dslb.ui.about_dialog import AboutDialog
        about = AboutDialog(w)
        about_text = " ".join(lbl.text() for lbl in about.findChildren(QLabel))
        assert "Hero Patterns" in about_text and "Steve Schoger" in about_text and "CC BY 4.0" in about_text
        about.close()
        light_img = w.grab().toImage()
        assert avg_lightness(light_img) > 130

        # 设置中心切到深色模式并保存：写入 config.json，立即应用
        dlg = SettingsDialog(vault, w.config)
        idx = dlg.theme_combo.findData("dark")
        assert idx >= 0 and dlg.theme_combo.currentData() == "light"
        dlg.theme_combo.setCurrentIndex(idx)
        dlg._on_save()
        assert dlg.result() == dlg.DialogCode.Accepted
        assert load_config().theme == "dark"
        assert json.loads(config_file().read_text(encoding="utf-8"))["theme"] == "dark"

        w.config = dlg.config()
        w._apply_config_from_settings()
        qapp.processEvents()
        assert qapp.property("dslb_theme") == "dark"
        dark_img = w.grab().toImage()
        assert avg_lightness(dark_img) < 100
        assert w.app_brand.text() == "DS'Local Base"

        # 重开设置：深色选择保持
        dlg2 = SettingsDialog(vault, w.config)
        assert dlg2.theme_combo.currentData() == "dark"
        dlg2.close()

        # 切回浅色并保存，避免影响模块级 qapp 的后续测试
        cfg_light = dlg.config()
        cfg_light.theme = "light"
        save_config(cfg_light)
        w.config = cfg_light
        w._apply_config_from_settings()
        qapp.processEvents()
        assert qapp.property("dslb_theme") == "light"
        assert avg_lightness(w.grab().toImage()) > 130
    finally:
        apply_theme(qapp, "light")
        w._quitting = True
        w.close()
        qapp.processEvents()


def test_main_window_polish_structure(qapp, vault, tmp_path, monkeypatch):
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QFrame, QLabel, QPushButton, QWidget

    from dslb.ui.main_window import MainWindow
    from dslb.ui.sidebar import ROLE_COUNT, ROLE_TITLE, SidebarDelegate

    monkeypatch.setenv("DSLB_HOME", str(tmp_path / "home"))
    _import_photo(vault.catalog, vault.root, "美化测试照片")
    w = MainWindow(vault)
    w.show()
    qapp.processEvents()
    try:
        # 顶部无原生标题栏（无边框窗口）；应用内顶栏文本只有应用名 + 三个窗口控制按钮
        assert bool(w.windowFlags() & Qt.WindowType.FramelessWindowHint)
        assert not w.windowIcon().isNull()
        brand = w.findChild(QLabel, "appBrand")
        assert brand is not None and brand.text() == "DS'Local Base"
        assert w.windowTitle() == "DS'Local Base"
        header = w.findChild(QFrame, "appHeader")
        assert header is not None
        header_labels = header.findChildren(QLabel, options=Qt.FindChildOption.FindDirectChildrenOnly)
        assert [lbl.text() for lbl in header_labels] == ["DS'Local Base"]
        header_buttons = header.findChildren(QPushButton, options=Qt.FindChildOption.FindDirectChildrenOnly)
        names = [b.objectName() for b in header_buttons]
        assert names.count("windowButton") == 2 and names.count("windowCloseButton") == 1
        assert all(not b.icon().isNull() for b in header_buttons)
        assert w.btn_win_min.text() == "" and w.btn_win_max.text() == "" and w.btn_win_close.text() == ""
        # 无边框最大化/还原：铺满当前屏幕可用区域，再恢复原几何
        normal_geo = w.geometry()
        w._toggle_maximize()
        qapp.processEvents()
        assert w._frameless_maximized is True
        from PySide6.QtCore import QRect, QSize
        avail = w.screen().availableGeometry()
        expected_max = QRect(avail.topLeft(), QSize(max(avail.width(), w.minimumWidth()), max(avail.height(), w.minimumHeight())))
        assert w.geometry() == expected_max
        assert w.btn_win_max.icon().cacheKey() != w.btn_win_min.icon().cacheKey()
        w._toggle_maximize()
        qapp.processEvents()
        assert w._frameless_maximized is False
        assert w.geometry() == normal_geo
        assert w.findChild(QLabel, "sidebarBrandTitle") is None
        assert w.sidebar_panel.isVisible() and w.sidebar_panel.width() == 176
        assert isinstance(w.sidebar.itemDelegate(), SidebarDelegate)
        assert w.sidebar.item(0).text() == "本地资源库（1）"
        assert w.sidebar.item(0).data(ROLE_TITLE) == "本地资源库"
        assert w.sidebar.item(0).data(ROLE_COUNT) == 1
        assert w.sidebar.item(7).text() == "小说（0）"
        assert w.sidebar.item(7).data(ROLE_TITLE) == "小说"
        assert "01 ITEMS" in w.sidebar_stats.text()
        # 顶栏搜索图标、按钮图标、单按钮视图切换
        assert len(w.search_box.actions()) >= 1
        for btn in (w.btn_settings, w.btn_import_files, w.btn_import_folder, w.btn_open_vault,
                    w.btn_edit, w.btn_merge, w.btn_delete):
            assert not btn.icon().isNull()
        assert w.btn_view_mode.objectName() == "viewModeButton"
        assert w._view_mode == "detail" and w.btn_view_mode.text() == ""
        assert "详细" in w.btn_view_mode.toolTip()
        assert not hasattr(w, "_segmented_control") and not hasattr(w, "_view_buttons")
        assert w.empty_card.isHidden()
        assert w.table.isVisible()
        # 搜索无结果 → 空状态卡片 + 图标 + 文案（搜索时隐藏导入按钮）
        w.search_box.setText("绝对不存在的关键词")
        w._search_timer.stop()
        w.refresh()
        qapp.processEvents()
        assert w.empty_card.isVisible() and w.empty_label.isVisible()
        assert w.empty_icon.pixmap() is not None and not w.empty_icon.pixmap().isNull()
        assert "没有找到匹配的内容" in w.empty_label.text()
        assert w.empty_btn_files.isHidden()
        # 清空搜索恢复
        w.search_box.setText("")
        w._search_timer.stop()
        w.refresh()
        qapp.processEvents()
        assert w.table.isVisible() and w.empty_card.isHidden()
        assert w.empty_btn_files.isVisible() is False  # 卡片隐藏时子控件不可见
        # 视图切换淡入动画
        w.btn_view_mode.click()
        qapp.processEvents()
        assert w._view_mode == "icon" and w.list_view.isVisible()
        assert not w.btn_view_mode.icon().isNull()
        assert w.list_view.graphicsEffect() is not None
        w.refresh()
        qapp.processEvents()
        assert w._active_view_name == "icon"
    finally:
        w._quitting = True
        w.close()
        qapp.processEvents()


def test_fade_animation_and_toast(qapp, vault, tmp_path, monkeypatch):
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QDialog, QLabel

    from dslb.ui.animations import install_fade_in, play_fade_in
    from dslb.ui.main_window import MainWindow

    monkeypatch.setenv("DSLB_HOME", str(tmp_path / "home"))

    dlg = QDialog()
    install_fade_in(dlg, 60)
    dlg.show()
    QTest.qWait(25)
    assert dlg.graphicsEffect() is not None
    QTest.qWait(140)
    assert dlg.graphicsEffect() is None
    dlg.close()

    label = QLabel("x")
    label.show()
    play_fade_in(label, 60)
    assert label.graphicsEffect() is not None
    QTest.qWait(150)
    assert label.graphicsEffect() is None
    label.close()

    w = MainWindow(vault)
    w.show()
    qapp.processEvents()
    try:
        w._show_toast("导入完成：测试提示", duration=80)
        qapp.processEvents()
        toast = getattr(w, "_toast", None)
        assert toast is not None and toast.isVisible()
        assert toast.label.text() == "导入完成：测试提示"
        assert 80 <= toast.width() <= 340  # 右下角小型提示，不再铺成宽条
        assert toast.x() > w.width() * 0.5
        QTest.qWait(600)
        assert getattr(w, "_toast", None) is None
    finally:
        w._quitting = True
        w.close()
        qapp.processEvents()
