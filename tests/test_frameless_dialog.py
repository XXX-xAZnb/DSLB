"""统一无边框子窗口（FramelessDialog）与播放器图标按钮测试。"""
from __future__ import annotations

import hashlib
import io
import wave

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from dslb.ui.frameless_dialog import FramelessDialog
from dslb.ui.player_icons import player_icon


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app


def test_frameless_dialog_header_title_and_controls(qapp):
    dlg = FramelessDialog(title="子窗口标题测试")
    dlg.resize(420, 240)
    dlg.show()
    qapp.processEvents()
    try:
        assert bool(dlg.windowFlags() & Qt.WindowType.FramelessWindowHint)
        assert dlg.header.isVisible() and dlg.title_label.text() == "子窗口标题测试"
        assert dlg.btn_dlg_min is not None and dlg.btn_dlg_max is not None and dlg.btn_dlg_close is not None
        dlg.setWindowTitle("新标题")
        assert dlg.title_label.text() == "新标题" and dlg.windowTitle() == "新标题"
        dlg._toggle_maximize()
        qapp.processEvents()
        assert dlg._is_maximized()
        dlg._toggle_maximize()
        qapp.processEvents()
        assert not dlg._is_maximized()
    finally:
        dlg.close()
        qapp.processEvents()

    dlg2 = FramelessDialog(title="不可操作", minimizable=False, maximizable=False, closable=False, resizable=False)
    try:
        assert dlg2.btn_dlg_min is None and dlg2.btn_dlg_max is None and dlg2.btn_dlg_close is None
        assert dlg2.title_label.text() == "不可操作"
    finally:
        dlg2.close()


def test_player_icons_exist_for_all_core_functions():
    for name in (
        "play", "pause", "prev", "next", "volume", "muted", "playlist", "subtitles",
        "audio", "aspect_fit", "aspect_fill", "settings", "fullscreen", "exit_fullscreen",
    ):
        icon = player_icon(name)
        assert not icon.isNull(), name
        assert not icon.pixmap(18, 18).isNull(), name
        assert icon.pixmap(18, 18).width() == 18


def test_media_player_frameless_and_icon_buttons(qapp, vault):
    from dslb.ui.media_player_dialog import MediaPlayerDialog

    vault.catalog.create_item("music", "无边框播放器测试", item_id="mus_frame_test")
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(8000); w.writeframes(b"\x00\x00" * 800)
    data = buf.getvalue()
    rel = "library/music/mus_frame_test/t.wav"
    p = vault.root / rel; p.parent.mkdir(parents=True, exist_ok=True); p.write_bytes(data)
    vault.catalog.add_asset("mus_frame_test", role="main", kind="audio", rel_path=rel, original_name="t.wav",
                            format="wav", size=len(data), sha256=hashlib.sha256(data).hexdigest(), meta={})
    from dslb.core.player_prefs import PlayerPrefs
    dlg = MediaPlayerDialog(vault.catalog, vault.root, "mus_frame_test", auto_play=False, prefs=PlayerPrefs())
    dlg.resize(1000, 680)
    dlg.show()
    qapp.processEvents()
    try:
        assert bool(dlg.windowFlags() & Qt.WindowType.FramelessWindowHint)
        assert dlg.header.isVisible() and "内置播放" in dlg.title_label.text()
        assert dlg.btn_dlg_close is not None
        # 所有功能按钮均为图标按钮：无文字（HDR 徽标除外），图标非空且带可读提示
        for name in ("btn_play", "btn_prev", "btn_next", "btn_mute", "btn_playlist", "btn_sub",
                     "btn_audio", "btn_aspect", "btn_settings", "btn_fullscreen"):
            btn = getattr(dlg, name)
            assert btn.text() == "", name
            assert not btn.icon().isNull(), name
            assert btn.toolTip(), name
        assert dlg.btn_play.toolTip().startswith("播放")
        assert "画面比例" in dlg.btn_aspect.toolTip()
        assert "播放器设置" in dlg.btn_settings.toolTip()
        assert not hasattr(dlg, "btn_shot")
        assert not hasattr(dlg, "_take_screenshot")
        assert "全屏" in dlg.btn_fullscreen.toolTip()
        # 0.47.0：窗口化默认收起播放列表侧栏，把宽度让给播放内容；按钮可展开/收起
        assert not dlg.btn_playlist.isChecked() and not dlg.side.isVisible()
        dlg.btn_playlist.setChecked(True)
        dlg._toggle_playlist()
        assert dlg.side.isVisible() and dlg.playlist.isVisible()
        dlg.btn_playlist.setChecked(False)
        dlg._toggle_playlist()
        assert not dlg.side.isVisible()
        dlg.btn_mute.setChecked(True)
        assert "取消静音" in dlg.btn_mute.toolTip()
        dlg.btn_mute.setChecked(False)
        assert "静音" in dlg.btn_mute.toolTip()
        # OSD：独立顶层 Tool 窗口（非 mpv 原生画布上的兄弟 QLabel），文字整段刷新、关闭/隐藏随对话框
        dlg._show_osd("画面：铺满窗口（裁切）")
        qapp.processEvents()
        assert bool(dlg.osd.windowFlags() & Qt.WindowType.Tool)
        assert bool(dlg.osd.windowFlags() & Qt.WindowType.WindowTransparentForInput)
        assert bool(dlg.osd.windowFlags() & Qt.WindowType.WindowDoesNotAcceptFocus)
        assert not bool(dlg.osd.windowFlags() & Qt.WindowType.WindowStaysOnTopHint)
        assert dlg.osd.text() == "画面：铺满窗口（裁切）" and dlg.osd.sizeHint().width() > 48
        dlg._show_osd("画面：适应窗口（留黑边）")
        qapp.processEvents()
        assert dlg.osd.text() == "画面：适应窗口（留黑边）"
        dlg._osd_timer.stop()
        dlg.osd.hide()
        assert not dlg.osd.isVisible()
    finally:
        dlg.done(0)
        qapp.processEvents()
