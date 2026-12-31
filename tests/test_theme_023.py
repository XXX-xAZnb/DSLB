"""0.23.0 主题回归：深色「曜石墨蓝」分层配色、浅色不变、播放器独立深浅主题。"""
from __future__ import annotations

import pytest

from dslb.core.player_prefs import PlayerPrefs
from dslb.ui.endfield import DARK, LIGHT, tokens
from dslb.ui.player_theme import (
    PLAYER_DARK,
    PLAYER_LIGHT,
    build_player_combo_view_qss,
    build_player_palette,
    build_player_qss,
    player_tokens,
)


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


def test_light_palette_untouched_and_dark_layered_palette():
    # 0.65：默认浅色降低画布亮度（云白），默认深色改为更黑的曜石黑
    assert LIGHT["base"] == "#E4EAF2" and LIGHT["paper"] == "#F5F7FA"
    assert LIGHT["card"] == "#F5F7FA" and LIGHT["accent"] == "#0071E3"
    assert LIGHT["sidebar_bg"] == "#DAE2EC" and LIGHT["sidebar_text"] == "#0F172A"
    assert LIGHT["top_bg"] == "#E4EAF2" and LIGHT["command_bg"] == "#EDF1F6"
    assert LIGHT["manage_bg"] == "#F5F7FA" and LIGHT["music_bar_bg"] == "#E4EAF2"
    assert LIGHT["chrome_border"] == "#CAD1DA" and LIGHT["chrome_muted"] == "#58677D"
    assert _contrast(LIGHT["ink"], LIGHT["base"]) >= 7.0
    assert _contrast(LIGHT["muted"], LIGHT["base"]) >= 4.5
    assert _contrast(LIGHT["accent_ink"], LIGHT["accent"]) >= 4.5
    from dslb.ui.music_dock import build_music_bar_qss
    from dslb.ui.theme import build_qss
    light_qss = build_qss("light")
    assert "QFrame#appHeader { background: #E4EAF2; border-bottom: 1px solid #CAD1DA;" in light_qss
    assert "QFrame#commandBar { background: #EDF1F6; border-bottom: 1px solid #CAD1DA;" in light_qss
    assert "QFrame#manageBar { background-color: #F5F7FA; border-bottom: 1px solid #CAD1DA;" in light_qss
    assert "QFrame#manageBar QPushButton:disabled" in light_qss
    assert "QPushButton { border-radius: 9px; padding: 7px 13px; font-weight: 500; }" in light_qss
    assert "QFrame#musicBar { background-color: #E4EAF2; border-top: none; }" in build_music_bar_qss("light")
    assert "color: #58677D" in build_music_bar_qss("light")
    d = tokens("dark")
    assert d["top_bg"] == d["base"] and d["command_bg"] == "#08080A"
    assert d["music_bar_bg"] == d["base"] and d["manage_bg"] != d["view_bg"]
    assert d["chrome_border"] == "#222123" and d["chrome_muted"] == d["muted"] == "#A69DB8"
    assert "QFrame#appHeader { background: #050506;" in build_qss("dark")
    assert "QFrame#commandBar { background: #08080A;" in build_qss("dark")
    assert "QFrame#musicBar { background-color: #050506; border-top: none; }" in build_music_bar_qss("dark")
    # 曜石黑：近纯黑画布 + 逐级提亮的面板 + 柔和紫罗兰强调
    assert d["base"] == "#050506" and d["paper"] == "#0B0B0D" and d["card"] == "#0F0F12"
    assert d["panel"] == "#131316" and d["control_bg"] == "#212024" and d["view_header"] == "#101012"
    assert d["accent"] == "#A78BFA" and d["accent_ink"] == "#120C22" and d["ink"] == "#F5F2FB"
    assert d["sidebar_bg"] == "#020203" and d["contour"] == "#131315"
    assert _lum(d["paper"]) < _lum(d["card"]) < _lum(d["panel"]) < _lum(d["control_bg"])
    assert _lum(d["sidebar_bg"]) < _lum(d["base"])
    for surface in (d["base"], d["paper"], d["card"], d["panel"], d["control_bg"]):
        assert _contrast(d["ink"], surface) >= 7.0, (surface, _contrast(d["ink"], surface))
    assert _contrast(d["ink_2"], d["card"]) >= 7.0
    assert _contrast(d["muted"], d["paper"]) >= 4.5
    assert _contrast(d["accent_ink"], d["accent"]) >= 4.5
    assert _contrast(d["sidebar_text"], d["sidebar_bg"]) >= 7.0
    assert _contrast(d["sidebar_stat"], d["sidebar_bg2"]) >= 4.5
    assert "#0C0F14" not in d.values() and "#7A9BEF" not in d.values()


def test_player_two_themes_tokens_qss_and_palette():
    assert PlayerPrefs().player_theme == "dark"
    dark, light = player_tokens("dark"), player_tokens("light")
    assert dark["mode"] == "dark" and light["mode"] == "light"
    assert dark["dialog_bg"] == "#000000" and dark["panel_bg"] == "#0D0E10"
    assert light["panel_bg"] == "#FFFFFF"
    assert dark["accent"] == "#7A9BEF" and light["accent"] == "#2563EB"
    assert dark["accent_ink"] == "#0B1220" and light["accent_ink"] == "#FFFFFF"
    assert dark["icon"] != light["icon"]
    # 两套主题的正文/次要文字/按钮文字对比度
    for t in (dark, light):
        assert _contrast(t["text"], t["dialog_bg"]) >= 7.0
        assert _contrast(t["title"], t["panel_bg"]) >= 7.0
        assert _contrast(t["accent_ink"], t["accent"]) >= 4.5
        assert _contrast(t["time"], t["dialog_bg"]) >= 3.0
        assert _contrast(t["row_fg"], t["panel_bg"]) >= 4.5
    for mode, t in (("dark", dark), ("light", light)):
        qss = build_player_qss(mode)
        assert "$" not in qss
        assert f"QDialog#mediaPlayerDialog {{ background-color: {t['dialog_bg']}; }}" in qss
        assert f"background-color: {t['panel_bg']}" in qss
        assert f"background: {t['accent']}" in qss
        assert f"QSlider#playerSeek::handle:horizontal" in qss
        assert "playerSettingsRoot" in qss and "playerSideBtn" in qss
        view_qss = build_player_combo_view_qss(mode)
        assert t["combo_view_bg"] in view_qss and t["combo_view_sel"] in view_qss
        pal = build_player_palette(mode)
        from PySide6.QtGui import QPalette
        assert pal.color(QPalette.ColorRole.Window).name().upper() == t["panel_bg"].upper()
        assert pal.color(QPalette.ColorRole.WindowText).name().upper() == t["text"].upper()
        assert pal.color(QPalette.ColorRole.Highlight).name().upper() == t["accent"].upper()
    assert "#FFFFFF" in build_player_qss("light") and "#EDF2F9" in build_player_qss("light")
    assert "#0D0E10" in build_player_qss("dark") and "#000000" in build_player_qss("dark")


def test_player_settings_popup_light_theme_renders_light_palette(qapp):
    from dslb.ui.player_settings_popup import PlayerSettingsPopup
    popup = PlayerSettingsPopup(PlayerPrefs(player_theme="light"), mpv_supported=True)
    try:
        assert popup.theme_mode == "light" and popup.combo_theme.currentData() == "light"
        assert "#FFFFFF" in popup.styleSheet() and "#0B1424" in popup.styleSheet()
        assert popup.panel.styleSheet() is not None
        img = popup.grab().toImage()
        # 浅色面板主色应为亮色像素（中心区域亮度高于 180）
        c = img.pixelColor(img.width() // 2, 20)
        assert c.lightness() > 180, c.name()
    finally:
        popup.close(); qapp.processEvents()
