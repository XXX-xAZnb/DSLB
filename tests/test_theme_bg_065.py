"""0.65.0：多主题候选（默认浅/深优化）、自定义背景图与设置持久化。"""
from __future__ import annotations

from pathlib import Path

import pytest
from PIL import Image


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    yield app


def _rgb(hex_color: str):
    h = hex_color.lstrip("#")
    return tuple(int(h[i:i + 2], 16) / 255.0 for i in (0, 2, 4))


def _lum(color: str) -> float:
    r, g, b = _rgb(color)

    def lin(c):
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4

    return 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b)


def _contrast(a: str, b: str) -> float:
    la, lb = _lum(a), _lum(b)
    hi, lo = max(la, lb), min(la, lb)
    return (hi + 0.05) / (lo + 0.05)


def _make_png(path: Path, color: tuple[int, int, int]) -> Path:
    Image.new("RGB", (64, 64), color).save(path)
    return path


def test_theme_registry_contrast_and_defaults(qapp):
    from PySide6.QtGui import QPalette

    from dslb.config import THEME_MODES, load_config, save_config, AppConfig, clamp_background_opacity
    from dslb.ui.endfield import DARK, LIGHT, THEME_LABELS, THEME_SOURCES, THEMES, theme_base_mode, tokens
    from dslb.ui.music_dock import build_music_bar_qss
    from dslb.ui.theme import apply_theme, build_palette, build_qss

    assert len(THEMES) == 17 and len(THEMES) - 2 == 15
    assert set(THEME_MODES) == set(THEMES) == set(THEME_LABELS) == set(THEME_SOURCES)
    base_keys = set(LIGHT)
    for key, theme in THEMES.items():
        assert set(theme) == base_keys, key
        assert _contrast(theme["ink"], theme["base"]) >= 7.0, key
        assert _contrast(theme["muted"], theme["base"]) >= 4.5, key
        assert _contrast(theme["accent_ink"], theme["accent"]) >= 4.5, key
        qss = build_qss(key)
        assert "$" not in qss and theme["base"] in qss, key
        assert theme["base"] in build_music_bar_qss(key), key
        assert build_palette(key).color(QPalette.ColorRole.Window).name().upper() == theme["paper"].upper()
    # 默认浅色比旧版更暗、默认深色比旧版更黑
    assert _lum(LIGHT["base"]) < _lum("#F4F7FB")
    assert _lum(DARK["base"]) < _lum("#0B0912")
    assert LIGHT["base"] == "#E4EAF2" and DARK["base"] == "#050506"
    # 明暗映射给下载器/播放器等只认 light/dark 的模块
    assert theme_base_mode("light") == "light" and theme_base_mode("dawn") == "light"
    assert theme_base_mode("mist") == "light" and theme_base_mode("slate") == "light"
    assert theme_base_mode("dark") == "dark" and theme_base_mode("nord") == "dark"
    assert theme_base_mode("rosepine") == "dark" and theme_base_mode("catppuccin") == "dark"
    # apply_theme 接受新主题与背景可见度属性
    assert apply_theme(qapp, "nord") == "nord"
    assert qapp.property("dslb_theme") == "nord"
    assert "QMainWindow#mainWindow" in build_qss("nord", background_visibility=0.4)
    assert build_palette("nord").color(QPalette.ColorRole.Window).name().upper() == tokens("nord")["paper"].upper()
    apply_theme(qapp, "light")
    # 背景图配置字段持久化 + 夹取
    cfg = AppConfig(background_image="X:/tmp/bg.png", background_opacity=55)
    save_config(cfg)
    loaded = load_config()
    assert loaded.background_image == "X:/tmp/bg.png" and loaded.background_opacity == 55
    assert clamp_background_opacity(-5) == 0 and clamp_background_opacity(999) == 100
    assert clamp_background_opacity("bad") == 35


def test_settings_theme_list_and_background_persistence(qapp, vault, tmp_path, monkeypatch):
    from PySide6.QtCore import Qt

    from dslb.config import AppConfig, load_config
    from dslb.ui import settings_dialog as sd
    from dslb.ui.endfield import THEMES

    img1 = _make_png(tmp_path / "bg1.png", (30, 80, 220))
    img2 = _make_png(tmp_path / "bg2.png", (20, 180, 90))
    cfg = AppConfig(
        vault_root=str(vault.root), theme="nord",
        background_image=str(img1), background_opacity=55, auto_thumbnails=False,
    )
    dlg = sd.SettingsDialog(vault, cfg, embedded=True)
    try:
        assert dlg.theme_combo.count() == len(THEMES)
        assert dlg.theme_combo.findData("nord") >= 0 and dlg.theme_combo.currentData() == "nord"
        assert dlg.theme_combo.findData("tokyo") >= 0 and dlg.theme_combo.findData("dawn") >= 0
        assert "参考" in str(
            dlg.theme_combo.itemData(dlg.theme_combo.findData("nord"), Qt.ItemDataRole.ToolTipRole)
        )
        assert dlg.bg_opacity_slider.value() == 55 and dlg.bg_opacity_label.text() == "55%"
        assert dlg.bg_image_label.text() == "bg1.png" and dlg.btn_clear_bg.isEnabled()
        assert dlg.bg_preview.pixmap() is not None and not dlg.bg_preview.pixmap().isNull()
        assert dlg._downloader_runtime.theme == "nord"

        dlg.bg_opacity_slider.setValue(70)
        dlg._flush_auto_persist()
        qapp.processEvents()
        assert load_config().background_opacity == 70 and load_config().background_image == str(img1)
        assert dlg.bg_opacity_label.text() == "70%"

        dlg.icon_size_slider.setValue(200)
        dlg._flush_auto_persist()
        qapp.processEvents()
        assert load_config().icon_size == 200
        assert (dlg.icon_preview_frame.width(), dlg.icon_preview_frame.height()) == (200, 150)
        assert "200 × 150" in dlg.icon_preview_caption.text()

        idx = dlg.theme_combo.findData("tokyo")
        dlg.theme_combo.setCurrentIndex(idx)
        qapp.processEvents()
        assert load_config().theme == "tokyo" and dlg._downloader_runtime.theme == "tokyo"

        monkeypatch.setattr(
            sd.QFileDialog, "getOpenFileName",
            staticmethod(lambda *args, **kwargs: (str(img2), "图片")),
        )
        dlg._choose_background_image()
        qapp.processEvents()
        assert load_config().background_image == str(img2)
        assert dlg.bg_image_label.text() == "bg2.png"

        dlg._clear_background_image()
        qapp.processEvents()
        assert load_config().background_image == ""
        assert dlg.bg_image_label.text() == "未设置" and not dlg.btn_clear_bg.isEnabled()
    finally:
        dlg.close()
        qapp.processEvents()


def test_app_canvas_draws_background_with_visibility(qapp, tmp_path):
    from PySide6.QtGui import QColor

    from dslb.ui.endfield import AppCanvas, LIGHT

    img = _make_png(tmp_path / "canvas-red.png", (220, 30, 40))
    canvas = AppCanvas()
    canvas.resize(120, 80)
    canvas.set_background(str(img), 1.0, "light")
    px = canvas.grab().toImage().pixelColor(60, 40)
    assert px.red() > 180 and px.green() < 80, px.name()
    canvas.set_background(str(img), 0.0, "light")
    px0 = canvas.grab().toImage().pixelColor(60, 40)
    base = QColor(LIGHT["base"])
    assert abs(px0.red() - base.red()) <= 2 and abs(px0.blue() - base.blue()) <= 2, px0.name()
    canvas.set_background("", 1.0, "light")
    px1 = canvas.grab().toImage().pixelColor(60, 40)
    assert abs(px1.red() - base.red()) <= 2, px1.name()
    canvas.deleteLater()


def test_main_window_applies_background_and_theme(qapp, vault, tmp_path):
    from dslb.config import AppConfig
    from dslb.ui.main_window import MainWindow
    img = _make_png(tmp_path / "window-bg.png", (25, 90, 210))
    cfg = AppConfig(
        vault_root=str(vault.root), theme="nord", default_view="detail",
        auto_thumbnails=False, close_to_tray=False,
        background_image=str(img), background_opacity=60,
    )
    w = MainWindow(vault, config=cfg)
    w.show()
    qapp.processEvents()
    try:
        assert qapp.property("dslb_theme") == "nord"
        assert "QMainWindow#mainWindow" in w.styleSheet()
        assert Path(w._central._image_path) == img.resolve()
        assert w._central._visibility == pytest.approx(0.6)
        assert w.body._surface_alpha == 0.0
        assert w.sidebar_panel._surface_alpha == pytest.approx(0.62)

        # 清除背景图：配置生效后画布回到纯主题底，表面不透明
        w.config.background_image = ""
        w._apply_config_from_settings(toast=False)
        qapp.processEvents()
        assert w._central._visibility == 0.0
        assert w.body._surface_alpha == 1.0
        assert w.sidebar_panel._surface_alpha == 1.0
        assert "QMainWindow#mainWindow" not in w.styleSheet()
    finally:
        w._quitting = True
        w.close()
        qapp.processEvents()
