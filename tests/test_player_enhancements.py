"""播放器 0.22 改进回归：窗口缩放、音量条点击拖动、快捷键速查、等高线底纹、播放列表增删更新与自然排序。"""
from __future__ import annotations

import hashlib
import io
import wave
from pathlib import Path

import pytest
from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QApplication, QLabel

from dslb.core.player_prefs import PlayerPrefs
from dslb.ui.frameless_dialog import FramelessDialog
from dslb.ui.player_settings_popup import PlayerSettingsPopup


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app


def _send(widget, typ, local, glob, button, buttons):
    event = QMouseEvent(
        typ, QPointF(float(local[0]), float(local[1])), QPointF(float(glob[0]), float(glob[1])),
        button, buttons, Qt.KeyboardModifier.NoModifier,
    )
    QApplication.sendEvent(widget, event)


def _wav_bytes(seed=0):
    b = io.BytesIO()
    with wave.open(b, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(8000)
        w.writeframes(bytes([seed % 256, 0]) * 1600)
    return b.getvalue()


def _make_audio_item(vault, item_id, names):
    vault.catalog.create_item("music", "播放器改进测试", item_id=item_id)
    ids = []
    for i, name in enumerate(names):
        data = _wav_bytes(i + 1)
        rel = f"library/music/{item_id}/{name}"
        p = vault.root / rel; p.parent.mkdir(parents=True, exist_ok=True); p.write_bytes(data)
        vault.catalog.add_asset(item_id, role="main" if i == 0 else "other", kind="audio", rel_path=rel,
                                original_name=name, format=Path(name).suffix.lstrip("."), size=len(data),
                                sha256=hashlib.sha256(data).hexdigest(), meta={})
    for a in vault.catalog.list_assets(item_id):
        ids.append(int(a["id"]))
    return ids


def _add_audio_asset(vault, item_id, name, seed=9):
    data = _wav_bytes(seed)
    rel = f"library/music/{item_id}/{name}"
    p = vault.root / rel; p.parent.mkdir(parents=True, exist_ok=True); p.write_bytes(data)
    vault.catalog.add_asset(item_id, role="other", kind="audio", rel_path=rel, original_name=name,
                            format="wav", size=len(data), sha256=hashlib.sha256(data).hexdigest(), meta={})


def _make_dialog(qapp, vault, item_id, start_asset_id=None):
    from dslb.ui.media_player_dialog import MediaPlayerDialog
    dlg = MediaPlayerDialog(
        vault.catalog, vault.root, item_id, auto_play=False, prefs=PlayerPrefs(), start_asset_id=start_asset_id
    )
    dlg.resize(1000, 680)
    dlg.show()
    qapp.processEvents()
    return dlg


def test_frameless_dialog_resize_grips(qapp):
    dlg = FramelessDialog(title="缩放手柄测试")
    dlg.resize(460, 320)
    dlg.show()
    qapp.processEvents()
    try:
        grips = {g._edges: g for g in dlg._resize_grips}
        assert set(grips) == {"l", "r", "t", "b", "tl", "tr", "bl", "br"}
        assert all(g.isVisible() for g in grips.values())
        g = grips["br"]
        start = dlg.geometry()
        x0, y0 = g.width() / 2.0, g.height() / 2.0
        g0 = g.mapToGlobal(QPoint(int(x0), int(y0)))
        dx, dy = 64, 38
        _send(g, QEvent.Type.MouseButtonPress, (x0, y0), (g0.x(), g0.y()), Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton)
        _send(g, QEvent.Type.MouseMove, (x0 + dx, y0 + dy), (g0.x() + dx, g0.y() + dy), Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton)
        _send(g, QEvent.Type.MouseButtonRelease, (x0 + dx, y0 + dy), (g0.x() + dx, g0.y() + dy), Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton)
        qapp.processEvents()
        assert dlg.width() == start.width() + dx
        assert dlg.height() == start.height() + dy
        # 左边缘向左拖动也应生效，并遵守最小尺寸
        gl = grips["l"]
        x0, y0 = gl.width() / 2.0, gl.height() / 2.0
        p0 = gl.mapToGlobal(QPoint(int(x0), int(y0)))
        start2 = dlg.geometry()
        _send(gl, QEvent.Type.MouseButtonPress, (x0, y0), (p0.x(), p0.y()), Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton)
        _send(gl, QEvent.Type.MouseMove, (x0 - 40, y0), (p0.x() - 40, p0.y()), Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton)
        _send(gl, QEvent.Type.MouseButtonRelease, (x0 - 40, y0), (p0.x() - 40, p0.y()), Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton)
        qapp.processEvents()
        assert dlg.width() == start2.width() + 40
        assert dlg.x() == start2.x() - 40
    finally:
        dlg.close(); qapp.processEvents()


def test_volume_slider_click_and_drag_to_level(qapp, vault):
    _make_audio_item(vault, "mus_vol001", ["a.wav"])
    dlg = _make_dialog(qapp, vault, "mus_vol001")
    class FakeVolume:
        def __init__(self):
            self.volumes = []
        def set_volume(self, v):
            self.volumes.append(float(v))
    fake = FakeVolume()
    dlg._backend = "mpv"
    dlg._mpv = fake
    try:
        w = dlg.volume.width()
        x = w * 0.25
        p = dlg.volume.mapToGlobal(QPoint(int(x), dlg.volume.height() // 2))
        _send(dlg.volume, QEvent.Type.MouseButtonPress, (x, dlg.volume.height() / 2), (p.x(), p.y()), Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton)
        _send(dlg.volume, QEvent.Type.MouseButtonRelease, (x, dlg.volume.height() / 2), (p.x(), p.y()), Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton)
        qapp.processEvents()
        assert abs(dlg.volume.value() - 25) <= 6
        assert fake.volumes and abs(fake.volumes[-1] - dlg.volume.value()) < 0.01

        fake.volumes.clear()
        x0, x1 = w * 0.30, w * 0.82
        p0 = dlg.volume.mapToGlobal(QPoint(int(x0), dlg.volume.height() // 2))
        p1 = dlg.volume.mapToGlobal(QPoint(int(x1), dlg.volume.height() // 2))
        _send(dlg.volume, QEvent.Type.MouseButtonPress, (x0, dlg.volume.height() / 2), (p0.x(), p0.y()), Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton)
        _send(dlg.volume, QEvent.Type.MouseMove, (x1, dlg.volume.height() / 2), (p1.x(), p1.y()), Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton)
        _send(dlg.volume, QEvent.Type.MouseButtonRelease, (x1, dlg.volume.height() / 2), (p1.x(), p1.y()), Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton)
        qapp.processEvents()
        assert abs(dlg.volume.value() - 82) <= 8
        assert fake.volumes and abs(fake.volumes[-1] - dlg.volume.value()) < 0.01
        assert fake.volumes[-1] > 60
    finally:
        dlg._mpv = None
        dlg.done(0); qapp.processEvents()


def test_player_settings_shows_shortcuts(qapp):
    popup = PlayerSettingsPopup(PlayerPrefs(), mpv_supported=True)
    try:
        assert len(popup.shortcut_rows) == 8
        keys = [k for k, _ in popup.shortcut_rows]
        assert "空格 / K" in keys and "M" in keys and "F / F11 / Esc" in keys
        assert "PageUp / PageDown" in keys and "单击 / 双击画面" in keys
        key_labels = popup.findChildren(QLabel, "shortcutKey")
        desc_labels = popup.findChildren(QLabel, "shortcutDesc")
        assert len(key_labels) == 8 and len(desc_labels) == 8
        assert all(lbl.text().strip() for lbl in key_labels + desc_labels)
        assert any("播放 / 暂停" in lbl.text() for lbl in desc_labels)
    finally:
        popup.close(); qapp.processEvents()


def test_player_dark_contour_background(qapp, vault):
    """0.47.0：播放器改用极简渐变背景（不再使用 ContourBackground 等高线底纹），保留子控件透明约束。"""
    from dslb.ui.media_player_dialog import PlayerBackdrop
    from dslb.ui.endfield import ContourBackground
    _make_audio_item(vault, "mus_bg001", ["a.wav"])
    dlg = _make_dialog(qapp, vault, "mus_bg001")
    try:
        assert isinstance(dlg._player_backdrop, PlayerBackdrop)
        assert not isinstance(dlg._player_backdrop, ContourBackground)
        assert dlg._player_backdrop._mode == "dark"
        assert dlg._player_backdrop.isVisible()
        assert dlg._player_content.parentWidget() is dlg._player_backdrop
        # 用户最终要求：深色播放器背景直接纯黑（无渐变/柔光/暗角），且不绘制等高线
        img = dlg._player_backdrop.grab().toImage()
        top = img.pixelColor(img.width() // 2, 4)
        bottom = img.pixelColor(img.width() // 2, img.height() - 4)
        assert (top.red(), top.green(), top.blue()) == (0, 0, 0)
        assert (bottom.red(), bottom.green(), bottom.blue()) == (0, 0, 0)
        # WA_TranslucentBackground 仅对顶层有效；子控件上启用会让真实 mpv 原生子窗下留下旧像素残影（顶部信息/进度条重复）
        assert not dlg._player_content.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        assert not dlg.top_area.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        assert not dlg.controls.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
    finally:
        dlg.done(0); qapp.processEvents()


def test_player_controls_not_covered_by_resize_grips(qapp, vault):
    _make_audio_item(vault, "mus_grip001", ["a.wav"])
    dlg = _make_dialog(qapp, vault, "mus_grip001")
    try:
        for btn in (dlg.btn_prev, dlg.btn_play, dlg.btn_next, dlg.btn_mute, dlg.btn_playlist,
                    dlg.btn_hdr, dlg.btn_sub, dlg.btn_audio, dlg.btn_aspect, dlg.btn_settings,
                    dlg.btn_fullscreen, dlg.btn_playlist_add, dlg.btn_playlist_update, dlg.btn_playlist_remove):
            if not btn.isVisible():
                continue  # 0.47.0：播放列表侧栏默认收起，侧栏内按钮不参与可见控件命中检查
            p = btn.mapTo(dlg, btn.rect().center())
            hit = dlg.childAt(p)
            assert hit is btn or (hit is not None and btn.isAncestorOf(hit)), (btn.objectName(), type(hit).__name__)
            for grip in dlg._resize_grips:
                assert not grip.geometry().contains(p), (btn.objectName(), grip._edges)
    finally:
        dlg.done(0); qapp.processEvents()


def test_playlist_add_sort_update_remove(qapp, vault, tmp_path):
    _make_audio_item(vault, "ani_pl001", ["第10话.wav", "第12话.wav"])
    assets = vault.catalog.list_assets("ani_pl001")
    second_id = int(assets[1]["id"])  # 第12话 当前播放
    dlg = _make_dialog(qapp, vault, "ani_pl001", start_asset_id=second_id)
    try:
        assert [dlg.playlist.item(i).text() for i in range(dlg.playlist.count())] == ["第10话.wav", "第12话.wav"]
        assert dlg._index == 1 and dlg.playlist.currentRow() == 1
        # 外部项目（有效 wav 文件）＋不存在/重复项
        ext_dir = tmp_path / "ext"; ext_dir.mkdir()
        ext2 = ext_dir / "第2话.wav"; ext2.write_bytes(_wav_bytes(21))
        missing = ext_dir / "不存在.wav"
        added = dlg._add_playlist_paths([str(ext2), str(ext2), str(missing)])
        qapp.processEvents()
        assert added == 1
        names = [dlg.playlist.item(i).text() for i in range(dlg.playlist.count())]
        assert names == ["第2话.wav", "第10话.wav", "第12话.wav"]  # 自然排序，外挂第2话排最前
        # 当前播放的“第12话”身份保持，索引随排序更新
        assert dlg.playlist.currentRow() == 2 and dlg._index == 2
        assert dlg.assets[dlg._index].get("original_name") == "第12话.wav"
        assert dlg.assets[0].get("_external") and dlg._asset_path(dlg.assets[0]) == ext2.resolve()
        # 继续添加一集外部，但随后删除它，验证更新会清理失效外部项
        ext4 = ext_dir / "第4话.wav"; ext4.write_bytes(_wav_bytes(41))
        assert dlg._add_playlist_paths([str(ext4)]) == 1
        names = [dlg.playlist.item(i).text() for i in range(dlg.playlist.count())]
        assert names == ["第2话.wav", "第4话.wav", "第10话.wav", "第12话.wav"]
        ext4.unlink()
        # 移除库内非当前项“第10话.wav”（row 2），当前仍在播放第12话
        dlg.playlist.setCurrentRow(2)
        dlg._remove_playlist_selected(); qapp.processEvents()
        names = [dlg.playlist.item(i).text() for i in range(dlg.playlist.count())]
        assert names == ["第2话.wav", "第4话.wav", "第12话.wav"]
        assert dlg._index == 2 and dlg.playlist.currentRow() == 2
        # 资料库新增一集 + 更新：新集进入；已移除的“第10话”不回来；失效外部第4话被清掉；仍保持自然排序
        _add_audio_asset(vault, "ani_pl001", "第1话.wav", seed=11)
        dlg._refresh_playlist(); qapp.processEvents()
        names = [dlg.playlist.item(i).text() for i in range(dlg.playlist.count())]
        assert names == ["第1话.wav", "第2话.wav", "第12话.wav"]
        assert dlg.assets[dlg._index].get("original_name") == "第12话.wav"
        assert dlg.playlist.currentRow() == dlg._index == 2
        # 移除当前播放项：自动接着播放列表里的下一项/回退到可用项，当前索引与列表一致
        dlg.playlist.setCurrentRow(dlg._index)
        dlg._remove_playlist_selected(); qapp.processEvents()
        names = [dlg.playlist.item(i).text() for i in range(dlg.playlist.count())]
        assert names == ["第1话.wav", "第2话.wav"]
        assert dlg._index == 1 and dlg.playlist.currentRow() == 1
        assert dlg.assets[dlg._index].get("original_name") == "第2话.wav"
        # 只剩最后一项时不允许移除到空列表
        dlg._remove_playlist_selected(); qapp.processEvents()
        assert dlg.playlist.count() == 1
        dlg._remove_playlist_selected(); qapp.processEvents()
        assert dlg.playlist.count() == 1 and "至少保留" in dlg.status.text()
    finally:
        dlg.done(0); qapp.processEvents()
