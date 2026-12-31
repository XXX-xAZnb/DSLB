"""播放器修复回归：暂停不误触发续播、进度条点击/拖动定位、子窗口非阻塞不锁死主程序。"""
from __future__ import annotations

import hashlib
import io
import wave

import pytest
from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QApplication, QWidget

from dslb.core.player_prefs import PlayerPrefs


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app


def _add_wav(vault, item_id="mus_fix001", name="a.wav", title="修复测试"):
    if vault.catalog.get_item(item_id) is None:
        vault.catalog.create_item("music", title, item_id=item_id)
    b = io.BytesIO()
    with wave.open(b, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(8000); w.writeframes((b"\x01\x00" if "two" in name else b"\x00\x00") * 1600)
    data = b.getvalue()
    rel = f"library/music/{item_id}/{name}"
    p = vault.root / rel; p.parent.mkdir(parents=True, exist_ok=True); p.write_bytes(data)
    vault.catalog.add_asset(item_id, role="main", kind="audio", rel_path=rel, original_name=name,
                            format="wav", size=len(data), sha256=hashlib.sha256(data).hexdigest(), meta={})
    return int(vault.catalog.list_assets(item_id)[0]["id"])


class _FakeMpv:
    def __init__(self, duration=100_000, paused=False):
        self.duration = duration
        self.paused = paused
        self.pos = 0
        self.seeks = []
        self.props = {}

    def position_ms(self): return self.pos
    def duration_ms(self): return self.duration
    def seek_ms(self, ms):
        self.seeks.append(int(ms)); self.pos = int(ms)
    def eof_reached(self): return False
    def core_idle(self): return self.paused  # 实测 libmpv 暂停时 core-idle 也会为 True
    def is_playing(self): return not self.paused
    def is_paused(self): return self.paused
    def toggle_pause(self): self.paused = not self.paused
    def get_prop(self, name, default=None): return self.props.get(name, default)
    def track_list(self, kind=None): return []
    def current_track_id(self, kind): return None
    def video_info(self): return {}


def _dialog_with_fake_mpv(qapp, vault):
    from dslb.ui.media_player_dialog import MediaPlayerDialog
    _add_wav(vault)
    dlg = MediaPlayerDialog(vault.catalog, vault.root, "mus_fix001", auto_play=False, prefs=PlayerPrefs())
    dlg.resize(1000, 680)
    dlg.show()
    qapp.processEvents()
    fake = _FakeMpv()
    dlg._backend = "mpv"
    dlg._mpv = fake
    dlg._asset_loaded = True
    dlg.seek.setRange(0, fake.duration)
    dlg.seek.setValue(0)
    qapp.processEvents()
    return dlg, fake


def _send_mouse(widget, typ, x, button, buttons):
    local = QPointF(float(x), widget.height() / 2.0)
    global_pos = QPointF(widget.mapToGlobal(QPoint(int(x), int(widget.height() / 2))))
    event = QMouseEvent(typ, local, global_pos, button, buttons, Qt.KeyboardModifier.NoModifier)
    QApplication.sendEvent(widget, event)


def test_pause_does_not_trigger_pending_resume_seek(qapp, vault):
    dlg, fake = _dialog_with_fake_mpv(qapp, vault)
    try:
        # 暂停状态下即使还留着待恢复进度，轮询也不能抢跳
        fake.paused = True
        fake.pos = 5000
        dlg._pending_resume_ms = 30000
        dlg._poll_tick()
        assert fake.seeks == [] and fake.pos == 5000 and dlg._pending_resume_ms == 30000

        # 正在播放时点暂停：只切换暂停状态，绝不能触发续播 seek
        fake.paused = False
        fake.pos = 8000
        dlg._pending_resume_ms = 30000
        dlg.seek.setRange(0, fake.duration)
        dlg.seek.setValue(8000)
        load_calls = []
        original_load = dlg._load_asset_to_ui
        dlg._load_asset_to_ui = lambda *a, **k: load_calls.append((a, k))
        try:
            dlg.toggle_play()
            assert fake.paused is True and fake.seeks == [] and fake.pos == 8000
            assert load_calls == [] and fake.core_idle() is True
            # 再点继续：暂停时 core-idle=True 也不能重载文件/跳到旧续播进度，只能原地继续
            dlg.toggle_play()
            assert fake.paused is False and fake.seeks == [] and fake.pos == 8000
            assert load_calls == []
        finally:
            dlg._load_asset_to_ui = original_load
        # 恢复播放后轮询才允许应用待恢复进度
        dlg._pending_resume_ms = 30000
        dlg._poll_tick()
        assert fake.seeks == [30000] and dlg._pending_resume_ms == 0

        # 用户手动按进度/相对跳转：清掉旧续播目标，不被旧进度拽回
        dlg._pending_resume_ms = 40000
        dlg._on_seek_pressed()
        assert dlg._pending_resume_ms == 0
        dlg._pending_resume_ms = 40000
        dlg._seek_relative(5000)
        assert dlg._pending_resume_ms == 0
    finally:
        dlg._mpv = None
        dlg.done(0)
        qapp.processEvents()


def test_seek_slider_click_and_drag_seek_to_position(qapp, vault):
    from dslb.ui.media_player_dialog import SeekSlider
    dlg, fake = _dialog_with_fake_mpv(qapp, vault)
    try:
        assert isinstance(dlg.seek, SeekSlider)
        # Qt 回退的 QMediaPlayer 可能异步回调 durationChanged 覆盖范围，这里统一回假 mpv 的 100s 范围
        fake.duration = 100_000
        dlg.seek.setRange(0, 100_000)
        dlg.seek.setValue(0)
        width = dlg.seek.width()
        assert width > 200
        # 点击 75% 位置：直接跳转到约 75%
        x_click = width * 0.75
        _send_mouse(dlg.seek, QEvent.Type.MouseButtonPress, x_click, Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton)
        _send_mouse(dlg.seek, QEvent.Type.MouseButtonRelease, x_click, Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton)
        qapp.processEvents()
        assert len(fake.seeks) == 1
        assert abs(fake.seeks[0] - 75000) <= 2500
        assert abs(dlg.seek.value() - fake.seeks[0]) <= 1
        assert dlg._seeking is False

        # 拖动：按下 20% → 移动 40% → 60% → 松开；只在松开时提交一次 seek
        fake.seeks.clear()
        _send_mouse(dlg.seek, QEvent.Type.MouseButtonPress, width * 0.20, Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton)
        assert dlg._seeking is True and fake.seeks == []
        _send_mouse(dlg.seek, QEvent.Type.MouseMove, width * 0.40, Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton)
        _send_mouse(dlg.seek, QEvent.Type.MouseMove, width * 0.60, Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton)
        assert fake.seeks == []
        _send_mouse(dlg.seek, QEvent.Type.MouseButtonRelease, width * 0.60, Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton)
        qapp.processEvents()
        assert len(fake.seeks) == 1
        assert abs(fake.seeks[0] - 60000) <= 2500
        assert dlg._seeking is False
    finally:
        dlg._mpv = None
        dlg.done(0)
        qapp.processEvents()


def test_mpv_backend_seek_slider_click_seeks_without_qt_init(qapp, vault, monkeypatch):
    """回归：mpv 真后端不会走 _init_qt_backend，进度条信号必须仍已连接。"""
    import dslb.ui.media_player_dialog as mpd

    _add_wav(vault, item_id="mus_mpvseek", name="mpv.wav")
    class FakeEngine:
        def __init__(self, *a, **k):
            self.duration = 100_000; self.pos = 0; self.seeks = []; self.paused = False
        def apply_hdr_mode(self, *a, **k): pass
        def set_aspect_mode(self, *a, **k): pass
        def apply_subtitle_style(self, *a, **k): pass
        def set_speed(self, *a, **k): pass
        def set_volume(self, *a, **k): pass
        def set_muted(self, *a, **k): pass
        def load(self, *a, **k): pass
        def play(self): self.paused = False
        def pause(self): self.paused = True
        def toggle_pause(self): self.paused = not self.paused
        def stop(self): pass
        def terminate(self): pass
        def position_ms(self): return self.pos
        def duration_ms(self): return self.duration
        def seek_ms(self, ms): self.seeks.append(int(ms)); self.pos = int(ms)
        def eof_reached(self): return False
        def core_idle(self): return self.paused
        def is_paused(self): return self.paused
        def is_playing(self): return not self.paused
        def video_info(self): return {}
        def get_prop(self, name, default=None): return default
        def track_list(self, kind=None): return []
        def current_track_id(self, kind): return None

    monkeypatch.setattr(mpd, "_choose_player_backend", lambda: "mpv")
    monkeypatch.setattr(mpd, "MpvEngine", FakeEngine)
    dlg = mpd.MediaPlayerDialog(vault.catalog, vault.root, "mus_mpvseek", auto_play=False, prefs=PlayerPrefs())
    try:
        dlg.resize(1000, 680); dlg.show(); qapp.processEvents()
        assert dlg._backend == "mpv" and isinstance(dlg._mpv, FakeEngine)
        dlg.seek.setRange(0, 100_000); dlg.seek.setValue(0)
        width = dlg.seek.width(); assert width > 200
        _send_mouse(dlg.seek, QEvent.Type.MouseButtonPress, width * 0.6, Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton)
        _send_mouse(dlg.seek, QEvent.Type.MouseButtonRelease, width * 0.6, Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton)
        qapp.processEvents()
        assert len(dlg._mpv.seeks) == 1 and abs(dlg._mpv.seeks[0] - 60_000) <= 2500
    finally:
        dlg.done(0); qapp.processEvents()


def test_asset_picker_launches_player_under_main_parent(qapp, vault, monkeypatch):
    from dslb.ui import asset_picker_dialog as ap_mod

    _add_wav(vault, item_id="mus_owner001", name="owner.wav")
    aid = int(vault.catalog.list_assets("mus_owner001")[0]["id"])
    parent = QWidget(); parent.resize(320, 220)
    picker = ap_mod.AssetPickerDialog(vault.catalog, vault.root, "mus_owner001", parent)
    captured = {}
    def fake_open(*args, **kwargs):
        captured["parent"] = kwargs.get("parent")
        return True
    monkeypatch.setattr(ap_mod, "open_builtin", fake_open)
    try:
        assert picker._open_asset_builtin(aid) is True
        # 播放器/阅读器挂到主窗口，而不是合集选择窗口：关闭合集窗口不会连带删掉播放器
        assert captured["parent"] is parent
    finally:
        picker.accept()
        parent.close()
        qapp.processEvents()


def test_modeless_player_and_picker_do_not_block_main(qapp, vault, tmp_path, monkeypatch):
    monkeypatch.setenv("DSLB_HOME", str(tmp_path / "home"))
    from dslb.ui import builtin as builtin_mod
    from dslb.ui import frameless_dialog as fd
    from dslb.ui.asset_picker_dialog import AssetPickerDialog
    from dslb.ui.music_player_dialog import MusicPlayerDialog

    _add_wav(vault, item_id="mus_mode001", name="one.wav")
    _add_wav(vault, item_id="mus_mode001", name="two.wav")
    parent = QWidget(); parent.setWindowTitle("主窗口模拟"); parent.resize(360, 240); parent.show()
    qapp.processEvents()
    try:
        # 合集子窗口非阻塞：主窗口保持可用，子窗口可正常关闭
        picker = AssetPickerDialog(vault.catalog, vault.root, "mus_mode001", parent)
        fd.show_modeless_dialog(picker)
        qapp.processEvents()
        assert picker.isVisible() and parent.isEnabled() and not picker.isModal()
        picker.accept(); qapp.processEvents()
        assert all(d is not picker for d in fd._OPEN_MODELESS_DIALOGS)

        # 内置播放非阻塞：音频走独立音乐播放器；open_builtin 立即返回，不进入阻塞 exec；主窗口/父窗口仍启用
        assert builtin_mod.open_builtin(vault.catalog, vault.root, "mus_mode001", parent=parent) is True
        qapp.processEvents()
        players = [d for d in fd._OPEN_MODELESS_DIALOGS if isinstance(d, MusicPlayerDialog)]
        assert len(players) == 1
        player = players[0]
        assert player.isVisible() and parent.isEnabled() and not player.isModal()
        player.done(0); qapp.processEvents()
        assert all(d is not player for d in fd._OPEN_MODELESS_DIALOGS)
        assert parent.isEnabled()
    finally:
        parent.close(); qapp.processEvents()
