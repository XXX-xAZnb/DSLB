"""0.66.0：设置滑块不跳页/不卡顿、主题切换淡出、加载转圈、下载页跟随完整主题。"""
from __future__ import annotations

import hashlib
from pathlib import Path

import pytest
from PIL import Image


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    yield app


def _make_png(path: Path, color=(30, 90, 200)) -> Path:
    Image.new("RGB", (64, 64), color).save(path)
    return path


def _add_image_item(vault, title="库内图片"):
    c = vault.catalog
    iid = c.create_item("photo", title)
    rel = f"library/photo/{iid}/pic.png"
    path = vault.root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (32, 32), (200, 50, 50)).save(path)
    c.add_asset(
        iid, kind="image", rel_path=rel, original_name="pic.png", format="png",
        size=path.stat().st_size, sha256=hashlib.sha256(rel.encode()).hexdigest(),
    )
    return iid, path


def test_busy_spinner_and_notice_bar_toggle(qapp):
    from PySide6.QtTest import QTest

    from dslb.ui.spinner import BusySpinner
    from dslb_downloader.ui.widgets import NoticeBar

    spinner = BusySpinner(18)
    assert not spinner.is_running() and spinner.isHidden()
    spinner.set_running(True)
    assert spinner.is_running() and not spinner.isHidden()
    first = spinner._angle
    QTest.qWait(90)
    assert spinner._angle != first
    spinner.set_running(False)
    assert not spinner.is_running() and spinner.isHidden()

    notice = NoticeBar("正在搜索「测试」…", "info")
    assert notice.spinner is not None and not notice.spinner.is_running()
    notice.set_busy(True)
    assert notice.spinner.is_running()
    notice.set_state("搜索完成", "info")
    notice.set_busy(False)
    assert not notice.spinner.is_running()
    notice.deleteLater()
    spinner.deleteLater()


def test_downloader_theme_tokens_follow_app_theme(qapp):
    from dslb.ui.endfield import THEMES
    from dslb.ui.downloader_module import _normalized_theme
    from dslb_downloader.ui.theme import build_qss as dl_build_qss, tokens as dl_tokens

    assert dl_tokens("nord")["base"] == THEMES["nord"]["base"]
    assert dl_tokens("nord")["paper"] == THEMES["nord"]["paper"]
    assert THEMES["nord"]["accent"] in dl_build_qss("nord")
    assert THEMES["tokyo"]["base"] in dl_build_qss("tokyo")
    assert _normalized_theme("nord") == "nord"
    assert _normalized_theme("rosepine") == "rosepine"
    assert _normalized_theme("not-a-theme") == "light"


def test_settings_background_from_library_candidates(qapp, vault, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QDialog

    from dslb.config import AppConfig, load_config
    from dslb.ui import settings_dialog as sd

    _iid, image_path = _add_image_item(vault)
    cfg = AppConfig(vault_root=str(vault.root), auto_thumbnails=False)
    dlg = sd.SettingsDialog(vault, cfg, embedded=True)
    try:
        candidates = dlg._library_background_candidates()
        resolved = str(image_path.resolve())
        assert any(path == resolved for _label, path in candidates)
        monkeypatch.setattr(
            sd._BackgroundImagePicker, "exec",
            lambda self: int(QDialog.DialogCode.Accepted),
        )
        monkeypatch.setattr(sd._BackgroundImagePicker, "selected_path", lambda self: resolved)
        dlg._choose_background_from_library()
        qapp.processEvents()
        assert dlg._background_image == resolved
        assert load_config().background_image == resolved
    finally:
        dlg.close()
        qapp.processEvents()


def test_settings_sliders_do_not_switch_page_or_refresh_library(qapp, vault, tmp_path):
    from dslb.config import AppConfig
    from dslb.ui.main_window import MainWindow

    _add_image_item(vault)
    bg = _make_png(tmp_path / "bg.png")
    cfg = AppConfig(
        vault_root=str(vault.root), theme="light", default_view="detail",
        auto_thumbnails=False, close_to_tray=False,
        background_image=str(bg), background_opacity=40, icon_size=176,
    )
    w = MainWindow(vault, config=cfg)
    w.show()
    qapp.processEvents()
    try:
        w._open_settings("general")
        qapp.processEvents()
        assert w._current_workspace == "settings"
        page = w._settings_page
        assert page is not None and page.isVisible()
        refresh_calls: list[int] = []
        w.refresh = lambda: refresh_calls.append(1)

        page.bg_opacity_slider.setValue(65)
        page._flush_auto_persist()
        qapp.processEvents()
        assert w._current_workspace == "settings" and page.isVisible()
        assert refresh_calls == []
        assert w.config.background_opacity == 65
        assert w._central._visibility == pytest.approx(0.65)

        page.icon_size_slider.setValue(208)
        page._flush_auto_persist()
        qapp.processEvents()
        assert w._current_workspace == "settings" and page.isVisible()
        assert refresh_calls == []
        assert w.config.icon_size == 208
        assert w.list_view.iconSize().width() == 208

        # 主题切换仍在设置页，淡出遮罩出现后自动清理
        page.theme_combo.setCurrentIndex(page.theme_combo.findData("nord"))
        qapp.processEvents()
        assert w._current_workspace == "settings" and page.isVisible()
        assert refresh_calls == []
        assert qapp.property("dslb_theme") == "nord"
        from PySide6.QtTest import QTest

        QTest.qWait(300)
        qapp.processEvents()
        assert getattr(w, "_theme_transition_overlay", None) is None
    finally:
        w._quitting = True
        w.close()
        qapp.processEvents()


def test_theme_transition_overlay_animation(qapp, vault):
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QPixmap
    from PySide6.QtTest import QTest

    from dslb.config import AppConfig
    from dslb.ui.main_window import MainWindow

    w = MainWindow(
        vault,
        config=AppConfig(vault_root=str(vault.root), auto_thumbnails=False, close_to_tray=False),
    )
    w.show()
    qapp.processEvents()
    try:
        pix = QPixmap(120, 80)
        pix.fill(Qt.GlobalColor.darkCyan)
        w._play_theme_transition(pix)
        assert getattr(w, "_theme_transition_overlay", None) is not None
        QTest.qWait(280)
        qapp.processEvents()
        assert getattr(w, "_theme_transition_overlay", None) is None
    finally:
        w._quitting = True
        w.close()
        qapp.processEvents()
