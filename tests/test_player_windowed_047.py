"""0.47.0 窗口化视频播放器布局优化：极简渐变背景、默认收起播放列表、放大内容区、薄控制条与紧凑全屏一致。"""
from __future__ import annotations

import hashlib

import pytest
from PySide6.QtCore import QSize, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from dslb.core.player_prefs import PlayerPrefs


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app


def _make_video_dialog(qapp, vault, *, prefs: PlayerPrefs | None = None, size=(1100, 700)):
    from dslb.ui.media_player_dialog import MediaPlayerDialog

    c = vault.catalog
    iid = "win_video_item_047"
    if c.get_item(iid) is None:
        c.create_item("anime", "窗口布局测试", item_id=iid)
    for i, name in enumerate(("01.mp4", "02.mp4")):
        rel = f"library/anime/{iid}/{name}"
        p = vault.root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"0" * 64)
        c.add_asset(
            iid, role="main" if i == 0 else "other", kind="video", rel_path=rel,
            original_name=name, format="mp4", size=p.stat().st_size,
            sha256=hashlib.sha256(rel.encode()).hexdigest(), meta={},
        )
    dlg = MediaPlayerDialog(c, vault.root, iid, auto_play=False, prefs=prefs or PlayerPrefs(player_theme="dark"))
    dlg.resize(*size)
    dlg.show()
    qapp.processEvents()
    return dlg


def _close(dlg, qapp):
    try:
        dlg._quitting = True
        dlg.close()
        qapp.processEvents()
    except Exception:
        pass


def test_windowed_backdrop_is_minimal_gradient_not_contour(qapp, vault):
    from dslb.ui.endfield import ContourBackground
    from dslb.ui.media_player_dialog import PlayerBackdrop

    dlg = _make_video_dialog(qapp, vault)
    try:
        bd = dlg._player_backdrop
        assert isinstance(bd, PlayerBackdrop) and not isinstance(bd, ContourBackground)
        assert bd._mode == "dark" and bd.isVisible()
        assert dlg._player_content.parentWidget() is bd
        img = bd.grab().toImage()
        dark_top = img.pixelColor(img.width() // 2, 4)
        dark_bottom = img.pixelColor(img.width() // 2, img.height() - 4)
        # 用户最终要求：深色背景直接纯黑（去掉渐变/柔光/暗角）
        assert (dark_top.red(), dark_top.green(), dark_top.blue()) == (0, 0, 0)
        assert (dark_bottom.red(), dark_bottom.green(), dark_bottom.blue()) == (0, 0, 0)
        # 未被内容/控件覆盖的两侧边距也必须是纯黑
        left_edge = img.pixelColor(2, img.height() // 2)
        right_edge = img.pixelColor(img.width() - 3, img.height() // 2)
        assert left_edge.lightness() == 0 and right_edge.lightness() == 0

        # 切到浅色播放器主题：背景同步变浅，仍是简洁的上下渐变（无等高线）
        dlg._apply_player_theme("light")
        qapp.processEvents()
        assert bd._mode == "light"
        img2 = bd.grab().toImage()
        light_top = img2.pixelColor(img2.width() // 2, 4)
        light_bottom = img2.pixelColor(img2.width() // 2, img2.height() - 4)
        assert light_bottom.lightness() > 200 and light_top.lightness() >= light_bottom.lightness()
        # 主题切换回深色也同步
        dlg._apply_player_theme("dark")
        qapp.processEvents()
        assert bd._mode == "dark"
    finally:
        _close(dlg, qapp)


def test_windowed_content_dominant_and_default_playlist_hidden(qapp, vault):
    dlg = _make_video_dialog(qapp, vault)
    try:
        # 默认收起播放列表侧栏，把宽度让给视频舞台；点列表按钮可展开/收起
        assert dlg.btn_playlist.isChecked() is False
        assert dlg.side.isVisible() is False
        assert dlg.side.width() == 220
        assert dlg.stage.width() >= int(dlg.width() * 0.90)
        stage_w0, stage_h0 = dlg.stage.width(), dlg.stage.height()
        # 单行紧凑标题栏（不再有大 eyebrow/三行标题）
        assert dlg.top_area.height() <= 36
        assert dlg.heading.text() == "窗口布局测试"
        # 外框边距/间距收紧
        m = dlg._player_content_layout.contentsMargins()
        assert (m.left(), m.top(), m.right(), m.bottom()) == (10, 4, 10, 6)
        assert dlg._player_content_layout.spacing() == 4
        QTest.mouseClick(dlg.btn_playlist, Qt.MouseButton.LeftButton)
        qapp.processEvents()
        assert dlg.btn_playlist.isChecked() is True and dlg.side.isVisible() is True
        # 0.47.0：播放列表改为覆盖在舞台右侧的抽屉浮层，展开/收起都不改变 stage/video 尺寸
        assert dlg.side.parentWidget() is dlg.stage
        assert dlg.stage.width() == stage_w0 and dlg.stage.height() == stage_h0
        geo = dlg.side.geometry()
        assert geo.width() == 220 and geo.y() == 8
        assert geo.x() == stage_w0 - 220 - 8
        assert geo.height() == stage_h0 - 16
        QTest.mouseClick(dlg.btn_playlist, Qt.MouseButton.LeftButton)
        qapp.processEvents()
        assert dlg.btn_playlist.isChecked() is False and dlg.side.isVisible() is False
        assert dlg.stage.width() == stage_w0 and dlg.stage.height() == stage_h0
    finally:
        _close(dlg, qapp)


def test_windowed_bottom_bar_is_thin_all_buttons_still_accessible(qapp, vault):
    dlg = _make_video_dialog(qapp, vault)
    try:
        box = dlg.controls.layout()
        assert box.contentsMargins().left() == 10 and box.contentsMargins().top() == 2
        assert box.contentsMargins().right() == 10 and box.contentsMargins().bottom() == 2
        assert box.spacing() == 1
        assert dlg.seek.height() == 16
        assert dlg.btn_prev.size() == QSize(28, 26)
        assert dlg.btn_play.size() == QSize(32, 32)
        assert dlg.btn_next.size() == QSize(28, 26)
        # 窗口模式保留全部功能按钮与状态行（只有全屏才精简隐藏）
        for name in ("btn_playlist", "btn_hdr", "btn_sub", "btn_audio", "btn_aspect", "btn_settings"):
            assert getattr(dlg, name).isVisible() is True, name
        assert dlg.status.isVisible() is True
        assert dlg.controls.height() <= 56
        # 底边面板（控制条+状态行）整体高度足够薄，视频舞台占据窗口高度大部分
        assert dlg.stage.height() >= int(dlg.height() * 0.70)
        # 最小尺寸 860×560 下最右侧按钮仍完整位于控制条内
        dlg.resize(860, 560)
        qapp.processEvents()
        for btn in (dlg.btn_settings, dlg.btn_fullscreen, dlg.speed_combo, dlg.btn_hdr):
            assert btn.isVisible()
            assert btn.geometry().right() <= dlg.controls.width(), btn.objectName()
    finally:
        _close(dlg, qapp)


def test_fullscreen_shares_thin_metrics_then_restores_buttons_and_sizes(qapp, vault):
    dlg = _make_video_dialog(qapp, vault)
    try:
        sizes_before = (
            dlg.btn_prev.size(), dlg.btn_play.size(), dlg.btn_next.size(), dlg.seek.height(),
            dlg.controls.layout().contentsMargins(), dlg.controls.layout().spacing(),
        )
        assert dlg.controls.height() <= 56
        dlg._toggle_fullscreen()
        qapp.processEvents()
        QTest.qWait(80)
        qapp.processEvents()
        assert dlg.isFullScreen()
        bar = dlg._fullscreen_bar
        assert bar is not None and dlg.controls.parentWidget() is bar
        # 全屏隐藏次要按钮/状态行，横条更薄；尺寸沿用窗口化的紧凑规格
        for name in dlg._FULLSCREEN_HIDDEN_BUTTONS:
            assert getattr(dlg, name).isVisible() is False, name
        assert dlg.status.isVisible() is False
        assert bar.height() <= 54
        assert dlg.seek.height() == 16 and dlg.btn_play.size() == QSize(32, 32)
        dlg._toggle_fullscreen()
        qapp.processEvents()
        QTest.qWait(60)
        qapp.processEvents()
        assert dlg.isFullScreen() is False and dlg._fullscreen_bar is None
        for name in dlg._FULLSCREEN_HIDDEN_BUTTONS:
            assert getattr(dlg, name).isVisible() is True, name
        assert dlg.status.isVisible() is True
        sizes_after = (
            dlg.btn_prev.size(), dlg.btn_play.size(), dlg.btn_next.size(), dlg.seek.height(),
            dlg.controls.layout().contentsMargins(), dlg.controls.layout().spacing(),
        )
        assert sizes_after == sizes_before
        m = dlg._player_content_layout.contentsMargins()
        assert (m.left(), m.top(), m.right(), m.bottom()) == (12, 6, 12, 8)
    finally:
        _close(dlg, qapp)


def test_switching_episode_from_playlist_overlay_keeps_video_geometry(qapp, vault):
    """播放列表抽屉展开并点击另一集切换后，舞台/视频画布尺寸与位置、抽屉几何都保持不变。"""
    dlg = _make_video_dialog(qapp, vault)
    try:
        QTest.mouseClick(dlg.btn_playlist, Qt.MouseButton.LeftButton)
        qapp.processEvents()
        assert dlg.side.isVisible()
        stage_size = dlg.stage.size()
        video_size = dlg.video_widget.size()
        video_geo = dlg.video_widget.geometry()
        side_geo = dlg.side.geometry()
        row_rect = dlg.playlist.visualItemRect(dlg.playlist.item(1))
        assert row_rect.isValid()
        QTest.mouseClick(
            dlg.playlist.viewport(), Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier, row_rect.center(),
        )
        qapp.processEvents()
        assert dlg._index == 1 and dlg.playlist.currentRow() == 1
        # 选集只切内容源，不改布局几何；抽屉仍在原位覆盖在右侧
        assert dlg.stage.size() == stage_size
        assert dlg.video_widget.size() == video_size and dlg.video_widget.geometry() == video_geo
        assert dlg.side.isVisible() and dlg.side.geometry() == side_geo
    finally:
        _close(dlg, qapp)


def test_playlist_drawer_is_translucent_glass_surface(qapp, vault, monkeypatch):
    """播放列表抽屉：独立玻璃质感 token（半透明容器/行/按钮），显示时给原生子窗应用分层 alpha。"""
    from dslb.ui.player_theme import PLAYER_DARK, PLAYER_LIGHT, build_player_qss

    glass_keys = (
        "playlist_panel_bg", "playlist_panel_border", "playlist_row_hover",
        "playlist_row_selected", "playlist_btn_bg", "playlist_btn_border", "playlist_btn_hover",
    )
    for tokens in (PLAYER_DARK, PLAYER_LIGHT):
        for key in glass_keys:
            assert tokens[key].startswith("rgba("), key
    dark_qss = build_player_qss("dark")
    assert PLAYER_DARK["playlist_panel_bg"] in dark_qss
    assert PLAYER_DARK["playlist_panel_border"] in dark_qss
    assert "border-radius: 10px" in dark_qss

    dlg = _make_video_dialog(qapp, vault)
    try:
        calls = []

        def spy(widget, alpha):
            calls.append((widget, alpha))
            return True

        monkeypatch.setattr(dlg, "_apply_native_window_alpha", spy)
        assert dlg._PLAYLIST_DRAWER_ALPHA == 200
        assert dlg._apply_playlist_translucency() is True
        QTest.mouseClick(dlg.btn_playlist, Qt.MouseButton.LeftButton)
        qapp.processEvents()
        assert dlg.side.isVisible()
        assert (dlg.side, dlg._PLAYLIST_DRAWER_ALPHA) in calls
        # 收起再展开、切集后仍会重新应用半透明
        QTest.mouseClick(dlg.btn_playlist, Qt.MouseButton.LeftButton)
        qapp.processEvents()
        QTest.mouseClick(dlg.btn_playlist, Qt.MouseButton.LeftButton)
        qapp.processEvents()
        assert calls.count((dlg.side, dlg._PLAYLIST_DRAWER_ALPHA)) >= 3
        # 全屏隐藏抽屉、退出全屏恢复后重新应用半透明
        dlg._toggle_fullscreen()
        qapp.processEvents()
        QTest.qWait(80)
        qapp.processEvents()
        assert dlg.isFullScreen() and not dlg.side.isVisible()
        dlg._toggle_fullscreen()
        qapp.processEvents()
        QTest.qWait(100)
        qapp.processEvents()
        assert not dlg.isFullScreen() and dlg.side.isVisible()
        assert calls[-1] == (dlg.side, dlg._PLAYLIST_DRAWER_ALPHA)
    finally:
        _close(dlg, qapp)
